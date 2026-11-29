"""Exercise the independent native weather platform and warning coexistence."""

import base64
import struct
import zlib
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cap_alerts.const import DOMAIN
from custom_components.cap_alerts.location import is_fixed_source
from custom_components.cap_alerts.summary import read_source_summary
from custom_components.cap_alerts.weather_data.brightsky import (
    parse_radar,
    parse_station,
)
from custom_components.cap_alerts.weather_data.coordinator import (
    BRIGHT_RADAR,
    BRIGHT_SKY,
    MOON_ENTITY,
    NATIVE_ENTITIES,
    OPEN_METEO,
    OPEN_MODEL,
    RADAR_ENTITY,
    TEMPERATURE_ENTITY,
    local_moon,
    scope_binding,
    scope_matches,
)
from custom_components.cap_alerts.weather_data.model import (
    Sample,
    Source,
    aggregate_daily,
    fuse,
    number,
)
from custom_components.cap_alerts.weather_data.providers import (
    native_platform,
    native_values,
    parse_open_daily,
    parse_open_meteo,
)
from tests.test_summary_contract import register_source, sample

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def set_home(hass):
    hass.config.latitude = 52.52
    hass.config.longitude = 13.40
    hass.config.country = "DE"


def weather_source(name="open_meteo", condition="cloudy", stamp=NOW):
    return Source(
        name,
        "unknown",
        Sample(stamp, condition, {"temperature": 5, "humidity": 80}),
        (Sample(stamp + timedelta(hours=1), condition, {"temperature": 6}),),
    )


def test_fusion_freshness_and_priority():
    primary = weather_source("one")
    secondary = Source(
        "two", "unknown", Sample(NOW, "rainy", {"temperature": 8, "cloud_coverage": 90})
    )
    stale = weather_source("old", "sunny", NOW - timedelta(hours=4))
    result = fuse([primary, secondary, stale], ("one", "two", "old"), NOW)
    assert result.condition == "cloudy"
    assert result.values == {"temperature": 5, "humidity": 80, "cloud_coverage": 90}
    assert result.missing == ("old",)
    assert result.agreement == "disagree"
    assert result.spread["temperature"] == 3
    assert result.provenance["cloud_coverage"] == "two"
    assert result.source_times["one"] == NOW.isoformat()
    assert fuse([], ("one",), NOW).condition is None


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), 150, "5", None])
def test_bad_temperature(value):
    assert number("temperature", value) is None


def test_units_and_open_meteo_accumulation():
    data = {
        "utc_offset_seconds": 0,
        "current": {
            "time": "2026-11-29T12:00",
            "interval": 900,
            "temperature_2m": 4,
            "precipitation": 0.5,
            "weather_code": 61,
        },
        "current_units": {"temperature_2m": "°C", "precipitation": "mm"},
        "hourly": {
            "time": ["2026-11-29T12:00", "2026-11-29T13:00"],
            "precipitation": [1, 2],
            "temperature_2m": [4, 5],
        },
        "hourly_units": {"precipitation": "mm", "temperature_2m": "°C"},
    }
    src = parse_open_meteo(data, "icon_seamless")
    assert src.current.values["precipitation_rate"] == 2
    assert src.hourly[0].values["precipitation"] == 2
    assert "precipitation" not in src.hourly[1].values
    assert src.family == "dwd_model"
    assert native_values(
        {"temperature": 32, "wind_speed": 5, "pressure": 101300},
        {"temperature_unit": "°F", "wind_speed_unit": "m/s", "pressure_unit": "Pa"},
    ) == {"temperature": 0, "wind_speed": 18, "pressure": 1013}
    assert native_values({"temperature": 5}, {}) == {}


def test_radar_and_nowcast():
    def row(minutes, pixel):
        return {
            "timestamp": (NOW + timedelta(minutes=minutes)).isoformat(),
            "source": "RADOLAN::RV::" + NOW.isoformat(),
            "precipitation_5": base64.b64encode(
                zlib.compress(struct.pack("<h", pixel))
            ).decode(),
        }

    data = {
        "bbox": [1, 1, 1, 1],
        "latlon_position": {"x": 0, "y": 0},
        "radar": [
            row(0, 0),
            row(5, 0),
            row(10, 10),
            row(15, 0),
            row(20, -1),
            row(25, 100),
        ],
    }
    obs, forecasts = parse_radar(data, NOW)
    assert obs is not None and len(forecasts) == 3
    result = fuse(
        [weather_source()],
        ("bright_sky_radar",),
        NOW,
        radar_observation=obs,
        radar_forecast=forecasts,
    )
    assert result.radar_rate == 0
    assert result.radar_start == NOW + timedelta(minutes=5)
    assert result.radar_end == NOW + timedelta(minutes=10)
    assert result.condition == "cloudy"
    assert parse_radar(data, NOW + timedelta(hours=1)) == (None, ())
    data["bbox"] = [0, 0, 1199, 1099]
    assert parse_radar(data, NOW) == (None, ())


def test_bright_station_and_daily():
    src = parse_station(
        {
            "weather": {
                "timestamp": NOW.isoformat(),
                "temperature": 4,
                "visibility": 10000,
                "icon": "sleet",
                "precipitation_10": 3,
            }
        }
    )
    assert src.current.condition == "snowy-rainy"
    assert src.current.values == {"temperature": 4, "visibility": 10}
    start = NOW.replace(hour=0)
    rows = tuple(
        Sample(
            start + timedelta(hours=i), "cloudy", {"temperature": i, "precipitation": 1}
        )
        for i in range(24)
    )
    assert aggregate_daily(rows, "UTC")[0]["precipitation"] == 24
    assert aggregate_daily(rows[:-1], "UTC") == ()


async def test_weather_scope_and_native_registry(hass):
    set_home(hass)
    data = scope_binding(hass)
    assert scope_matches(hass, data)
    assert "52.52" not in str(data)
    registry = er.async_get(hass)
    native = registry.async_get_or_create("weather", "met", "native")
    cap = registry.async_get_or_create("weather", DOMAIN, "fused")
    assert native_platform(hass, native.entity_id) == "met"
    assert native_platform(hass, cap.entity_id) is None
    hass.config.latitude = 53.0
    assert not scope_matches(hass, data)
    assert local_moon(NOW, "Europe/Berlin") in {
        "new_moon",
        "waxing_crescent",
        "first_quarter",
        "waxing_gibbous",
        "full_moon",
        "waning_gibbous",
        "last_quarter",
        "waning_crescent",
    }


async def test_weather_entry_lifecycle_and_warning_isolation(
    hass, enable_custom_integrations, hass_admin_user
):
    set_home(hass)
    warning, count = register_source(hass, records=[sample()])
    before = read_source_summary(hass, hass_admin_user, count, NOW.replace(hour=1))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="CAP Weather Home",
        data={
            "provider": "weather_fusion",
            "use_home": True,
            OPEN_METEO: True,
            OPEN_MODEL: "best_match",
            BRIGHT_SKY: False,
            BRIGHT_RADAR: False,
            NATIVE_ENTITIES: [],
            **scope_binding(hass),
        },
    )
    entry.add_to_hass(hass)
    assert not is_fixed_source(entry)
    with patch(
        "custom_components.cap_alerts.weather_data.coordinator.fetch_open_meteo",
        new=AsyncMock(
            side_effect=lambda *a: weather_source(stamp=datetime.now(timezone.utc))
        ),
    ) as fetch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        # Weather startup deliberately performs its first refresh in an entry
        # background task so a slow weather provider cannot block HA startup.
        await hass.async_block_till_done(wait_background_tasks=True)
        entity_id = er.async_get(hass).async_get_entity_id(
            "weather", DOMAIN, f"{entry.entry_id}_weather"
        )
        assert entity_id
        state = hass.states.get(entity_id)
        assert state is not None and state.state == "cloudy"
        assert state.attributes["temperature"] == 5
        assert state.attributes["weather_schema"] == 1
        # The local phase must still be exposed without a native Moon entry.
        assert state.attributes["moon_phase"] == local_moon(
            datetime.now(timezone.utc), hass.config.time_zone
        )
        moon_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_weather_moon_phase"
        )
        assert moon_id is not None
        assert hass.states.get(moon_id).state == state.attributes["moon_phase"]
        assert fetch.await_count
        forecasts = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "hourly"},
            blocking=True,
            return_response=True,
        )
        assert forecasts[entity_id]["forecast"][0]["temperature"] == 6
        assert (
            read_source_summary(hass, hass_admin_user, count, NOW.replace(hour=1))
            == before
        )
        # A failed weather request must not change an existing incident.
        entry.runtime_data.open_cache = None
        fetch.side_effect = ValueError("provider down")
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == "unavailable"
        assert hass.states.get(moon_id).state == local_moon(
            datetime.now(timezone.utc), hass.config.time_zone
        )
        assert (
            read_source_summary(hass, hass_admin_user, count, NOW.replace(hour=1))
            == before
        )
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert warning.runtime_data is not None
        assert (
            read_source_summary(hass, hass_admin_user, count, NOW.replace(hour=1))
            == before
        )


async def test_weather_flow(hass, enable_custom_integrations):
    set_home(hass)
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    form = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": "weather_fusion"}
    )
    assert form["step_id"] == "weather_fusion"
    assert form["description_placeholders"] == {
        "dwd_precipitation_url": "https://github.com/Hoffmann77/ha-dwd-precipitation"
    }
    assert [str(key) for key in form["data_schema"].schema] == [
        OPEN_METEO,
        OPEN_MODEL,
        BRIGHT_SKY,
        BRIGHT_RADAR,
    ]
    empty = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            OPEN_METEO: False,
            OPEN_MODEL: "best_match",
            BRIGHT_SKY: False,
            BRIGHT_RADAR: False,
        },
    )
    assert empty["errors"]["base"] == "invalid_weather_sources"
    with patch(
        "custom_components.cap_alerts.async_setup_entry",
        new=AsyncMock(return_value=True),
    ):
        created = await hass.config_entries.flow.async_configure(
            form["flow_id"],
            {
                OPEN_METEO: True,
                OPEN_MODEL: "icon_seamless",
                BRIGHT_SKY: False,
                BRIGHT_RADAR: True,
            },
        )
        assert created["type"] == "create_entry"
        assert scope_matches(hass, created["data"])
        await hass.async_block_till_done()
        entry = created["result"]
        reconfigure = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        assert reconfigure["step_id"] == "reconfigure_weather_fusion"
        assert (
            reconfigure["description_placeholders"] == form["description_placeholders"]
        )
        updated = await hass.config_entries.flow.async_configure(
            reconfigure["flow_id"],
            {
                OPEN_METEO: True,
                OPEN_MODEL: "best_match",
                BRIGHT_SKY: False,
                BRIGHT_RADAR: False,
            },
        )
        assert updated["type"] == "abort"
        await hass.async_block_till_done()


async def test_weather_flow_rejects_unconfigured_home(hass, enable_custom_integrations):
    hass.config.latitude = 0
    hass.config.longitude = 0
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    form = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": "weather_fusion"}
    )
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            OPEN_METEO: True,
            OPEN_MODEL: "best_match",
            BRIGHT_SKY: False,
            BRIGHT_RADAR: False,
        },
    )
    assert result["errors"] == {"base": "home_location_unavailable"}


async def test_weather_native_fallback_and_relocation(hass, enable_custom_integrations):
    set_home(hass)
    registry = er.async_get(hass)
    native = registry.async_get_or_create("weather", "met", "home")
    hass.states.async_set(
        native.entity_id, "rainy", {"temperature": 7, "temperature_unit": "°C"}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="CAP Weather Home",
        data={
            "provider": "weather_fusion",
            "use_home_location": True,
            OPEN_METEO: True,
            NATIVE_ENTITIES: [native.entity_id],
            **scope_binding(hass),
        },
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.cap_alerts.weather_data.coordinator.fetch_open_meteo",
            new=AsyncMock(side_effect=ValueError("offline")),
        ),
        patch(
            "custom_components.cap_alerts.weather_data.providers._native_forecast",
            new=AsyncMock(return_value=[]),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        hass.states.async_set(
            native.entity_id, "rainy", {"temperature": 7, "temperature_unit": "°C"}
        )
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        entity = registry.async_get_entity_id(
            "weather", DOMAIN, f"{entry.entry_id}_weather"
        )
        assert hass.states.get(entity).state == "rainy"
        assert hass.states.get(entity).attributes["weather_missing_sources"] == [
            OPEN_METEO
        ]
        await hass.config.async_update(latitude=53.0)
        await hass.async_block_till_done()
        assert hass.states.get(entity).state == "unavailable"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def test_rain_rate_only_when_both_components_are_available():
    from custom_components.cap_alerts.weather_data.providers import _open_values

    assert (
        _open_values(
            {"rain": 0.25, "showers": 0.5}, {"rain": "mm", "showers": "mm"}, minutes=15
        )["rain_rate"]
        == 3
    )
    assert "rain_rate" not in _open_values(
        {"rain": 0.25}, {"rain": "mm", "showers": "mm"}, minutes=15
    )


@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        ("Asia/Kolkata", "2026-11-29T18:30:00+00:00"),
        ("Asia/Kathmandu", "2026-11-29T18:15:00+00:00"),
    ],
)
def test_provider_daily_fractional_time_zone_and_incomplete_day(zone, expected):
    body = {
        "timezone": zone,
        "daily": {
            "time": ["2026-11-30", "2026-12-01", "2026-12-02"],
            "temperature_2m_max": [12, None, 4],
            "temperature_2m_min": [3, 0, 5],
            "weather_code": [61, 0, 0],
            "precipitation_sum": [2.4, None, 1],
        },
        "daily_units": {
            "temperature_2m_max": "°C",
            "temperature_2m_min": "°C",
            "precipitation_sum": "mm",
        },
    }
    daily = parse_open_daily(body, zone, NOW)
    assert daily == (
        {
            "datetime": expected,
            "temperature": 12,
            "templow": 3,
            "condition": "rainy",
            "precipitation": 2.4,
        },
    )
    assert (
        fuse(
            [Source("open_meteo", "unknown", Sample(NOW, "rainy"), daily=daily)],
            ("open_meteo",),
            NOW,
            local_tz=zone,
        ).daily
        == daily
    )


async def test_weather_flow_dwd_timestamp_and_removable_optional_sources(
    hass, enable_custom_integrations
):
    set_home(hass)
    registry = er.async_get(hass)
    radar = registry.async_get_or_create(
        "sensor", "dwd_precipitation", "type", translation_key="precipitation_type_now"
    ).entity_id
    moon = registry.async_get_or_create(
        "sensor", "moon", "phase", translation_key="phase"
    ).entity_id
    local = registry.async_get_or_create("sensor", "mqtt", "outside").entity_id
    hass.states.async_set(radar, "rain")
    hass.states.async_set(moon, "full_moon")
    hass.states.async_set(
        local, "3", {"device_class": "temperature", "unit_of_measurement": "°C"}
    )
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    form = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": "weather_fusion"}
    )
    required = {
        OPEN_METEO: True,
        OPEN_MODEL: "best_match",
        BRIGHT_SKY: False,
        BRIGHT_RADAR: False,
    }
    selected = {
        **required,
        RADAR_ENTITY: radar,
        MOON_ENTITY: moon,
        TEMPERATURE_ENTITY: local,
    }
    failed = await hass.config_entries.flow.async_configure(form["flow_id"], selected)
    assert failed["errors"] == {"base": "radar_timestamp_required"}
    hass.states.async_set(
        radar, "rain", {"source_timestamp": datetime.now(timezone.utc).isoformat()}
    )
    with patch(
        "custom_components.cap_alerts.async_setup_entry",
        new=AsyncMock(return_value=True),
    ):
        created = await hass.config_entries.flow.async_configure(
            form["flow_id"], selected
        )
        assert created["type"] == "create_entry"
        entry = created["result"]
        assert all(
            entry.data[key] == selected[key]
            for key in (RADAR_ENTITY, MOON_ENTITY, TEMPERATURE_ENTITY)
        )
        await hass.async_block_till_done()
        reconf = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            reconf["flow_id"], required
        )
        assert result["type"] == "abort"
        assert not any(
            key in entry.data for key in (RADAR_ENTITY, MOON_ENTITY, TEMPERATURE_ENTITY)
        )
        await hass.async_block_till_done()


def _weather_schema(form):
    return {
        str(key): (key, selector)
        for key, selector in form["data_schema"].schema.items()
    }


async def test_weather_reconfigure_add_sources_after_setup(
    hass, enable_custom_integrations
):
    """Late-added compatible sources are offered without creating another hub."""
    set_home(hass)
    registry = er.async_get(hass)
    met = registry.async_get_or_create("weather", "met", "home")
    registry.async_get_or_create("weather", DOMAIN, "recursive")
    registry.async_get_or_create("weather", "template", "template")
    registry.async_get_or_create(
        "sensor", "template", "temp", original_device_class="temperature"
    )
    registry.async_get_or_create("sensor", "mqtt", "unrelated")
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    form = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": "weather_fusion"}
    )
    schema = _weather_schema(form)
    assert set(schema) == {
        OPEN_METEO,
        OPEN_MODEL,
        BRIGHT_SKY,
        BRIGHT_RADAR,
        NATIVE_ENTITIES,
    }
    assert schema[NATIVE_ENTITIES][1].config["include_entities"] == [met.entity_id]
    settings = {
        OPEN_METEO: True,
        OPEN_MODEL: "icon_seamless",
        BRIGHT_SKY: True,
        BRIGHT_RADAR: True,
        NATIVE_ENTITIES: [met.entity_id],
    }
    with patch(
        "custom_components.cap_alerts.async_setup_entry",
        new=AsyncMock(return_value=True),
    ):
        created = await hass.config_entries.flow.async_configure(
            form["flow_id"], settings
        )
        assert created["type"] == "create_entry"
        entry = created["result"]
        original_id, original_unique_id = entry.entry_id, entry.unique_id
        await hass.async_block_till_done()

        options = await hass.config_entries.options.async_init(entry.entry_id)
        assert options["type"] == "abort"
        assert options["reason"] == "weather_reconfigure_only"

        radar = registry.async_get_or_create(
            "sensor",
            "dwd_precipitation",
            "test_hymecng",
            translation_key="precipitation_type_now",
            suggested_object_id="custom_renamed_sensor",
        )
        registry.async_get_or_create(
            "sensor",
            "dwd_precipitation",
            "total",
            translation_key="precipitation_last_1h",
        )
        registry.async_get_or_create(
            "sensor",
            "dwd_precipitation",
            "disabled",
            translation_key="precipitation_type_now",
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        moon = registry.async_get_or_create(
            "sensor", "moon", "phase", translation_key="phase"
        )
        registry.async_get_or_create(
            "sensor", "moon", "other", translation_key="not_phase"
        )
        local = registry.async_get_or_create(
            "sensor", "mqtt", "outdoor", original_device_class="temperature"
        )
        hass.states.async_set(
            radar.entity_id,
            "rain",
            {"source_timestamp": datetime.now(timezone.utc).isoformat()},
        )
        hass.states.async_set(moon.entity_id, "full_moon")
        hass.states.async_set(
            local.entity_id,
            "3",
            {"device_class": "temperature", "unit_of_measurement": "°C"},
        )

        reconf = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        assert reconf["step_id"] == "reconfigure_weather_fusion"
        schema = _weather_schema(reconf)
        for key, entity in (
            (RADAR_ENTITY, radar),
            (MOON_ENTITY, moon),
            (TEMPERATURE_ENTITY, local),
            (NATIVE_ENTITIES, met),
        ):
            assert schema[key][1].config["include_entities"] == [entity.entity_id]
        for key in (OPEN_METEO, OPEN_MODEL, BRIGHT_SKY, BRIGHT_RADAR):
            assert schema[key][0].default() == settings[key]
        assert schema[NATIVE_ENTITIES][0].description["suggested_value"] == [
            met.entity_id
        ]

        # Adding radar does not require the Moon integration or changing existing sources.
        result = await hass.config_entries.flow.async_configure(
            reconf["flow_id"], {**settings, RADAR_ENTITY: radar.entity_id}
        )
        assert result["type"] == "abort"
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        assert entry.entry_id == original_id
        assert entry.unique_id == original_unique_id
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1
        assert all(entry.data[key] == value for key, value in settings.items())
        assert entry.data[RADAR_ENTITY] == radar.entity_id
        assert MOON_ENTITY not in entry.data

        # A registered temporarily unavailable entity is not mistaken for a
        # deleted source. The user can clear it or restore its metadata.
        hass.states.async_set(radar.entity_id, "unavailable")
        reconf = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        schema = _weather_schema(reconf)
        assert schema[RADAR_ENTITY][0].description["suggested_value"] == radar.entity_id
        hass.config_entries.flow.async_abort(reconf["flow_id"])

        # A deleted/disabled optional sensor is no longer offered; saving
        # explicitly removes the incompatible assignment as documented.
        registry.async_update_entity(
            radar.entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
        reconf = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        assert RADAR_ENTITY not in _weather_schema(reconf)
        result = await hass.config_entries.flow.async_configure(
            reconf["flow_id"], settings
        )
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        assert RADAR_ENTITY not in entry.data
        assert all(entry.data[key] == value for key, value in settings.items())


async def test_weather_flow_revalidates_registry_and_preserves_input(
    hass, enable_custom_integrations
):
    set_home(hass)
    registry = er.async_get(hass)
    radar = registry.async_get_or_create(
        "sensor", "dwd_precipitation", "type", translation_key="precipitation_type_now"
    )
    hass.states.async_set(radar.entity_id, "rain")
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    form = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": "weather_fusion"}
    )
    settings = {
        OPEN_METEO: True,
        OPEN_MODEL: "icon_seamless",
        BRIGHT_SKY: True,
        BRIGHT_RADAR: True,
        RADAR_ENTITY: radar.entity_id,
    }
    failed = await hass.config_entries.flow.async_configure(form["flow_id"], settings)
    assert failed["errors"] == {"base": "radar_timestamp_required"}
    schema = _weather_schema(failed)
    assert schema[RADAR_ENTITY][0].description["suggested_value"] == radar.entity_id
    assert schema[OPEN_METEO][0].default() is True
    assert schema[OPEN_MODEL][0].default() == "icon_seamless"
    registry.async_update_entity(
        radar.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    failed = await hass.config_entries.flow.async_configure(form["flow_id"], settings)
    assert failed["errors"] == {"base": "invalid_weather_sources"}
    assert RADAR_ENTITY not in _weather_schema(failed)


async def test_weather_local_sensor_report_during_provider_fetch(
    hass, enable_custom_integrations
):
    import asyncio

    set_home(hass)
    entity = (
        er.async_get(hass).async_get_or_create("sensor", "mqtt", "outside").entity_id
    )
    attrs = {"device_class": "temperature", "unit_of_measurement": "°C"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="CAP Weather Home",
        data={
            "provider": "weather_fusion",
            "use_home_location": True,
            OPEN_METEO: True,
            TEMPERATURE_ENTITY: entity,
            **scope_binding(hass),
        },
    )
    entry.add_to_hass(hass)

    async def fetch(*args):
        await asyncio.sleep(0.01)
        hass.states.async_set(entity, "11", attrs)
        return weather_source(stamp=datetime.now(timezone.utc))

    with patch(
        "custom_components.cap_alerts.weather_data.coordinator.fetch_open_meteo",
        side_effect=fetch,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await entry.runtime_data.async_refresh()
        assert entry.runtime_data.data.values["temperature"] == 11
        assert entry.runtime_data.data.provenance["temperature"] == "local"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
