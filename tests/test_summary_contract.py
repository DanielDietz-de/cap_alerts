"""Verify the shared CAP summary with real HA entity ACLs and wire framing."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cap_alerts.const import DOMAIN
from custom_components.cap_alerts.location import (
    location_snapshot,
    source_fingerprint,
    source_health,
)
from custom_components.cap_alerts.providers.dwd import DWDProvider
from custom_components.cap_alerts.summary import read_source_summary
from custom_components.cap_alerts.websocket import async_register
from tests.conftest import make_alert

NOW = datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc)


def register_source(hass, provider="dwd", *, records=(), **overrides):
    """Install an in-memory coordinator fixture, not a network integration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        state=ConfigEntryState.LOADED,
        data={"provider": provider, "gps_loc": "51.0,6.0"},
    )
    entry.add_to_hass(hass)
    runtime = {
        "config_entry": entry,
        "last_update_success": True,
        "last_update_success_time": NOW,
        "last_update_failure_time": None,
        "last_poll_attempt": NOW,
        "last_partial_poll": None,
        "update_interval": timedelta(seconds=300),
        "poll_issues": (),
        "data": {a.id: a for a in records},
    }
    runtime.update(overrides)
    entry.runtime_data = SimpleNamespace(**runtime)
    registry = er.async_get(hass)
    sensor = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_count",
        config_entry=entry,
        suggested_object_id=f"example_{provider}_count",
    )
    return entry, sensor.entity_id


def sample(id="a", severity="severe", **fields):
    """Construct an actual normalized CAP incident with deterministic timing."""
    return make_alert(
        id=id,
        provider="dwd",
        status="Actual",
        phase="new",
        severity_normalized=severity,
        **fields,
    )


@pytest.mark.parametrize("severity", ["minor", "moderate", "severe", "extreme"])
async def test_all_severity_tiers_and_future_boundary(hass, hass_admin_user, severity):
    """Exact CAP tiers survive the projection; future is not active yet."""
    alert = sample(severity=severity, onset=(NOW + timedelta(minutes=1)).isoformat())
    _, sensor = register_source(hass, records=[alert])
    row = read_source_summary(hass, hass_admin_user, sensor, NOW)
    assert row["coverage"] == "complete"
    assert row["active"] == {"count": 0, "severity": "none", "top": None}
    assert row["upcoming"]["severity"] == severity
    assert row["next_transition_at"] == alert.onset
    row = read_source_summary(hass, hass_admin_user, sensor, NOW + timedelta(minutes=1))
    assert row["active"]["severity"] == severity
    assert row["upcoming"]["count"] == 0


async def test_future_advisory_missing_timing_and_bounded_top(hass, hass_admin_user):
    """A forecast-only severe advisory cannot conceal a current warning."""
    alerts = [
        sample(
            id=f"future-{i}",
            severity="extreme",
            urgency="Future",
            onset=NOW.isoformat(),
        )
        for i in range(15)
    ]
    alerts.append(sample(id="now", severity="moderate", effective=NOW.isoformat()))
    alerts.append(sample(id="uncertain", severity="unknown", onset="not-a-date"))
    entry, sensor = register_source(hass, records=alerts)
    state, attrs = location_snapshot(
        hass,
        {entry.entry_id: {"scope": source_fingerprint(entry), "provider": "dwd"}},
        NOW,
    )
    assert state == "warning" and attrs["coverage"] == "degraded"
    assert attrs["alerts_truncated"] and attrs["uncertain_count"] == 1
    assert attrs["top_active"]["id"] == "now"
    row = read_source_summary(hass, hass_admin_user, sensor, NOW)
    assert row["coverage"] == "partial"
    assert row["active"]["count"] == 2 and row["active"]["severity"] == "moderate"
    assert row["upcoming"]["count"] == 15 and row["upcoming"]["top"]["advisory"] is True


async def test_partial_empty_and_dwd_publication_deadline(hass, hass_admin_user):
    """The last successful poll cannot extend the authority's original ZIP."""
    provider = DWDProvider()
    provider.snapshot_valid_until = NOW + timedelta(seconds=10)
    entry, sensor = register_source(hass, provider="dwd", poll_issues=("index:failed",))
    entry.runtime_data.provider = provider
    row = read_source_summary(hass, hass_admin_user, sensor, NOW)
    assert row["active"]["count"] is None and row["active"]["severity"] == "unknown"
    entry.runtime_data.poll_issues = ()
    assert source_health(entry.runtime_data, NOW)["complete"]
    assert (
        read_source_summary(hass, hass_admin_user, sensor, NOW + timedelta(seconds=10))[
            "coverage"
        ]
        == "stale"
    )
    entry.runtime_data.data = None
    assert (
        read_source_summary(hass, hass_admin_user, sensor, NOW)["coverage"] == "unknown"
    )


async def test_read_only_and_restricted_entity_access(
    hass, hass_admin_user, hass_read_only_user
):
    """A normal HA read-only user can read; restricted ACLs cannot leak alerts."""
    entry, sensor = register_source(hass, records=[sample()])
    registry = er.async_get(hass)
    renamed = registry.async_update_entity(
        sensor, new_entity_id="sensor.renamed_warning_count"
    ).entity_id
    assert not hass_read_only_user.is_admin
    assert (
        read_source_summary(hass, hass_read_only_user, renamed, NOW)["active"][
            "severity"
        ]
        == "severe"
    )
    assert read_source_summary(hass, hass_admin_user, sensor, NOW)["provider"] is None
    user = MagicMock()
    user.permissions.access_all_entities.return_value = False
    user.permissions.check_entity.side_effect = lambda entity_id, _: (
        entity_id == renamed
    )
    assert read_source_summary(hass, user, renamed, NOW)["provider"] is None
    incident = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_dwd_a",
        config_entry=entry,
        suggested_object_id="restricted_incident",
    ).entity_id
    assert read_source_summary(hass, user, renamed, NOW)["active"]["count"] is None
    user.permissions.check_entity.side_effect = lambda entity_id, _: (
        entity_id in (renamed, incident)
    )
    assert (
        read_source_summary(hass, user, renamed, NOW)["active"]["severity"] == "severe"
    )
    user.permissions.check_entity.return_value = False
    user.permissions.check_entity.side_effect = None
    assert read_source_summary(hass, user, renamed, NOW)["provider"] is None


async def test_websocket_schema_and_selected_scopes(
    hass, hass_ws_client, hass_read_only_access_token
):
    """Exercise the actual authenticated websocket, including schema rejection."""
    now = datetime.now(timezone.utc)
    _, first = register_source(
        hass,
        records=[sample(expires=(now + timedelta(days=1)).isoformat())],
        last_update_success_time=now,
        last_poll_attempt=now,
    )
    _, second = register_source(
        hass, provider="bbk", last_update_success_time=now, last_poll_attempt=now
    )
    client = await hass_ws_client(access_token=hass_read_only_access_token)
    async_register(hass)
    await client.send_json_auto_id(
        {"type": "cap_alerts/summary", "entity_ids": [first]}
    )
    reply = await client.receive_json()
    assert reply["success"] and reply["result"]["schema"] == 1
    assert [row["entity_id"] for row in reply["result"]["sources"]] == [first]
    assert reply["result"]["sources"][0]["active"]["severity"] == "severe"
    for selectors in (
        [],
        [first, first],
        ["bad"],
        [f"sensor.example_{i}" for i in range(13)],
    ):
        await client.send_json_auto_id(
            {"type": "cap_alerts/summary", "entity_ids": selectors}
        )
        assert not (await client.receive_json())["success"]
    await client.send_json_auto_id(
        {"type": "cap_alerts/summary", "entity_ids": [second, "sensor.missing"]}
    )
    reply = await client.receive_json()
    assert reply["success"] and len(reply["result"]["sources"]) == 2
    assert reply["result"]["sources"][0]["active"]["count"] == 0
    assert reply["result"]["sources"][1]["active"]["count"] is None
    await client.close()


async def test_shared_consumer_fixture(hass, hass_admin_user):
    """The versioned frontend fixture is generated by actual producer behavior."""
    import json
    from pathlib import Path

    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "cap-summary-v1.json").read_text()
    )
    _, first = register_source(
        hass,
        records=[
            sample(
                id="example-incident",
                headline="Example warning",
                event="Storm",
                onset="2026-11-29T00:30:00+00:00",
                expires="2026-11-29T02:00:00+00:00",
            )
        ],
    )
    _, second = register_source(hass, provider="bbk", poll_issues=("index:mowas",))
    result = {
        "schema": 1,
        "observed_at": NOW.isoformat(),
        "sources": [
            read_source_summary(hass, hass_admin_user, selector, NOW)
            for selector in (first, second)
        ],
    }
    assert result == fixture
