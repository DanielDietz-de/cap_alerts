"""Read-only summary projection of the existing location snapshot.

The caller supplies stable count-entity selectors. No provider, network request,
new state write, or privileged registry enumeration is performed by this API.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import CONF_PROVIDER, DOMAIN
from .location import _live, is_fixed_source, location_snapshot, source_fingerprint


def _unknown(entity_id: str) -> dict[str, Any]:
    """Keep missing, forbidden and unsupported selectors indistinguishable."""
    return {
        "entity_id": entity_id,
        "provider": None,
        "coverage": "unknown",
        "last_success": None,
        "valid_until": None,
        "next_transition_at": None,
        "active": {"count": None, "severity": "unknown", "top": None},
        "upcoming": {"count": None, "severity": "unknown", "top": None},
    }


def _group(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    """Project a group without claiming a verified zero on partial coverage."""
    count = snapshot[f"{name}_count"]
    top = snapshot[f"top_{name}"]
    return {
        "count": count if count or snapshot["coverage"] == "complete" else None,
        "severity": snapshot[f"{name}_severity"],
        "top": None
        if top is None
        else {
            "id": top["id"],
            "headline": top["headline"] or top["event"],
            "event": top["event"],
            "starts_at": top["onset"],
            "expires_at": top["expires"],
            "stale": top["stale"],
            "advisory": top["advisory"],
            "confirmed": top["confirmed"],
            "timing_unknown": top["timing_unknown"],
        },
    }


def read_source_summary(
    hass: HomeAssistant, user: User, entity_id: str, now: datetime
) -> dict[str, Any]:
    """Read exactly one authorized fixed CAP source; fail closed on ambiguity."""
    if not user.permissions.check_entity(entity_id, POLICY_READ):
        return _unknown(entity_id)
    registry = er.async_get(hass)
    registered = registry.async_get(entity_id)
    if (
        registered is None
        or registered.platform != DOMAIN
        or registered.domain != "sensor"
        or registered.disabled_by is not None
        or not registered.config_entry_id
    ):
        return _unknown(entity_id)
    entry = hass.config_entries.async_get_entry(registered.config_entry_id)
    if (
        entry is None
        or not is_fixed_source(entry)
        or registered.unique_id != f"{entry.entry_id}_count"
    ):
        return _unknown(entity_id)
    if entry.state is not ConfigEntryState.LOADED:
        return _unknown(entity_id)
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None:
        return _unknown(entity_id)
    provider = entry.data[CONF_PROVIDER]
    # For a restricted reader, every incident contributing to the summary
    # must be readable. Dynamic entities may not exist yet; never guess ACLs.
    if not user.permissions.access_all_entities(POLICY_READ):
        for alert in (runtime.data or {}).values():
            if not _live(alert, now):
                continue
            incident_id = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_{provider}_{alert.id}"
            )
            if incident_id is None or not user.permissions.check_entity(
                incident_id, POLICY_READ
            ):
                return _unknown(entity_id)
    _, snapshot = location_snapshot(
        hass,
        {entry.entry_id: {"scope": source_fingerprint(entry), "provider": provider}},
        now,
    )
    health = snapshot["sources"][0]
    coverage = {
        "healthy": "complete",
        "degraded": "partial",
        "stale": "stale",
        "unavailable": "unavailable",
    }.get(health["status"], "unknown")
    if coverage == "complete" and snapshot["coverage"] != "complete":
        coverage = "partial"
    return {
        "entity_id": entity_id,
        "provider": provider,
        "coverage": coverage,
        "last_success": snapshot["last_successful_poll"],
        "valid_until": snapshot["fresh_until"],
        "next_transition_at": snapshot["next_transition_at"],
        "active": _group(snapshot, "active"),
        "upcoming": _group(snapshot, "upcoming"),
    }
