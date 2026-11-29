"""A location can be clear only with fresh, complete required sources."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cap_alerts.const import DOMAIN
from custom_components.cap_alerts.location import (
    effective_options,
    location_snapshot,
    source_fingerprint,
    source_health,
)
from custom_components.cap_alerts.providers.bbk import (
    BBK_CHANNELS,
    BBK_MAPDATA_URL,
    BBKProvider,
)
from custom_components.cap_alerts.providers.quality import (
    capture_issues,
    mark_incomplete,
)
from tests.conftest import StubSession, make_alert

NOW = datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc)


def source(provider="bbk", **kw):
    data = {"provider": provider, "gps_loc": "51.0,6.0"}
    entry = SimpleNamespace(
        entry_id=provider,
        domain=DOMAIN,
        data=data,
        options={},
        state=ConfigEntryState.LOADED,
        disabled_by=None,
    )
    entry.runtime_data = SimpleNamespace(
        config_entry=entry,
        last_update_success=True,
        last_update_success_time=NOW,
        last_update_failure_time=None,
        last_poll_attempt=NOW,
        last_partial_poll=None,
        update_interval=timedelta(seconds=300),
        poll_issues=(),
        data={},
    )
    for k, v in kw.items():
        setattr(entry.runtime_data, k, v)
    return entry


def group(*entries):
    expected = {
        e.entry_id: {"scope": source_fingerprint(e), "provider": e.data["provider"]}
        for e in entries
    }
    hass = MagicMock()
    hass.config_entries.async_get_entry.side_effect = {
        e.entry_id: e for e in entries
    }.get
    return hass, expected


def test_clear_only_when_all_complete_and_fresh():
    bbk, dwd = source(), source("dwd")
    hass, required = group(bbk, dwd)
    state, data = location_snapshot(hass, required, NOW)
    assert state == "clear" and data["all_clear"]
    assert data["healthy_sources"] == 2 and data["coverage"] == "complete"
    state, data = location_snapshot(hass, required, NOW + timedelta(hours=1))
    assert state == "degraded" and not data["all_clear"]
    assert data["sources"][0]["status"] == "stale"


def test_partial_zero_never_clear_and_does_not_replace_complete_time():
    bbk = source(poll_issues=("index:mowas",), last_partial_poll=NOW)
    dwd = source("dwd")
    hass, required = group(bbk, dwd)
    state, data = location_snapshot(hass, required, NOW)
    assert state == "degraded" and data["active_count"] == 0
    assert data["sources"][0]["issues"] == ["index:mowas"]
    assert not data["all_clear"]
    assert data["last_successful_poll"] == NOW.isoformat()


def test_warning_preserved_in_degraded_state_and_drill_excluded():
    bbk = source(
        poll_issues=("index:biwapp",),
        data={
            "live": make_alert(
                id="live", provider="bbk", status="Actual", severity_normalized="severe"
            ),
            "test": make_alert(id="test", status="Test", severity_normalized="extreme"),
            "expired": make_alert(id="expired", expires="2026-01-01T00:00:00+00:00"),
            "future": make_alert(
                id="future",
                onset="2026-11-29T02:00:00+00:00",
                severity_normalized="minor",
            ),
        },
    )
    hass, required = group(bbk)
    state, data = location_snapshot(hass, required, NOW)
    assert state == "warning" and data["coverage"] == "degraded"
    assert data["active_count"] == data["upcoming_count"] == 1
    assert data["severity"] == "severe"
    assert data["unconfirmed_count"] == 2


def test_missing_changed_and_uninitialized_sources_never_clear():
    bbk = source(last_update_success_time=None)
    dwd = source("dwd")
    hass, required = group(bbk, dwd)
    dwd.data = {**dwd.data, "gps_loc": "52.0,6.0"}
    assert location_snapshot(hass, required, NOW)[0] == "unknown"
    hass.config_entries.async_get_entry.side_effect = {"bbk": bbk}.get
    assert (
        location_snapshot(hass, required, NOW)[1]["sources"][1]["status"] == "missing"
    )
    bbk.state = ConfigEntryState.NOT_LOADED
    assert location_snapshot(hass, required, NOW)[0] == "unknown"


def test_unavailable_source_keeps_warning():
    entry = source(
        last_update_success=False,
        data={"a": make_alert(status="Actual", severity_normalized="moderate")},
    )
    hass, required = group(entry)
    assert source_health(entry.runtime_data, NOW)["status"] == "unavailable"
    assert location_snapshot(hass, required, NOW)[0] == "warning"


def test_dwd_relay_deduplicated_and_fallback_restored(freezer):
    freezer.move_to(NOW)
    bbk = source(
        data={
            "b": make_alert(
                provider="bbk",
                identifier="dwd.alert.DEU",
                parameters={"bbk_channel": "dwd"},
                severity_normalized="severe",
            )
        }
    )
    dwd = source(
        "dwd",
        data={
            "d": make_alert(
                provider="dwd", identifier="alert.ENG", severity_normalized="severe"
            )
        },
    )
    hass, required = group(bbk, dwd)
    location = SimpleNamespace(
        data={"provider": "location_status", "location_sources": required},
        disabled_by=None,
    )
    hass.config_entries.async_entries.return_value = [bbk, dwd, location]
    options = {"bbk_include_dwd": False}
    assert effective_options(hass, bbk, options) == options
    assert location_snapshot(hass, required, NOW)[1]["active_count"] == 1
    dwd.runtime_data.poll_issues = ("poll_failed",)
    assert effective_options(hass, bbk, options)["bbk_include_dwd"] is True


@pytest.mark.asyncio
async def test_real_bbk_partial_and_recovery_flags():
    urls = {
        channel: BBK_MAPDATA_URL.format(channel=channel) for channel in BBK_CHANNELS
    }
    responses = {url: "[]" for url in urls.values()}
    responses[urls["mowas"]] = [(503, ""), "[]"]
    session = StubSession(responses)
    provider = BBKProvider()
    with capture_issues() as issues:
        result = await provider.async_fetch(session, {"gps_loc": "51.0,6.0"}, {})
        assert result == [] and "index:mowas" in issues
    with capture_issues() as issues:
        result = await provider.async_fetch(session, {"gps_loc": "51.0,6.0"}, {})
        assert result == [] and not issues
    # Captures do not leak across refreshes.
    mark_incomplete("outside")


@pytest.mark.asyncio
async def test_location_flow(hass, enable_custom_integrations):
    entry = MockConfigEntry(
        domain=DOMAIN, title="BBK", data={"provider": "bbk", "zone_id": "051110000000"}
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "location_status"}
    )
    assert result["step_id"] == "location_status"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"location_name": "Home", "location_sources": []}
    )
    assert result["errors"]["base"] == "invalid_location_sources"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"location_name": "Home", "location_sources": [entry.entry_id]},
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    loc = result["result"]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": loc.entry_id}
    )
    assert result["step_id"] == "reconfigure_location_status"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"location_name": "Heimat", "location_sources": [entry.entry_id]},
    )
    assert result["type"] == "abort"
    result = await hass.config_entries.options.async_init(loc.entry_id)
    assert result["type"] == "abort"


def test_upstream_snapshot_deadline_limits_clear():
    deadline = NOW + timedelta(seconds=10)
    dwd = source("dwd")
    dwd.runtime_data.provider = SimpleNamespace(snapshot_valid_until=deadline)
    hass, required = group(dwd)
    assert (
        location_snapshot(hass, required, NOW)[1]["fresh_until"] == deadline.isoformat()
    )
    state, data = location_snapshot(hass, required, deadline)
    assert state == "degraded" and not data["all_clear"]
