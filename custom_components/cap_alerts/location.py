"""Location-specific, conservative source health and overlay contract.

The location entry explicitly lists required fixed-source config entries. It
does not discover sources from currently available entities: a removed or
disabled source must never make the location appear clear.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo

from .const import (
    CONF_BBK_INCLUDE_DWD,
    CONF_COUNTRY,
    CONF_COUNTRY_ENTITY,
    CONF_GPS_LOC,
    CONF_LOCATION_NAME,
    CONF_LOCATION_SOURCES,
    CONF_PROVIDER,
    CONF_PROVINCE,
    CONF_REGIONS,
    CONF_TIMEOUT,
    CONF_TRACKER_ENTITY,
    CONF_ZONE_ID,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DOMAIN,
    LOCATION_PROVIDER,
)
from .model import CAPAlert
from .normalize import SEVERITY_RANK

SCHEMA_VERSION = 1
MAX_SOURCES = 12


def is_fixed_source(entry: ConfigEntry) -> bool:
    data = entry.data
    return (
        entry.domain == DOMAIN
        and data.get(CONF_PROVIDER) not in (None, LOCATION_PROVIDER)
        and not data.get(CONF_TRACKER_ENTITY)
        and not data.get(CONF_COUNTRY_ENTITY)
        and any(
            data.get(k)
            for k in (
                CONF_GPS_LOC,
                CONF_ZONE_ID,
                CONF_PROVINCE,
                CONF_REGIONS,
                CONF_COUNTRY,
            )
        )
    )


def source_fingerprint(entry: ConfigEntry) -> str:
    """Bind the selected source to its current scope, not its mutable name."""
    raw = json.dumps(
        dict(entry.data), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def configured_sources(hass: HomeAssistant) -> list[ConfigEntry]:
    return [e for e in hass.config_entries.async_entries(DOMAIN) if is_fixed_source(e)]


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse(value: str | None) -> datetime | None:
    try:
        if value:
            result = datetime.fromisoformat(value)
            if result.tzinfo is not None:
                return result
    except (ValueError, TypeError):
        pass
    return None


def source_health(coordinator: Any, now: datetime) -> dict[str, Any]:
    """A poll is fresh only until a finite deadline, even when HA stops polling."""
    success = coordinator.last_update_success_time
    attempt = getattr(coordinator, "last_poll_attempt", None)
    partial = getattr(coordinator, "last_partial_poll", None)
    failure = coordinator.last_update_failure_time
    interval = coordinator.update_interval
    seconds = interval.total_seconds() if interval else DEFAULT_SCAN_INTERVAL
    timeout = coordinator.config_entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
    # No stale green during a stuck event source; max two polling cycles.
    fresh_until = (
        success + timedelta(seconds=2 * seconds + timeout) if success else None
    )
    upstream_deadline = getattr(
        getattr(coordinator, "provider", None), "snapshot_valid_until", None
    )
    if fresh_until is not None and isinstance(upstream_deadline, datetime):
        fresh_until = min(fresh_until, upstream_deadline)
    issues = list(getattr(coordinator, "poll_issues", ()))
    if not coordinator.last_update_success:
        status = "unavailable"
    elif issues:
        status = "degraded"
    elif success is None:
        status = "unknown"
    elif fresh_until is not None and now >= fresh_until:
        status = "stale"
    elif any(a.stale for a in (coordinator.data or {}).values()):
        status = "degraded"
        issues.append("unconfirmed_alert")
    else:
        status = "healthy"
    return {
        "status": status,
        "complete": status == "healthy",
        "last_attempt": _time(attempt),
        "last_successful_poll": _time(success),
        "last_partial_poll": _time(partial),
        "last_failure": _time(failure),
        "fresh_until": _time(fresh_until),
        "poll_interval_seconds": seconds,
        "issues": sorted(set(issues)),
    }


def _live(alert: CAPAlert, now: datetime) -> bool:
    if alert.status not in ("Actual", "") or alert.phase in ("cancel", "expired"):
        return False
    expires = _parse(alert.expires)
    return expires is None or expires > now


def _summary(alert: CAPAlert, now: datetime, confirmed: bool) -> dict[str, Any]:
    start = _parse(alert.onset)
    return {
        "id": alert.id,
        "provider": alert.provider,
        "severity": alert.severity_normalized or "unknown",
        "event": alert.event[:120],
        "headline": alert.headline[:240],
        "onset": alert.onset or None,
        "expires": alert.expires or None,
        "upcoming": start is not None and start > now,
        "confirmed": confirmed and not alert.stale,
    }


def _is_relay(alert: CAPAlert) -> bool:
    return (
        alert.provider == "bbk" and (alert.parameters or {}).get("bbk_channel") == "dwd"
    )


def _relay_key(alert: CAPAlert) -> str:
    # BBK may add an envelope prefix or change the language suffix. Only
    # deduplicate a positively identified DWD revision, not fuzzy headlines.
    value = alert.identifier
    for prefix in ("dwdmap.", "dwd."):
        value = value.removeprefix(prefix)
    for suffix in (".DEU", ".ENG", ".MUL", ".FRA", ".SPA"):
        value = value.removesuffix(suffix)
    return value


def location_snapshot(
    hass: HomeAssistant, expected: Mapping[str, Any], now: datetime
) -> tuple[str, dict[str, Any]]:
    """One stable, compact, versioned contract for a frontend or automation."""
    sources: list[dict[str, Any]] = []
    observed: list[tuple[CAPAlert, bool]] = []
    for entry_id, member in expected.items():
        fingerprint = member.get("scope") if isinstance(member, dict) else member
        provider_hint = member.get("provider") if isinstance(member, dict) else None
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            sources.append(
                {
                    "id": entry_id,
                    "provider": entry.data.get(CONF_PROVIDER)
                    if entry
                    else provider_hint,
                    "status": "missing" if entry is None else "unavailable",
                    "complete": False,
                    "issues": ["required_source_unavailable"],
                }
            )
            continue
        if not is_fixed_source(entry) or source_fingerprint(entry) != fingerprint:
            sources.append(
                {
                    "id": entry_id,
                    "provider": entry.data.get(CONF_PROVIDER),
                    "status": "scope_changed",
                    "complete": False,
                    "issues": ["required_scope_changed"],
                }
            )
            continue
        runtime = getattr(entry, "runtime_data", None)
        if runtime is None:
            sources.append(
                {
                    "id": entry_id,
                    "provider": entry.data.get(CONF_PROVIDER),
                    "status": "unknown",
                    "complete": False,
                    "issues": ["not_initialized"],
                }
            )
            continue
        health = source_health(runtime, now)
        sources.append(
            {"id": entry_id, "provider": entry.data.get(CONF_PROVIDER), **health}
        )
        observed.extend(
            (alert, health["complete"])
            for alert in (runtime.data or {}).values()
            if _live(alert, now)
        )

    # Direct DWD and its BBK relay can overlap. Match only a shared
    # identifier; prefer the direct record when confirmed, otherwise retain
    # the confirmed relay. Unmatched records are never discarded.
    dedup: dict[tuple[str, str], tuple[CAPAlert, bool]] = {}
    for alert, confirmed in observed:
        key = (
            ("dwd", _relay_key(alert))
            if alert.provider == "dwd" or _is_relay(alert)
            else (alert.provider, alert.id)
        )
        old = dedup.get(key)
        if old is None or (confirmed, alert.provider == "dwd") > (
            old[1],
            old[0].provider == "dwd",
        ):
            dedup[key] = (alert, confirmed)
    alerts = sorted(
        (_summary(alert, now, confirmed) for alert, confirmed in dedup.values()),
        key=lambda a: (SEVERITY_RANK.get(a["severity"], 0), not a["upcoming"]),
        reverse=True,
    )
    complete = bool(sources) and all(s["complete"] for s in sources)
    any_observed = any(
        s.get("last_successful_poll") or s.get("last_partial_poll") for s in sources
    )
    coverage = "complete" if complete else ("degraded" if any_observed else "unknown")
    active = [a for a in alerts if not a["upcoming"]]
    upcoming = [a for a in alerts if a["upcoming"]]
    worst = max(
        (a["severity"] for a in alerts),
        key=lambda s: SEVERITY_RANK.get(s, 0),
        default="none",
    )
    # Keep warning severity and data quality orthogonal. Even stale but
    # unexpired warnings must not be hidden behind a quiet status.
    state = "warning" if alerts else ("clear" if complete else coverage)
    complete_times = [s.get("last_successful_poll") for s in sources]
    deadlines = [s.get("fresh_until") for s in sources]
    # Compact attributes fit the Recorder budget; individual alert entities
    # remain the canonical full texts and geometry.
    attrs = {
        "schema_version": SCHEMA_VERSION,
        "coverage": coverage,
        "all_clear": state == "clear",
        "severity": worst,
        "active_severity": max(
            (a["severity"] for a in active),
            key=lambda s: SEVERITY_RANK.get(s, 0),
            default="none",
        ),
        "upcoming_severity": max(
            (a["severity"] for a in upcoming),
            key=lambda s: SEVERITY_RANK.get(s, 0),
            default="none",
        ),
        "active_count": len(active),
        "upcoming_count": len(upcoming),
        "unconfirmed_count": sum(not a["confirmed"] for a in alerts),
        "required_sources": len(sources),
        "healthy_sources": sum(s["complete"] for s in sources),
        "last_successful_poll": min(str(t) for t in complete_times)
        if complete_times and all(complete_times)
        else None,
        "fresh_until": min(str(t) for t in deadlines)
        if deadlines and all(deadlines)
        else None,
        "sources": sources,
        "alerts": alerts[:12],
        "alerts_truncated": len(alerts) > 12,
    }
    return state, attrs


def location_device(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=f"CAP Alerts {entry.data[CONF_LOCATION_NAME]}",
        manufacturer="CAP Alerts",
        model="Location status",
    )


def effective_options(
    hass: HomeAssistant, entry: ConfigEntry, options: dict[str, Any]
) -> dict[str, Any]:
    """Restore BBK's severe-weather relay when a required direct source is down.

    Only explicitly grouped fixed locations can opt into this fallback. The
    original user option stays unchanged; it is resumed when DWD recovers.
    """
    if entry.data.get(CONF_PROVIDER) != "bbk" or options.get(
        CONF_BBK_INCLUDE_DWD, True
    ):
        return options
    now = datetime.now(timezone.utc)
    for group in hass.config_entries.async_entries(DOMAIN):
        if (
            group.data.get(CONF_PROVIDER) != LOCATION_PROVIDER
            or group.disabled_by is not None
        ):
            continue
        expected = group.data.get(CONF_LOCATION_SOURCES, {})
        membership = expected.get(entry.entry_id)
        if not membership or membership.get("scope") != source_fingerprint(entry):
            continue
        for other_id, membership in expected.items():
            if membership.get("provider") != "dwd":
                continue
            other = hass.config_entries.async_get_entry(other_id)
            if other is None or source_fingerprint(other) != membership.get("scope"):
                return {**options, CONF_BBK_INCLUDE_DWD: True}
            runtime = getattr(other, "runtime_data", None)
            if (
                other.state is not ConfigEntryState.LOADED
                or runtime is None
                or not source_health(runtime, now)["complete"]
            ):
                return {**options, CONF_BBK_INCLUDE_DWD: True}
    return options
