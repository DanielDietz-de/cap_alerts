"""Sensor entities for CAP Alerts: count, last updated, and per-alert entities."""

from __future__ import annotations

import hashlib
from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import (
    CONF_LOCATION_SOURCES,
    CONF_PROVIDER,
    INCIDENT_DEVICE_CLASS,
    LOCATION_PROVIDER,
    PLATFORM_VERSION,
    WEATHER_PROVIDER,
)
from .coordinator import AlertsDataUpdateCoordinator
from .location import location_device, location_snapshot, source_health
from .model import CAPAlert
from .normalize import count_by_onset
from .payload import UNRECORDED_ATTRIBUTES, fit_to_budget

# Every entity on this platform reads from the coordinator's cached data and
# never polls upstream itself, so there is no request concurrency to cap.
PARALLEL_UPDATES = 0


def _short_hash(unique_id: str) -> str:
    """Return the 8-char SHA-256 prefix used to disambiguate entity IDs (RFC §2.2)."""
    return hashlib.sha256(unique_id.encode()).hexdigest()[:8]


def _alert_object_id(unique_id: str, event: str) -> str:
    """Build the collision-proof object_id for an alert entity."""
    return f"cap_alert_{slugify(event)}_{_short_hash(unique_id)}"


def _classify_sync(
    current_ids: set[str],
    tracked_ids: set[str],
    grace_ids: AbstractSet[str],
) -> tuple[set[str], set[str]]:
    """Compute (to_add, to_remove) sets for one coordinator cycle.

    `grace_ids` are tracked IDs hydrated from the registry that no fetch has
    settled yet; they are exempted from removal on this cycle.
    """
    to_add = current_ids - tracked_ids
    to_remove = (tracked_ids - current_ids) - grace_ids
    return to_add, to_remove


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up CAP Alerts sensor entities."""
    if entry.data.get(CONF_PROVIDER) == WEATHER_PROVIDER:
        from .weather_data.sensors import weather_sensors

        async_add_entities(weather_sensors(entry))
        return
    if entry.data.get(CONF_PROVIDER) == LOCATION_PROVIDER:
        async_add_entities([LocationStatusSensor(entry)])
        return
    coordinator: AlertsDataUpdateCoordinator = entry.runtime_data

    # Static diagnostic sensors
    async_add_entities(
        [
            CountSensor(coordinator, entry),
            LastUpdatedSensor(coordinator, entry),
            SourceHealthSensor(coordinator, entry),
            LastSuccessfulPollSensor(coordinator, entry),
        ]
    )

    # Dynamic alert entities
    tracked: dict[str, AlertEntity] = {}
    ent_reg = er.async_get(hass)

    # Hydrate tracked set from entity registry on startup and re-add them
    # to the platform so they can write state. Without this, hydrated
    # entities block creation of new entities for the same alert ID but
    # never become platform-registered, leaving them unavailable.
    provider = entry.data[CONF_PROVIDER]
    alert_prefix = f"{entry.entry_id}_{provider}_"
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if not ent.unique_id.startswith(alert_prefix):
            continue
        alert_id = ent.unique_id.removeprefix(alert_prefix)
        tracked[alert_id] = AlertEntity(coordinator, entry, alert_id)
    if tracked:
        async_add_entities(list(tracked.values()))

    @callback
    def _sync_alert_entities() -> None:
        # No fetch has landed yet: at boot the platform loads before the first
        # one (#404), and "no data" says nothing about which alerts are gone.
        """Synchronize dynamic entities with the reconciled incident set."""
        alerts_by_id = coordinator.data
        if alerts_by_id is None:
            return
        current_ids = set(alerts_by_id)
        tracked_ids = set(tracked)

        # Hydrated entities stay until the store settles them, which takes a
        # second fetch rather than a second update: a stream rebuild a minute
        # after boot can't recover what the seed backfill missed (#252).
        to_add, to_remove = _classify_sync(
            current_ids, tracked_ids, coordinator.boot_pending_ids
        )

        # Additions: batched single call
        if to_add:
            new_entities: list[AlertEntity] = []
            for alert_id in to_add:
                entity = AlertEntity(coordinator, entry, alert_id)
                tracked[alert_id] = entity
                new_entities.append(entity)
            async_add_entities(new_entities)

        # Removals wait while the coordinator holds events through startup:
        # a held ``incident_removed`` names this entity, and a device, area or
        # label trigger only matches it while it is still registered (#361).
        # The re-sync after the drain removes whatever is still gone by then.
        if to_remove and coordinator.holding_events:
            coordinator.async_after_held_events(_sync_alert_entities)
            return

        # Removals: idempotent — check the registry before calling async_remove
        for alert_id in to_remove:
            removed: AlertEntity | None = tracked.pop(alert_id, None)
            if removed is None:
                continue
            if ent_reg.async_get(removed.entity_id):
                ent_reg.async_remove(removed.entity_id)

    unsub = coordinator.async_add_listener(_sync_alert_entities)
    entry.async_on_unload(unsub)
    _sync_alert_entities()


class _CAPAlertsEntity(CoordinatorEntity[AlertsDataUpdateCoordinator], SensorEntity):
    """Base class for CAP Alerts entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AlertsDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Bind a provider entity to its coordinator and config entry."""
        super().__init__(coordinator)
        self._entry = entry

    @property
    def device_info(self) -> DeviceInfo:
        """Return the provider device shared by all entry entities."""
        return self.coordinator.device_info

    @property
    def available(self) -> bool:
        """Unavailable until the entry's first fetch lands (issue #404).

        At boot the platforms load before that fetch, and an entity reading no
        data would otherwise pass through ``unknown`` (or a count of 0) on the
        way to its real state, a change a state automation could act on.
        """
        return (
            super().available
            and self.coordinator.data is not None
            and self.coordinator.home_scope_current
        )


class CountSensor(_CAPAlertsEntity):
    """Sensor showing the number of active alerts."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "alert_count"

    def __init__(
        self,
        coordinator: AlertsDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the diagnostic count sensor with a stable unique ID."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_count"

    @property
    def available(self) -> bool:
        """Reject an unverified count when a provider poll is incomplete."""
        return super().available and not getattr(self.coordinator, "poll_issues", ())

    @property
    def native_value(self) -> int:
        """Return the number of current coordinator incident records."""
        return len(self.coordinator.data or {})

    @property
    def extra_state_attributes(self) -> dict[str, int]:
        """Break the total down into alerts in force now vs. still to start.

        The state stays the total (issue #99): templates already key off it,
        so the breakdown rides along as attributes rather than changing what
        the number means. Recomputed on read against the wall clock, so an
        upcoming alert crosses over at the next poll rather than waiting for
        the feed to restate it.
        """
        alerts = list((self.coordinator.data or {}).values())
        active, upcoming = count_by_onset(alerts, datetime.now(timezone.utc))
        return {"active": active, "upcoming": upcoming}


class LastUpdatedSensor(_CAPAlertsEntity, RestoreSensor):
    """When the alert set last changed: an alert issued, updated or ended.

    Not the last poll (issue #323). A poll that changes nothing is the absence
    of a cause to Home Assistant, and a timestamp that moved on every one
    wrote a recorder row and an Activity row per poll per entry, all saying
    so. The poll time is on the count sensor's ``last_reported``, which
    advances on an unchanged write (in templates and the recorder; the REST
    and websocket state keep the last real change's value, since core's
    cached state JSON is not refreshed by an unchanged write), and in
    diagnostics as ``last_success``; a failed poll makes the entry
    unavailable. Restored across a restart, or a quiet entry would
    read unknown until something happened.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_updated"

    def __init__(
        self,
        coordinator: AlertsDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the stable last-alert-change diagnostic sensor."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_last_updated"

    async def async_added_to_hass(self) -> None:
        """Seed the coordinator from the saved state when it has none yet.

        The store starts empty at boot, so a change before the restart is only
        known here. A change the coordinator saw since boot is newer than
        anything saved, and keeps.
        """
        await super().async_added_to_hass()
        if self.coordinator.last_change_time is not None:
            return
        saved = await self.async_get_last_sensor_data()
        if saved is not None and isinstance(saved.native_value, datetime):
            self.coordinator.last_change_time = saved.native_value

    @property
    def native_value(self) -> datetime | None:
        """Return the last change of the alert set, not the last successful poll."""
        return self.coordinator.last_change_time

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write under the cycle's context, so Activity can name the cause (#310).

        This is the one entity whose changes Activity lists: the count sensor
        has a state class and an alert entity a device class logbook takes as
        numeric, so both are continuous to it and get no rows. Logbook names
        the first row it saw with a context as the cause of the rest, hidden
        rows included, and listeners run in no order Home Assistant promises
        (core 2026.4 wrote the count before this sensor), so a hidden write
        must not take the context either: it could be the origin this row is
        traced to. Set right before the write rather than when the cycle
        began, since Home Assistant honours a context set on an entity within
        the last 5 s and a slow fetch takes longer. The first write on being
        added takes none; logbook never shows it.
        """
        self.async_set_context(self.coordinator.cycle_context)
        super()._handle_coordinator_update()


class AlertEntity(_CAPAlertsEntity):
    """Sensor representing a single active weather alert."""

    # Not a ``SensorDeviceClass`` member: core sets custom classes aside before
    # it validates, which ``tests/test_device_class_binding.py`` pins (#277).
    _attr_device_class = INCIDENT_DEVICE_CLASS  # type: ignore[assignment]
    # Keeps the providers' verbatim ``<parameter>`` catch-all (#150) and the
    # per-area geocode container (#245) out of history — and, because the
    # recorder measures its ceiling against the recorded set, out of the
    # attribute budget as well. Both stay on the live state.
    _unrecorded_attributes = UNRECORDED_ATTRIBUTES

    def __init__(
        self,
        coordinator: AlertsDataUpdateCoordinator,
        entry: ConfigEntry,
        alert_id: str,
    ) -> None:
        """Namespace a dynamic incident entity by entry, provider and stable alert ID."""
        super().__init__(coordinator, entry)
        self._alert_id = alert_id
        provider = entry.data[CONF_PROVIDER]
        self._attr_unique_id = f"{entry.entry_id}_{provider}_{alert_id}"

    async def async_added_to_hass(self) -> None:
        """Release the store's parked events once this entity is in place.

        ``incident_created`` for a first sighting waits in the store until the
        entity it names exists (issue #249). Home Assistant writes the first
        state synchronously right after this method returns, so the release is
        scheduled one loop turn out rather than called here: a ``@callback``
        bus listener that reads ``states.get(entity_id)`` on the event then
        finds the alert's attributes, which is what a kiosk pop-up wants. An
        entity restored from the registry at boot has nothing parked, so for
        it the call is a no-op.
        """
        await super().async_added_to_hass()
        self.hass.loop.call_soon(
            self.coordinator.async_release_events, self._alert_id, self.entity_id
        )

    @property
    def _alert(self) -> CAPAlert | None:
        """Read the latest incident record from the coordinator snapshot."""
        alerts = self.coordinator.data or {}
        return alerts.get(self._alert_id)

    @property
    def name(self) -> str | None:
        """Expose the original event name while the incident remains present."""
        a = self._alert
        return a.event if a else None

    @property
    def suggested_object_id(self) -> str | None:
        """Derive the stable collision-resistant initial entity object ID."""
        a = self._alert
        uid = self.unique_id
        if not a or not a.event or not uid:
            return None
        return _alert_object_id(uid, a.event)

    @property
    def native_value(self) -> str | None:
        """Expose the normalized CAP severity as the incident state."""
        a = self._alert
        return a.severity_normalized if a else None

    @property
    def icon(self) -> str | None:
        """Return the normalized hazard icon if an incident is present."""
        a = self._alert
        return a.icon or None if a else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Sparse CAP attributes, trimmed to what the recorder will store.

        The trim runs here rather than in ``normalize`` so the ``CAPAlert``
        keeps the full text the source sent: ``store.process()`` diffs against
        that, and a platform-induced truncation would otherwise show up in
        ``changed_fields`` as if the feed had reworded the alert.
        """
        a = self._alert
        if not a:
            return {}
        attrs = a.to_attributes()
        attrs["incident_platform_version"] = PLATFORM_VERSION
        return fit_to_budget(attrs)


class SourceHealthSensor(_CAPAlertsEntity):
    """Health stays readable even when the provider itself is unavailable."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "source_health"
    _attr_available = True

    def __init__(
        self, coordinator: AlertsDataUpdateCoordinator, entry: ConfigEntry
    ) -> None:
        """Initialize the independent provider health diagnostic."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_source_health"

    @property
    def available(self) -> bool:
        """Keep health readable even when its provider is unavailable."""
        return True

    @property
    def native_value(self) -> str:
        """Return the current source health classification."""
        return str(self.extra_state_attributes["status"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose completeness, poll timestamps and bounded failure reasons."""
        return source_health(self.coordinator, datetime.now(timezone.utc))

    async def async_added_to_hass(self) -> None:
        """Subscribe to coordinator changes and check freshness deadlines periodically."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._check_expiry, timedelta(seconds=15)
            )
        )

    @callback
    def _check_expiry(self, _now: datetime) -> None:
        """Re-evaluate source freshness even when no provider event arrives."""
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Publish provider health after the coordinator finishes reconciling its data."""
        super()._handle_coordinator_update()
        async_dispatcher_send(self.hass, "cap_alerts_source_updated")


class LastSuccessfulPollSensor(_CAPAlertsEntity):
    """Only complete polls advance this timestamp."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "last_successful_poll"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self, coordinator: AlertsDataUpdateCoordinator, entry: ConfigEntry
    ) -> None:
        """Initialize the independent complete-poll timestamp entity."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_last_successful_poll"

    @property
    def available(self) -> bool:
        """Keep the last known successful poll timestamp readable during an outage."""
        return True

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the last complete successful refresh."""
        return self.coordinator.last_update_success_time


class LocationStatusSensor(SensorEntity):
    """Local, explicitly configured aggregation for dashboards and overlays."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "location_status"
    _unrecorded_attributes = frozenset(
        {"alerts", "sources", "top_active", "top_upcoming"}
    )

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the local aggregate with an unknown state and stable identity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_location_status"
        self._attr_device_info = location_device(entry)
        self._attr_native_value = "unknown"
        self._attr_extra_state_attributes = {"schema_version": 1, "all_clear": False}

    async def async_added_to_hass(self) -> None:
        """Start the location aggregation and register its cleanup-bound refresh listeners."""
        await super().async_added_to_hass()
        self._refresh(datetime.now(timezone.utc))
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, "cap_alerts_source_updated", self._source_updated
            )
        )
        self.async_on_remove(
            async_track_time_interval(self.hass, self._refresh, timedelta(seconds=15))
        )

    @callback
    def _source_updated(self) -> None:
        """Refresh the aggregate when a configured provider publishes updated health."""
        self._refresh(datetime.now(timezone.utc))

    @callback
    def _refresh(self, now: datetime) -> None:
        """Publish changed location status from the required source snapshots."""
        state, attrs = location_snapshot(
            self.hass, self._entry.data[CONF_LOCATION_SOURCES], now
        )
        if (
            state != self._attr_native_value
            or attrs != self._attr_extra_state_attributes
        ):
            self._attr_native_value = state
            self._attr_extra_state_attributes = attrs
            self.async_write_ha_state()
