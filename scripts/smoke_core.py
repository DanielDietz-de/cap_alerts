#!/usr/bin/env python3
"""Smoke-test config flow and entity lifecycle on the reference HA Core."""

import asyncio
import importlib
import logging
import shutil
import socket
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from homeassistant import bootstrap, loader
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

logging.basicConfig(level=logging.WARNING)


async def run():
    with tempfile.TemporaryDirectory(prefix="cap-dwd-core-") as temp:
        path = Path(temp)
        shutil.copytree(
            Path(__file__).resolve().parents[1] / "custom_components" / "cap_alerts",
            path / "custom_components" / "cap_alerts",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        sys.path.insert(0, temp)
        hass = HomeAssistant(temp)
        loader.async_setup(hass)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        try:
            assert (
                await bootstrap.async_from_config_dict(
                    {
                        "homeassistant": {
                            "latitude": 51.23,
                            "longitude": 6.78,
                            "time_zone": "Europe/Berlin",
                            "country": "DE",
                        },
                        "http": {"server_host": "127.0.0.1", "server_port": port},
                    },
                    hass,
                )
                is hass
            )
            print("bootstrap complete", flush=True)
            await hass.async_start()
            print("core started", flush=True)
            provider = importlib.import_module(
                "custom_components.cap_alerts.providers.dwd"
            )
            model = importlib.import_module("custom_components.cap_alerts.model")

            validated = []
            fetched = []

            async def validate(self, *args, **kwargs):
                validated.append((self.name, args[1].get("gps_loc")))

            warning = True

            async def fetch(self, *args, **kwargs):
                fetched.append((self.name, args[1].get("gps_loc")))
                if not warning:
                    return []
                return [
                    model.CAPAlert(
                        id="smoke",
                        identifier="smoke",
                        event="FROST",
                        severity="Minor",
                        msg_type="Alert",
                        status="Actual",
                        scope="Public",
                        provider="dwd",
                        expires="2099-01-01T00:00:00+00:00",
                    )
                ]

            with (
                patch.object(provider.DWDProvider, "async_validate_config", validate),
                patch.object(provider.DWDProvider, "async_fetch", fetch),
            ):
                r = await hass.config_entries.flow.async_init(
                    "cap_alerts", context={"source": "user"}
                )
                for step in ("weather_warnings", "dwd", "dwd_home"):
                    r = await hass.config_entries.flow.async_configure(
                        r["flow_id"], {"next_step_id": step}
                    )
                r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
                assert r["type"] == "create_entry", r
                await hass.async_block_till_done()
                entry = hass.config_entries.async_entries("cap_alerts")[0]
                print(
                    "entry",
                    entry.state,
                    "entities",
                    [
                        (s.entity_id, s.state)
                        for s in hass.states.async_all()
                        if "cap_alerts" in s.entity_id
                    ],
                    flush=True,
                )
                assert entry.state is ConfigEntryState.LOADED, entry.state
                assert entry.data.get("use_home_location") is True
                assert "gps_loc" not in entry.data
                assert ("dwd", "51.23,6.78") in fetched
                assert any(
                    s.entity_id.endswith("_alert_count") and s.state == "1"
                    for s in hass.states.async_all()
                )
                bbk = importlib.import_module(
                    "custom_components.cap_alerts.providers.bbk"
                )
                quality = importlib.import_module(
                    "custom_components.cap_alerts.providers.quality"
                )
                partial = False

                async def fetch_bbk(self, *args, **kwargs):
                    fetched.append((self.name, args[1].get("gps_loc")))
                    if partial:
                        quality.mark_incomplete("index:mowas")
                    return []

                with (
                    patch.object(bbk.BBKProvider, "async_validate_config", validate),
                    patch.object(bbk.BBKProvider, "async_fetch", fetch_bbk),
                ):
                    r = await hass.config_entries.flow.async_init(
                        "cap_alerts", context={"source": "user"}
                    )
                    for step in ("civil_warnings", "bbk", "bbk_home"):
                        r = await hass.config_entries.flow.async_configure(
                            r["flow_id"], {"next_step_id": step}
                        )
                    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
                    assert r["type"] == "create_entry", r
                    await hass.async_block_till_done()
                    b = r["result"]
                    r = await hass.config_entries.flow.async_init(
                        "cap_alerts", context={"source": "user"}
                    )
                    r = await hass.config_entries.flow.async_configure(
                        r["flow_id"], {"next_step_id": "location_status"}
                    )
                    r = await hass.config_entries.flow.async_configure(
                        r["flow_id"],
                        {
                            "location_name": "Smoke",
                            "location_sources": [entry.entry_id, b.entry_id],
                        },
                    )
                    assert r["type"] == "create_entry", r
                    await hass.async_block_till_done()
                    location = r["result"]

                    def overlay():
                        return next(
                            state
                            for state in hass.states.async_all()
                            if state.entity_id.endswith("_location_status")
                        )

                    assert overlay().state == "warning"
                    warning = False
                    await entry.runtime_data.async_refresh()
                    await hass.async_block_till_done()
                    assert overlay().state == "clear", overlay()
                    success = b.runtime_data.last_update_success_time
                    partial = True
                    await b.runtime_data.async_refresh()
                    await hass.async_block_till_done()
                    assert overlay().state == "degraded", overlay()
                    assert overlay().attributes["all_clear"] is False
                    assert overlay().attributes["active_count"] == 0
                    assert b.runtime_data.last_update_success_time == success
                    assert any(
                        state.entity_id.endswith("bbk_alert_count")
                        and state.state == "unavailable"
                        for state in hass.states.async_all()
                    )
                    partial = False
                    await b.runtime_data.async_refresh()
                    await hass.async_block_till_done()
                    assert overlay().state == "clear", overlay()
                    print(
                        "PASS location aggregation, BBK partial outage, last-success clock and recovery",
                        flush=True,
                    )
                    # A real core configuration event rebuilds both home sources,
                    # while the configured location aggregate keeps its identity.
                    warning = True
                    await entry.runtime_data.async_refresh()
                    await hass.async_block_till_done()
                    assert overlay().state == "warning"
                    old_dwd, old_bbk = entry.runtime_data, b.runtime_data
                    warning = False
                    partial = True
                    await hass.config.async_update(latitude=51.24, longitude=6.79)
                    await hass.async_block_till_done()
                    assert entry.state is ConfigEntryState.LOADED, entry.state
                    assert b.state is ConfigEntryState.LOADED, b.state
                    assert (
                        entry.runtime_data is not old_dwd
                        and b.runtime_data is not old_bbk
                    )
                    assert (
                        not old_dwd.home_scope_current
                        and not old_bbk.home_scope_current
                    )
                    assert ("dwd", "51.24,6.79") in validated and (
                        "bbk",
                        "51.24,6.79",
                    ) in validated
                    assert ("dwd", "51.24,6.79") in fetched and (
                        "bbk",
                        "51.24,6.79",
                    ) in fetched
                    await entry.runtime_data.async_refresh()
                    await b.runtime_data.async_refresh()
                    await hass.async_block_till_done()
                    assert overlay().state == "degraded", overlay()
                    assert (
                        not overlay().attributes["all_clear"]
                        and overlay().attributes["active_count"] == 0
                    )
                    partial = False
                    await b.runtime_data.async_refresh()
                    await hass.async_block_till_done()
                    assert overlay().state == "clear", overlay()
                    print(
                        "PASS actual HA home relocation, revalidation, stable group and partial recovery",
                        flush=True,
                    )
                    # Install the optional weather entry beside real DWD, BBK
                    # and location-status entries using deterministic source data.
                    weather_model = importlib.import_module(
                        "custom_components.cap_alerts.weather_data.model"
                    )
                    weather_coord = importlib.import_module(
                        "custom_components.cap_alerts.weather_data.coordinator"
                    )
                    weather_failed = False

                    async def fetch_weather(*args):
                        if weather_failed:
                            raise ValueError("synthetic weather outage")
                        now = datetime.now(timezone.utc)
                        return weather_model.Source(
                            "open_meteo",
                            "unknown",
                            weather_model.Sample(
                                now, "rainy", {"temperature": 6, "humidity": 90}
                            ),
                            (
                                weather_model.Sample(
                                    now + timedelta(hours=1),
                                    "cloudy",
                                    {"temperature": 7},
                                ),
                            ),
                        )

                    with patch.object(weather_coord, "fetch_open_meteo", fetch_weather):
                        r = await hass.config_entries.flow.async_init(
                            "cap_alerts", context={"source": "user"}
                        )
                        r = await hass.config_entries.flow.async_configure(
                            r["flow_id"], {"next_step_id": "weather_fusion"}
                        )
                        assert not {"radar_type_entity", "moon_entity"} & {
                            str(key) for key in r["data_schema"].schema
                        }
                        r = await hass.config_entries.flow.async_configure(
                            r["flow_id"],
                            {
                                "open_meteo": True,
                                "open_model": "best_match",
                                "bright_sky": False,
                                "bright_sky_radar": False,
                            },
                        )
                        assert r["type"] == "create_entry", r
                        w = r["result"]
                        await hass.async_block_till_done()
                        assert w.state is ConfigEntryState.LOADED, w.state
                        wid = next(
                            s.entity_id
                            for s in hass.states.async_all()
                            if s.entity_id.startswith("weather.cap_weather")
                        )
                        # Background coordinator setup intentionally does not block HA start.
                        async with asyncio.timeout(10):
                            while hass.states.get(wid).state != "rainy":
                                await asyncio.sleep(0.05)
                        assert hass.states.get(wid).state == "rainy"
                        forecast = await hass.services.async_call(
                            "weather",
                            "get_forecasts",
                            {"entity_id": wid, "type": "hourly"},
                            blocking=True,
                            return_response=True,
                        )
                        assert forecast[wid]["forecast"][0]["temperature"] == 7
                        assert overlay().state == "clear"
                        # A source installed later must appear without a new hub.
                        registry = er.async_get(hass)
                        type_sensor = registry.async_get_or_create(
                            "sensor",
                            "dwd_precipitation",
                            "late_hymecng",
                            translation_key="precipitation_type_now",
                        )
                        registry.async_get_or_create(
                            "sensor",
                            "dwd_precipitation",
                            "late_total",
                            translation_key="precipitation_last_1h",
                        )
                        hass.states.async_set(
                            type_sensor.entity_id,
                            "rain",
                            {
                                "source_timestamp": datetime.now(
                                    timezone.utc
                                ).isoformat()
                            },
                        )
                        original_id, original_unique_id = w.entry_id, w.unique_id
                        r = await hass.config_entries.flow.async_init(
                            "cap_alerts",
                            context={"source": "reconfigure", "entry_id": w.entry_id},
                        )
                        schema = {
                            str(key): value
                            for key, value in r["data_schema"].schema.items()
                        }
                        assert schema["radar_type_entity"].config[
                            "include_entities"
                        ] == [type_sensor.entity_id]
                        assert "moon_entity" not in schema
                        r = await hass.config_entries.flow.async_configure(
                            r["flow_id"],
                            {
                                "open_meteo": True,
                                "open_model": "best_match",
                                "bright_sky": False,
                                "bright_sky_radar": False,
                                "radar_type_entity": type_sensor.entity_id,
                            },
                        )
                        assert r["reason"] == "reconfigure_successful", r
                        await hass.async_block_till_done()
                        assert (
                            w.entry_id == original_id
                            and w.unique_id == original_unique_id
                        )
                        assert w.data["radar_type_entity"] == type_sensor.entity_id
                        async with asyncio.timeout(10):
                            while (
                                state := hass.states.get(wid)
                            ) is None or state.state != "rainy":
                                await asyncio.sleep(0.05)
                        assert w.runtime_data.data.precipitation_type == "rain"
                        assert w.runtime_data.data.moon_phase is not None
                        assert overlay().state == "clear"
                        print(
                            "PASS optional-source discovery and late reconfiguration, unchanged entity IDs",
                            flush=True,
                        )
                        partial = True
                        await b.runtime_data.async_refresh()
                        await hass.async_block_till_done()
                        assert overlay().state == "degraded"
                        assert hass.states.get(wid).state == "rainy"
                        # Simulate both weather data sources being unavailable;
                        # valid HymecNG type would otherwise still supply a condition.
                        hass.states.async_set(type_sensor.entity_id, "unavailable")
                        weather_failed = True
                        w.runtime_data.open_cache = None
                        await w.runtime_data.async_refresh()
                        await hass.async_block_till_done()
                        assert hass.states.get(wid).state == "unavailable"
                        assert overlay().state == "degraded"
                        partial = False
                        await b.runtime_data.async_refresh()
                        await hass.async_block_till_done()
                        assert overlay().state == "clear"
                        assert await hass.config_entries.async_unload(w.entry_id)
                        await hass.async_block_till_done()
                        assert overlay().state == "clear"
                        print(
                            "PASS independent weather and DWD/BBK lifecycle, native forecasts and both outage directions",
                            flush=True,
                        )
                    assert await hass.config_entries.async_unload(location.entry_id)
                    assert await hass.config_entries.async_unload(b.entry_id)
                assert await hass.config_entries.async_unload(entry.entry_id)
            print(
                f"PASS HA {__version__} config flow, setup, alert entity, unload",
                flush=True,
            )
        finally:
            await hass.async_stop(force=True)


asyncio.run(run())
