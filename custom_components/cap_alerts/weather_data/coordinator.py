"""Independent, opt-in weather coordinator; no incident lifecycle dependencies."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from astral import moon as astral_moon  # type: ignore[import-untyped]
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from ..const import DOMAIN
from ..home_location import home_country, home_gps
from .brightsky import fetch_radar, fetch_station
from .model import MOON_PHASES, Sample, Snapshot, Source, fuse, number, valid_time
from .providers import fetch_native, fetch_open_meteo, native_platform

_LOGGER = logging.getLogger(__name__)
OPEN_METEO = "open_meteo"
OPEN_MODEL = "open_model"
BRIGHT_SKY = "bright_sky"
BRIGHT_RADAR = "bright_sky_radar"
SCOPE_SALT = "weather_scope_salt"
SCOPE_HASH = "weather_scope_hash"
NATIVE_ENTITIES = "weather_entities"
RADAR_ENTITY = "radar_type_entity"
MOON_ENTITY = "moon_entity"
TEMPERATURE_ENTITY = "local_temperature_entity"
MAX_NATIVE = 4
RADAR_TYPES = {
    "drizzle": "rainy",
    "rain": "rainy",
    "freezing_drizzle": "rainy",
    "freezing_rain": "rainy",
    "sleet": "snowy-rainy",
    "snow": "snowy",
    "graupel": "hail",
    "hail": "hail",
    "large_hail": "hail",
    "no_precipitation": None,
}


def scope_hash(point: str, country: str | None, salt: str) -> str:
    """Bind selected external entities to a confirmed home without storing its coordinates."""
    return hashlib.sha256(f"{salt}:{country}:{point}".encode()).hexdigest()


def scope_binding(hass: HomeAssistant) -> dict[str, str]:
    """Record a private salted scope fingerprint at user confirmation."""
    point = home_gps(hass)
    if point is None:
        raise ValueError("Home location unavailable")
    salt = secrets.token_hex(16)
    return {SCOPE_SALT: salt, SCOPE_HASH: scope_hash(point, home_country(hass), salt)}


def scope_matches(hass: HomeAssistant, data: Any) -> bool:
    """Refuse selected stationary sources until explicitly rebound after relocation."""
    point, salt = home_gps(hass), data.get(SCOPE_SALT)
    return bool(
        point
        and isinstance(salt, str)
        and data.get(SCOPE_HASH) == scope_hash(point, home_country(hass), salt)
    )


def local_moon(now: datetime, tz: str) -> str:
    """Compute the native Astral lunar phase locally without a network request."""
    phase = astral_moon.phase(now.astimezone(ZoneInfo(tz)).date())
    if phase < 0.5 or phase >= 27.5:
        return "new_moon"
    for limit, name in (
        (6.5, "waxing_crescent"),
        (7.5, "first_quarter"),
        (13.5, "waxing_gibbous"),
        (14.5, "full_moon"),
        (20.5, "waning_gibbous"),
        (21.5, "last_quarter"),
    ):
        if phase < limit:
            return name
    return "waning_crescent"


def local_sensor_valid(hass: HomeAssistant, entity_id: str) -> bool:
    """Accept an explicitly chosen non-CAP temperature sensor, not a feedback loop."""
    entry = er.async_get(hass).async_get(entity_id)
    return bool(
        entry is not None
        and entry.domain == "sensor"
        and entry.platform not in {DOMAIN, "template"}
        and entry.disabled_by is None
    )


def allowed_sensor(
    hass: HomeAssistant,
    entity_id: str,
    platforms: frozenset[str],
    domain: str = "sensor",
) -> bool:
    """Bind supplementary sources to an explicit registered platform and domain."""
    entity = er.async_get(hass).async_get(entity_id)
    return bool(
        entity is not None
        and entity.domain == domain
        and entity.platform in platforms
        and entity.platform != DOMAIN
        and entity.disabled_by is None
    )


def validated_native(hass: HomeAssistant, ids: Any) -> bool:
    """Validate bounded, distinct sources without allowing recursive CAP weather."""
    return (
        isinstance(ids, list)
        and len(ids) <= MAX_NATIVE
        and all(
            isinstance(e, str) and native_platform(hass, e) is not None for e in ids
        )
        and len(set(ids)) == len(ids)
    )


def radar_data(
    hass: HomeAssistant, entity_id: str, now: datetime
) -> tuple[Sample | None, str | None]:
    """Accept only fresh DWD HymecNG type; never treat an hourly total as a rate."""
    if not allowed_sensor(hass, entity_id, frozenset({"dwd_precipitation"})):
        return None, None
    state = hass.states.get(entity_id)
    if state is None or state.state not in RADAR_TYPES:
        return None, None
    stamp = valid_time(state.attributes.get("source_timestamp"))
    if stamp is None or not now - timedelta(minutes=15) <= stamp <= now:
        return None, None
    return Sample(stamp, RADAR_TYPES[state.state]), state.state


def moon_data(hass: HomeAssistant, entity_id: str, now: datetime) -> str | None:
    """Read the native offline lunar phase without claiming illumination or moonrise."""
    if not allowed_sensor(hass, entity_id, frozenset({"moon"})):
        return None
    state = hass.states.get(entity_id)
    if (
        state is None
        or state.state not in MOON_PHASES
        or not now - timedelta(hours=26) <= state.last_reported <= now
    ):
        return None
    return state.state


def local_temperature(
    hass: HomeAssistant, entity_id: str, now: datetime
) -> Sample | None:
    """Read only a fresh explicit temperature sensor, respecting its unit."""
    state = hass.states.get(entity_id)
    if not local_sensor_valid(hass, entity_id) or state is None:
        return None
    if (
        state.attributes.get("device_class") != "temperature"
        or not now - timedelta(minutes=30) <= state.last_reported <= now
    ):
        return None
    try:
        raw = float(state.state)
    except ValueError:
        return None
    unit = state.attributes.get("unit_of_measurement")
    if unit == "°F":
        raw = (raw - 32) * 5 / 9
    elif unit != "°C":
        return None
    value = number("temperature", raw)
    return (
        None
        if value is None
        else Sample(state.last_reported, None, {"temperature": value})
    )


class WeatherCoordinator(DataUpdateCoordinator[Snapshot]):
    """Weather lifecycle isolated from alerts; publish bounded snapshots every five minutes."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Create an independent coordinator and bind the current HA home scope."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="CAP weather fusion",
            update_interval=timedelta(minutes=5),
            always_update=False,
        )
        self.entry = entry
        self.point = home_gps(hass)
        self.country = home_country(hass)
        self.time_zone = hass.config.time_zone
        self.open_cache: Source | None = None
        self.open_fetched: datetime | None = None

    @callback
    def async_home_changed(self, _event: Event) -> None:
        """Invalidate the old home's data before requesting an independent refresh."""
        if (self.point, self.country, self.time_zone) == (
            home_gps(self.hass),
            home_country(self.hass),
            self.hass.config.time_zone,
        ):
            return
        self.point = home_gps(self.hass)
        self.country = home_country(self.hass)
        self.time_zone = self.hass.config.time_zone
        self.open_cache = None
        self.open_fetched = None
        self.async_set_updated_data(Snapshot())
        self.entry.async_create_background_task(
            self.hass, self.async_request_refresh(), "CAP weather home refresh"
        )

    @callback
    def attach(self) -> None:
        """Subscribe to HA home relocation and remove the listener on entry unload."""
        self.entry.async_on_unload(
            self.hass.bus.async_listen(
                EVENT_CORE_CONFIG_UPDATE, self.async_home_changed
            )
        )

    async def _open(self, point: str, now: datetime) -> Source:
        """Bound upstream calls to once per 15 minutes after a successful fetch."""
        if (
            self.open_cache is not None
            and self.open_fetched is not None
            and now - self.open_fetched < timedelta(minutes=15)
        ):
            return self.open_cache
        zone = self.hass.config.time_zone
        result = await fetch_open_meteo(
            self.hass, point, self.entry.data.get(OPEN_MODEL, "best_match")
        )
        if (
            self.point == point
            and home_gps(self.hass) == point
            and self.time_zone == zone == self.hass.config.time_zone
        ):
            self.open_cache = result
            self.open_fetched = now
        return result

    async def _async_update_data(self) -> Snapshot:
        """Fetch separately from alerts, contain source failures, invalidate relocated home data."""
        now = datetime.now(timezone.utc)
        point, country, zone = (
            home_gps(self.hass),
            home_country(self.hass),
            self.hass.config.time_zone,
        )
        if (point, country, zone) != (self.point, self.country, self.time_zone):
            self.point, self.country, self.time_zone = point, country, zone
            self.open_cache = None
            self.open_fetched = None
        data = self.entry.data
        ids = data.get(NATIVE_ENTITIES, [])
        ids = (
            list(dict.fromkeys(e for e in ids if isinstance(e, str)))[:MAX_NATIVE]
            if isinstance(ids, list)
            else []
        )
        expected = tuple(
            ([OPEN_METEO] if data.get(OPEN_METEO) else [])
            + ([BRIGHT_SKY] if data.get(BRIGHT_SKY) else [])
            + ([BRIGHT_RADAR] if data.get(BRIGHT_RADAR) else [])
            + ids
            + (["radar"] if data.get(RADAR_ENTITY) else [])
            + (["local"] if data.get(TEMPERATURE_ENTITY) else [])
        )
        if point is None:
            return Snapshot(missing=expected)
        bound = scope_matches(self.hass, data)
        jobs: list[Any] = []
        if data.get(BRIGHT_SKY) and country == "DE":
            jobs.append(fetch_station(self.hass, point))
        if data.get(OPEN_METEO):
            jobs.append(self._open(point, now))
        if bound:
            jobs.extend(fetch_native(self.hass, entity) for entity in ids)
        if data.get(BRIGHT_RADAR) and country == "DE":
            jobs.append(fetch_radar(self.hass, point, now))
        # One broken provider must not prevent good weather or warning data.
        result = await asyncio.gather(*jobs, return_exceptions=True)
        if (point, country, zone) != (
            home_gps(self.hass),
            home_country(self.hass),
            self.hass.config.time_zone,
        ) or (point, country, zone) != (self.point, self.country, self.time_zone):
            return Snapshot(missing=expected)
        # Native sensors may update during the bounded network calls. Compare
        # their report time with the time at which we actually read them.
        now = datetime.now(timezone.utc)
        sources = [r for r in result if isinstance(r, Source)]
        observation, forecast = next(
            (r for r in result if isinstance(r, tuple)), (None, ())
        )
        radar, radar_type = (
            radar_data(self.hass, str(data.get(RADAR_ENTITY, "")), now)
            if bound
            else (None, None)
        )
        moon = moon_data(self.hass, str(data.get(MOON_ENTITY, "")), now)
        local = (
            local_temperature(self.hass, str(data.get(TEMPERATURE_ENTITY, "")), now)
            if bound
            else None
        )
        return fuse(
            sources,
            expected,
            now,
            moon=moon or local_moon(now, self.hass.config.time_zone),
            radar=radar,
            radar_type=radar_type,
            local=local,
            radar_observation=observation,
            radar_forecast=forecast,
            local_tz=self.hass.config.time_zone,
        )
