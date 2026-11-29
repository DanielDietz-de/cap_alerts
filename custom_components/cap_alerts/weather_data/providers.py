"""Weather adapters: Open-Meteo and explicitly selected native HA providers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, cast
from zoneinfo import ZoneInfo

import aiohttp
from homeassistant.components.weather.const import WeatherEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from ..const import DOMAIN
from ..home_location import home_gps
from ..providers.transport import async_get_clientsession
from .model import (
    CONDITIONS,
    LIMITS,
    MAX_FORECAST_HOURS,
    Sample,
    Source,
    number,
    valid_time,
)

OPEN_MODELS = ("best_match", "icon_seamless", "icon_d2", "icon_eu", "ecmwf_ifs025")
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
# Open-Meteo's best_match includes multiple model families; not independent of MET.
OPEN_FIELDS = {
    "temperature_2m": "temperature",
    "apparent_temperature": "apparent_temperature",
    "dew_point_2m": "dew_point",
    "relative_humidity_2m": "humidity",
    "cloud_cover": "cloud_coverage",
    "pressure_msl": "pressure",
    "wind_speed_10m": "wind_speed",
    "wind_gusts_10m": "wind_gust_speed",
    "wind_direction_10m": "wind_bearing",
    "visibility": "visibility",
    "uv_index": "uv_index",
    "precipitation_probability": "precipitation_probability",
    "precipitation": "precipitation",
    "rain": "rain_rate",
    "showers": "rain_rate",
    "snowfall": "snowfall_rate",
    "shortwave_radiation": "solar_radiation",
}
CURRENT_FIELDS = tuple(k for k in OPEN_FIELDS if k != "precipitation_probability")
FORECAST_FIELDS = tuple(
    k
    for k in OPEN_FIELDS
    if k not in {"rain", "showers", "snowfall", "shortwave_radiation"}
)
# Native model integrations, not arbitrary template weather or recursively fused sources.
NATIVE_PLATFORMS = frozenset(
    {
        "met",
        "open_meteo",
        "openweathermap",
        "accuweather",
        "weatherflow",
        "weatherflow_cloud",
        "pirateweather",
        "brightsky",
        "dwd_weather",
        "dwd",
        "wunderground",
        "environment_canada",
        "buienradar",
        "bom",
    }
)
UNIT_CONVERTERS: dict[str, dict[str, tuple[float, float]]] = {
    "temperature_unit": {"°C": (1, 0), "°F": (5 / 9, -160 / 9), "K": (1, -273.15)},
    "pressure_unit": {
        "hPa": (1, 0),
        "mbar": (1, 0),
        "Pa": (0.01, 0),
        "inHg": (33.8638866667, 0),
        "mmHg": (1.333223874, 0),
        "kPa": (10, 0),
    },
    "wind_speed_unit": {
        "km/h": (1, 0),
        "m/s": (3.6, 0),
        "mph": (1.609344, 0),
        "kn": (1.852, 0),
        "ft/s": (1.09728, 0),
    },
    "visibility_unit": {"km": (1, 0), "mi": (1.609344, 0), "m": (0.001, 0)},
    "precipitation_unit": {"mm": (1, 0), "in": (25.4, 0)},
}
FIELD_UNITS = {
    "temperature": "temperature_unit",
    "apparent_temperature": "temperature_unit",
    "dew_point": "temperature_unit",
    "pressure": "pressure_unit",
    "wind_speed": "wind_speed_unit",
    "wind_gust_speed": "wind_speed_unit",
    "visibility": "visibility_unit",
    "precipitation": "precipitation_unit",
}


def condition(code: Any, is_day: Any = 1) -> str | None:
    """Map WMO weather codes without inventing unknown or unsupported weather."""
    if not isinstance(code, int) or isinstance(code, bool):
        return None
    if code == 0:
        return "clear-night" if is_day == 0 else "sunny"
    if code in {1, 2}:
        return "partlycloudy"
    if code == 3:
        return "cloudy"
    if code in {45, 48}:
        return "fog"
    if code in {51, 53, 55, 56, 57, 61, 63, 66, 67, 80, 81}:
        return "rainy"
    if code in {65, 82}:
        return "pouring"
    if code in {71, 73, 75, 77, 85, 86}:
        return "snowy"
    if code == 95:
        return "lightning-rainy"
    if code in {96, 99}:
        return "hail"
    return None


def _open_values(
    raw: Mapping[str, Any], units: Mapping[str, Any], *, minutes: int | None = None
) -> dict[str, float]:
    """Normalize documented Open-Meteo units, keeping accumulation and rate distinct."""
    result = {}
    expected = {
        "temperature_2m": "°C",
        "apparent_temperature": "°C",
        "dew_point_2m": "°C",
        "relative_humidity_2m": "%",
        "cloud_cover": "%",
        "pressure_msl": "hPa",
        "wind_speed_10m": "km/h",
        "wind_gusts_10m": "km/h",
        "wind_direction_10m": "°",
        "visibility": "m",
        "uv_index": "",
        "precipitation_probability": "%",
        "precipitation": "mm",
        "rain": "mm",
        "showers": "mm",
        "snowfall": "cm",
        "shortwave_radiation": "W/m²",
    }
    for key, target in OPEN_FIELDS.items():
        value = raw.get(key)
        if (
            units.get(key) != expected[key]
            or isinstance(value, bool)
            or not isinstance(value, (float, int))
        ):
            continue
        if key in {"rain", "showers"}:
            continue
        if key == "visibility":
            value /= 1000
        if key in {"rain", "snowfall", "precipitation"} and minutes:
            target = "precipitation_rate" if key == "precipitation" else target
            value *= 60 / minutes
        elif key in {"rain", "snowfall"}:
            continue
        if (v := number(target, value)) is not None:
            result[target] = v
    if minutes and units.get("rain") == units.get("showers") == "mm":
        rain = number("rain_rate", raw.get("rain"))
        showers = number("rain_rate", raw.get("showers"))
        if (
            rain is not None
            and showers is not None
            and (total := number("rain_rate", (rain + showers) * 60 / minutes))
            is not None
        ):
            result["rain_rate"] = total
    return result


def parse_open_meteo(body: Mapping[str, Any], model: str = "best_match") -> Source:
    """Parse bounded UTC current and hourly data, correcting preceding-hour accumulations."""
    raw, units = body["current"], body["current_units"]
    current_time = valid_time(raw["time"], naive_utc=True)
    interval = raw.get("interval")
    if (
        current_time is None
        or interval not in {900, 3600}
        or body.get("utc_offset_seconds") != 0
    ):
        raise ValueError("Invalid Open-Meteo time/interval")
    current = Sample(
        current_time,
        condition(raw.get("weather_code"), raw.get("is_day")),
        _open_values(raw, units, minutes=interval // 60),
    )
    series = body["hourly"]
    hourly_units = body["hourly_units"]
    times = series["time"]
    if not isinstance(times, list) or len(times) > 100 or not times:
        raise ValueError("Invalid Open-Meteo hourly horizon")
    rows = []
    for i, t in enumerate(times):
        stamp = valid_time(t, naive_utc=True)
        if stamp is None:
            continue
        data = {
            k: v[i]
            for k, v in series.items()
            if isinstance(v, list) and len(v) == len(times)
        }
        # Hourly accumulated precipitation/probability describe the previous
        # hour. HA labels the interval by its start; use the following point.
        for key in ("precipitation", "precipitation_probability"):
            values = series.get(key)
            data.pop(key, None)
            if (
                isinstance(values, list)
                and len(values) == len(times)
                and i + 1 < len(times)
                and valid_time(times[i + 1], naive_utc=True)
                == stamp + timedelta(hours=1)
            ):
                data[key] = values[i + 1]
        rows.append(
            Sample(
                stamp,
                condition(data.get("weather_code"), data.get("is_day")),
                _open_values(data, hourly_units),
            )
        )
    return Source(
        "open_meteo",
        "dwd_model" if model.startswith("icon_") else "unknown",
        current,
        tuple(rows),
    )


def parse_open_daily(
    body: Mapping[str, Any], local_tz: str, now: datetime
) -> tuple[dict[str, Any], ...]:
    """Accept only provider daily forecasts with explicit local dates and valid temperatures."""
    if body.get("timezone") not in {local_tz, ZoneInfo(local_tz).key}:
        raise ValueError("Unexpected Open-Meteo daily time zone")
    rows, units = body["daily"], body["daily_units"]
    dates = rows["time"]
    if not isinstance(dates, list) or not 1 <= len(dates) <= 5:
        raise ValueError("Invalid daily horizon")
    if (
        units.get("temperature_2m_max") != "°C"
        or units.get("temperature_2m_min") != "°C"
    ):
        return ()
    zone = ZoneInfo(local_tz)
    today = now.astimezone(zone).date()
    result = []
    seen = set()
    for i, raw_date in enumerate(dates):
        try:
            if not isinstance(raw_date, str) or len(raw_date) != 10:
                continue
            day = date.fromisoformat(raw_date)
        except ValueError:
            continue
        if not today <= day <= today + timedelta(days=4) or day in seen:
            continue
        seen.add(day)

        def field(key: str, index: int = i) -> Any:
            """Read only a column with the same shape as its date axis."""
            values = rows.get(key)
            return (
                values[index]
                if isinstance(values, list) and len(values) == len(dates)
                else None
            )

        high = number("temperature", field("temperature_2m_max"))
        low = number("temperature", field("temperature_2m_min"))
        if high is None or low is None or low > high:
            continue
        item: dict[str, Any] = {
            "datetime": datetime.combine(day, time.min, tzinfo=zone)
            .astimezone(timezone.utc)
            .isoformat(),
            "temperature": high,
            "templow": low,
        }
        code = field("weather_code")
        if (mapped := condition(code, True)) is not None:
            item["condition"] = mapped
        if (
            units.get("precipitation_sum") == "mm"
            and (amount := number("precipitation", field("precipitation_sum")))
            is not None
        ):
            item["precipitation"] = amount
        result.append(item)
    return tuple(sorted(result, key=lambda row: row["datetime"]))


async def _open_daily(
    hass: HomeAssistant, common: dict[str, str], local_tz: str
) -> tuple[dict[str, Any], ...]:
    """Get authoritative local-day forecasts independently of UTC hourly samples."""
    session = async_get_clientsession(hass, "weather_open_meteo")
    params = {
        **common,
        "timezone": local_tz,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum",
    }
    try:
        async with session.get(
            OPEN_METEO_URL,
            params=params,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as response:
            if response.status != 200:
                return ()
            body = await response.json()
        if not isinstance(body, dict):
            return ()
        return parse_open_daily(body, local_tz, datetime.now(timezone.utc))
    except (
        TimeoutError,
        aiohttp.ClientError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return ()


async def fetch_open_meteo(
    hass: HomeAssistant, point: str, model: str = "best_match"
) -> Source:
    """Fetch from the fixed reviewed endpoint, with no redirects or credentials."""
    lat, lon = point.split(",")
    session = async_get_clientsession(hass, "weather_open_meteo")
    if model not in OPEN_MODELS:
        raise ValueError("Invalid Open-Meteo model")
    params = {
        "models": model,
        "latitude": f"{float(lat):.4f}",
        "longitude": f"{float(lon):.4f}",
        "timezone": "GMT",
        "temperature_unit": "celsius",
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
        "forecast_days": "4",
        "current": ",".join((*CURRENT_FIELDS, "weather_code", "is_day")),
        "hourly": ",".join((*FORECAST_FIELDS, "weather_code", "is_day")),
    }
    async with session.get(
        OPEN_METEO_URL,
        params=params,
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=15),
    ) as response:
        if response.status != 200:
            raise ValueError("Open-Meteo unavailable")
        body = await response.json()
    if not isinstance(body, dict):
        raise TypeError("Invalid Open-Meteo payload")
    source = parse_open_meteo(body, model)
    local_tz = hass.config.time_zone
    zone = ZoneInfo(local_tz)
    today = datetime.now(zone).date()
    fractional = any(
        datetime.combine(today + timedelta(days=i), time.min, tzinfo=zone)
        .astimezone(timezone.utc)
        .minute
        != 0
        for i in range(5)
    )
    if fractional:
        common = {
            key: value
            for key, value in params.items()
            if key not in {"timezone", "current", "hourly"}
        }
        source = replace(source, daily=await _open_daily(hass, common, local_tz))
    return source


def native_platform(hass: HomeAssistant, entity_id: str) -> str | None:
    """Allow only explicit registered independent native weather integrations."""
    entry = er.async_get(hass).async_get(entity_id)
    if (
        entry is None
        or entry.domain != "weather"
        or entry.platform == DOMAIN
        or entry.platform not in NATIVE_PLATFORMS
        or entry.disabled_by is not None
    ):
        return None
    config = (
        hass.config_entries.async_get_entry(entry.config_entry_id)
        if entry.config_entry_id
        else None
    )
    if config is not None:
        lat = config.data.get("latitude")
        lon = config.data.get("longitude")
        if (
            not config.data.get("track_home")
            and isinstance(lat, (int, float))
            and isinstance(lon, (int, float))
        ):
            point = home_gps(hass)
            if point is None:
                return None
            home_lat, home_lon = map(float, point.split(","))
            if abs(home_lat - lat) > 0.005 or abs(home_lon - lon) > 0.005:
                return None
    return entry.platform


def native_values(raw: Mapping[str, Any], units: Mapping[str, Any]) -> dict[str, float]:
    """Convert HA's reported user units to canonical metric units, fail closed on unknown units."""
    result = {}
    for key in LIMITS:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if key in FIELD_UNITS:
            factor = UNIT_CONVERTERS[FIELD_UNITS[key]].get(
                units.get(FIELD_UNITS[key], "")
            )
            if factor is None:
                continue
            value = value * factor[0] + factor[1]
        elif key not in {
            "humidity",
            "cloud_coverage",
            "wind_bearing",
            "uv_index",
            "precipitation_probability",
        }:
            continue
        if (v := number(key, value)) is not None:
            result[key] = v
    return result


async def _native_forecast(
    hass: HomeAssistant, entity_id: str, kind: str
) -> list[dict[str, Any]]:
    """Read the public native forecast service without forwarding any user credentials."""
    state = hass.states.get(entity_id)
    feature = (
        WeatherEntityFeature.FORECAST_HOURLY
        if kind == "hourly"
        else WeatherEntityFeature.FORECAST_DAILY
    )
    if state is None or not hass.services.has_service("weather", "get_forecasts"):
        return []
    features = state.attributes.get("supported_features", 0)
    if not isinstance(features, int) or not features & feature:
        return []
    try:
        async with asyncio.timeout(10):
            response = await hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": entity_id, "type": kind},
                blocking=True,
                return_response=True,
            )
        response_map = (response or {}).get(entity_id)
        rows = (
            response_map.get("forecast", []) if isinstance(response_map, dict) else []
        )
        return (
            [
                cast(dict[str, Any], r)
                for r in rows[:MAX_FORECAST_HOURS]
                if isinstance(r, dict)
            ]
            if isinstance(rows, list)
            else []
        )
    except (TimeoutError, HomeAssistantError, AttributeError, TypeError):
        return []


async def fetch_native(hass: HomeAssistant, entity_id: str) -> Source:
    """Consume native Met.no and other selected weather sources without duplicate provider polling."""
    platform = native_platform(hass, entity_id)
    state = hass.states.get(entity_id)
    if platform is None or state is None or state.state not in CONDITIONS:
        raise ValueError("Native weather source unavailable")
    attrs = state.attributes
    current = Sample(state.last_reported, state.state, native_values(attrs, attrs))
    hourly_raw, daily_raw = await asyncio.gather(
        _native_forecast(hass, entity_id, "hourly"),
        _native_forecast(hass, entity_id, "daily"),
    )
    rows = []
    for row in hourly_raw:
        if stamp := valid_time(row.get("datetime")):
            c = row.get("condition")
            rows.append(
                Sample(stamp, c if c in CONDITIONS else None, native_values(row, attrs))
            )
    daily = []
    for row in daily_raw[:7]:
        if stamp := valid_time(row.get("datetime")):
            v = native_values(row, attrs)
            low = native_values({"temperature": row.get("templow")}, attrs).get(
                "temperature"
            )
            if low is not None:
                v["templow"] = low
            daily.append(
                {
                    "datetime": stamp.isoformat(),
                    "condition": row.get("condition")
                    if row.get("condition") in CONDITIONS
                    else None,
                    **v,
                }
            )
    return Source(entity_id, "unknown", current, tuple(rows), tuple(daily))
