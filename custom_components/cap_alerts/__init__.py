"""CAP Alerts — one entity per active weather alert.

Home Assistant packs every alert of a single-entity integration into one
attribute blob and stops recording it at 16 KB. This integration gives each
active alert its own sensor instead. The state is a normalized severity and
the attributes are the alert's CAP 1.2 fields, whatever feed it came from.

One config entry watches one scope (a zone, province, country, district or
GPS point) on one provider. Each poll runs the same pipeline:

    provider.async_fetch()   feed-specific parsing → list[CAPAlert]  (providers/)
    normalize_alerts()       severity tiers, lifecycle phase        (normalize.py)
    store.process()          diff against the last poll, fire events (store.py)
    _sync_alert_entities()   create and remove the per-alert sensors (sensor.py)

``model.py`` holds the ``CAPAlert`` dataclass every provider produces, and
``conventions.py`` the per-source table (marine prefixes, terminal tokens,
severity derivations) that keeps the provider modules free of special cases.

This module does the per-instance and per-entry wiring: the shared geometry
store and CAP body cache, the geometry REST view and websocket command, the
coordinator that owns the poll and the optional NAAD stream, the per-entry
restore file that carries each live alert's lifecycle fields across a
restart, the repairs issues an entry's config owes, and the reload rules when
options change.
"""

from __future__ import annotations

import logging
from typing import cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, Event, HomeAssistant, callback

from .const import (
    CONF_COUNTRY_ENTITY,
    CONF_GPS_LOC,
    CONF_PROVIDER,
    CONF_TIMEOUT,
    CONF_TRACKER_ENTITY,
    CONF_USE_HOME,
    DEFAULT_TIMEOUT,
    DOMAIN,
    LOCATION_PROVIDER,
    PLATFORMS,
    USER_AGENT,
    WEATHER_PROVIDER,
)
from .coordinator import AlertsDataUpdateCoordinator
from .flows.common import _compute_device_title, compute_scope_key
from .geometry_store import GeometryStore
from .issues import async_delete_issues, async_sync_issues
from .providers import get_provider
from .providers.cap_content_cache import CAPContentCache
from .restore import AlertRestoreStore
from .views import CapAlertsGeometryView
from .websocket import async_register as async_register_ws

_LOGGER = logging.getLogger(__name__)

type CAPAlertsConfigEntry = ConfigEntry[AlertsDataUpdateCoordinator]


@callback
def _async_ensure_scope_key(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Backfill the scope key on an entry created before issue #130.

    The flow now sets it at creation, but every entry that already exists has
    ``unique_id is None`` and would go on colliding with nothing — the
    duplicate guard would protect new installs only. Setting it at setup is
    what makes the guard retroactive.

    A key already held by another entry is left unset rather than forced:
    Home Assistant logs an error and re-indexes on a duplicate, and these are
    exactly the pre-existing duplicates the feature is meant to prevent, which
    nothing here can safely merge. One warning names both so the user can
    delete the one they don't want.
    """
    key = compute_scope_key(entry.data)
    sensitive = [
        str(entry.data[k])
        for k in (CONF_GPS_LOC, CONF_TRACKER_ENTITY, CONF_COUNTRY_ENTITY)
        if entry.data.get(k)
    ]
    legacy = any(value in (entry.unique_id or "") for value in sensitive)
    title_leak = any(value in entry.title for value in sensitive)
    if entry.unique_id is not None and not legacy and not title_leak:
        return
    existing = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, key)
    if existing is not None and existing.entry_id != entry.entry_id:
        _LOGGER.warning(
            "CAP Alerts duplicates an existing scope; remove the redundant entry"
        )
        return
    if title_leak or (legacy and entry.title.startswith("CAP Alerts ")):
        hass.config_entries.async_update_entry(
            entry, unique_id=key, title=_compute_device_title(dict(entry.data))
        )
    else:
        hass.config_entries.async_update_entry(entry, unique_id=key)


async def async_setup_entry(hass: HomeAssistant, entry: CAPAlertsConfigEntry) -> bool:
    """Set up CAP Alerts from a config entry."""
    _async_ensure_scope_key(hass, entry)
    if entry.data.get(CONF_PROVIDER) == WEATHER_PROVIDER:
        from .weather_data.coordinator import WeatherCoordinator
        from .weather_data.model import Snapshot

        weather_entry = cast(ConfigEntry[WeatherCoordinator], entry)
        weather = WeatherCoordinator(hass, weather_entry)
        weather_entry.runtime_data = weather
        weather.async_set_updated_data(Snapshot())
        await hass.config_entries.async_forward_entry_setups(
            entry, ["weather", "sensor"]
        )
        weather.attach()
        entry.async_on_unload(entry.add_update_listener(_async_location_updated))
        entry.async_create_background_task(
            hass, weather.async_refresh(), "CAP weather first refresh"
        )
        return True
    if entry.data.get(CONF_PROVIDER) == LOCATION_PROVIDER:
        await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
        entry.async_on_unload(entry.add_update_listener(_async_location_updated))
        return True
    # Before the first refresh: once the legacy NAAD host retires, a feed
    # source pinned to it fails every first refresh, and the repair card is
    # the only thing that will say why, so it must not wait on a successful
    # setup (issue #163).
    async_sync_issues(hass, entry)
    user_agent = USER_AGENT

    domain_data = hass.data.setdefault(DOMAIN, {})
    if "geometry_store" not in domain_data:
        domain_data["geometry_store"] = GeometryStore()
    if "cap_content_cache" not in domain_data:
        domain_data["cap_content_cache"] = CAPContentCache()
    if not domain_data.get("registered"):
        hass.http.register_view(CapAlertsGeometryView(domain_data["geometry_store"]))
        async_register_ws(hass)
        domain_data["registered"] = True

    provider = get_provider(entry.data[CONF_PROVIDER])
    coordinator = AlertsDataUpdateCoordinator(
        hass,
        entry,
        provider,
        user_agent,
        domain_data["geometry_store"],
        domain_data["cap_content_cache"],
        restore_store=AlertRestoreStore(hass, entry.entry_id),
    )
    # Restore first, so the first refresh reconciles against the saved set
    # (issue #350).
    await coordinator.async_restore()
    # Core leaves "starting" only once every entry's setup returns, so at boot
    # the first fetch runs in the background rather than holding the banner
    # for the slowest source (issue #404). Added or reloaded on a running
    # instance, it still blocks: a bad scope then fails as ConfigEntryNotReady
    # where the user can see it, and the retry restores again.
    booting = hass.state is not CoreState.running
    if not booting:
        await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The push ingest (a no-op for a polling entry) starts once a first
    # refresh has seeded the active set from the backfill, so the stream only
    # carries live updates and reconnect gaps.
    if booting:
        _async_first_refresh_in_background(hass, entry, coordinator)
    else:
        await coordinator.async_start_stream()
    entry.async_on_unload(coordinator.async_stop_stream)
    # One immediate write at unload and at shutdown, so the restored
    # ``confirmed_at`` is the last reconciliation rather than the last change.
    entry.async_on_unload(coordinator.async_save_restore_state)

    # ``async_listen``, not ``async_listen_once``: the stop event fires once
    # anyway, and unsubscribing a once-listener after it fired logs an error.
    async def _async_save_on_stop(_event: Event) -> None:
        """Persist the reconciled lifecycle records before Home Assistant stops."""
        await coordinator.async_save_restore_state()

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _async_save_on_stop)
    )
    if entry.data.get(CONF_USE_HOME):
        entry.async_on_unload(
            hass.bus.async_listen(
                EVENT_CORE_CONFIG_UPDATE, coordinator.async_home_config_changed
            )
        )
        # Cover a move during initial setup before the listener was attached.
        coordinator.async_home_config_changed(None)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


@callback
def _async_first_refresh_in_background(
    hass: HomeAssistant,
    entry: CAPAlertsConfigEntry,
    coordinator: AlertsDataUpdateCoordinator,
) -> None:
    """Run the boot-time first fetch as an entry task, and start the stream after it.

    A failed fetch leaves the entities unavailable and retries on the short
    backoff the coordinator applies until it has data. The stream waits for
    whichever fetch lands first, not just this one. A tracker or
    country-entity entry fetches once those resolve, so normal boot ordering is
    not a failure.
    """
    if coordinator.streaming:
        started = False

        @callback
        def _start_stream_once_seeded() -> None:
            """Start streaming once, after the first successful backfill has seeded the store."""
            nonlocal started
            if started or coordinator.data is None:
                return
            started = True
            entry.async_create_background_task(
                hass,
                coordinator.async_start_stream(),
                f"{DOMAIN} stream start {entry.entry_id}",
            )

        entry.async_on_unload(coordinator.async_add_listener(_start_stream_once_seeded))

    async def _first_refresh() -> None:
        """Wait for configured scope entities before attempting the startup refresh."""
        await coordinator.async_wait_for_scope_entities()
        await coordinator.async_refresh()

    entry.async_create_background_task(
        hass, _first_refresh(), f"{DOMAIN} first refresh {entry.entry_id}"
    )


async def async_unload_entry(hass: HomeAssistant, entry: CAPAlertsConfigEntry) -> bool:
    """Unload a config entry."""
    if entry.data.get(CONF_PROVIDER) == WEATHER_PROVIDER:
        return await hass.config_entries.async_unload_platforms(
            entry, ["weather", "sensor"]
        )
    platforms = (
        ["sensor"] if entry.data.get(CONF_PROVIDER) == LOCATION_PROVIDER else PLATFORMS
    )
    return await hass.config_entries.async_unload_platforms(entry, platforms)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clear the repairs and the restore file of an entry that is being deleted."""
    if entry.data.get(CONF_PROVIDER) == WEATHER_PROVIDER:
        return
    async_delete_issues(hass, entry)
    await AlertRestoreStore(hass, entry.entry_id).async_remove()


async def _async_entry_updated(
    hass: HomeAssistant, entry: CAPAlertsConfigEntry
) -> None:
    """Apply an entry update, reloading only when the change requires it.

    This listener is the **sole** owner of reload decisions. The reconfigure
    flow deliberately calls ``async_update_and_abort`` rather than
    ``async_update_reload_and_abort``: pairing a reloading flow method with an
    update listener reloads the entry twice and can race, which Home Assistant
    deprecated in 2026.6 and makes an error in 2026.12. So anything the flow
    used to reload for has to be recognised here instead.

    Cheap options — poll interval, timeout — are applied in place. That is the
    reason the listener exists at all rather than reloading unconditionally:
    a reload tears down and re-establishes the ECCC NAAD stream socket, which
    is far too heavy a price for nudging a scan interval.
    """
    # First, so a feed-source change — which reloads nothing — still
    # re-evaluates the sunset repairs (issue #163).
    async_sync_issues(hass, entry)
    coordinator: AlertsDataUpdateCoordinator = entry.runtime_data
    # A reconfigure rewrites entry data — provider, location, source, filter
    # mode — all of which are read once when the coordinator is constructed.
    # Nothing short of a rebuild picks them up.
    if coordinator.entry_data_changed(entry):
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    # Toggling real-time ingestion changes wiring captured when the coordinator
    # was built (the ingest, the poll-vs-resync interval), so a clean reload is
    # simpler and safer than in-place re-wiring.
    if coordinator.streaming_enabled(entry) != coordinator.streaming:
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    coordinator.update_interval = coordinator.resolve_update_interval(entry)
    coordinator.update_timeout(entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))
    await coordinator.async_request_refresh()


async def _async_location_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the location sensor after its required source membership changes."""
    hass.config_entries.async_schedule_reload(entry.entry_id)
