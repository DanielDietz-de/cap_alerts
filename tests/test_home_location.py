"""Home-reference setup, reconfiguration, scope lifetime and overlay safety."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cap_alerts.const import (
    CONF_COUNTRY,
    CONF_GPS_LOC,
    CONF_HOME_COUNTRY,
    CONF_PROVIDER,
    CONF_SOURCE_ID,
    CONF_USE_HOME,
    DOMAIN,
    USER_AGENT,
)
from custom_components.cap_alerts.coordinator import (
    AlertsDataUpdateCoordinator,
    _scope_key,
)
from custom_components.cap_alerts.flows.common import (
    ScopedEntryFlowMixin,
    compute_scope_key,
)
from custom_components.cap_alerts.geometry_store import GeometryStore
from custom_components.cap_alerts.home_location import (
    home_country,
    home_gps,
    home_reference,
    home_scope_error,
)
from custom_components.cap_alerts.location import (
    is_fixed_source,
    location_snapshot,
    source_fingerprint,
    source_health,
)
from custom_components.cap_alerts.providers import ProviderError, get_provider
from custom_components.cap_alerts.providers.quality import (
    mark_incomplete,
)
from custom_components.cap_alerts.summary import read_source_summary
from tests.conftest import make_alert
from tests.test_location_status import group, source
from tests.test_summary_contract import register_source

PROVIDERS = ("bbk", "dwd", "nws", "eccc", "geosphere", "gdacs", "meteoalarm", "wmo")


async def home_form(hass, provider, entry=None):
    """Navigate the real HA flow, retaining any selected country/authority."""
    prefix = "reconfigure_" if entry else ""
    result = (
        await entry.start_reconfigure_flow(hass)
        if entry
        else await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
    )

    if not entry:
        category = (
            "civil_warnings" if provider in ("bbk", "gdacs") else "weather_warnings"
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": category}
        )

    async def choose(step):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": prefix + step}
        )

    with patch(
        "custom_components.cap_alerts.flows.wmo.fetch_wmo_sources",
        return_value=[("mx-smn-es", "Mexico — SMN")],
    ):
        result = await choose(provider)
        if provider == "meteoalarm":
            result = await choose("meteoalarm_country")
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_COUNTRY: "DE"}
            )
        elif provider == "wmo":
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_SOURCE_ID: "mx-smn-es"}
            )
    assert result["menu_options"][0] == prefix + provider + "_home"
    result = await choose(provider + "_home")
    assert result["type"] == "form"
    assert result["step_id"] == prefix + provider + "_home"
    assert not result["data_schema"].schema
    return result


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("reconfigure", [False, True])
async def test_all_gps_providers_offer_home(
    hass, enable_custom_integrations, monkeypatch, provider, reconfigure
):
    """Persist only the explicit reference, preserve source choice and entry ID."""
    entry = None
    if reconfigure:
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_PROVIDER: provider, CONF_GPS_LOC: "50.0,7.0"},
            options={"scan_interval": 600},
            title="old",
        )
        entry.add_to_hass(hass)
    form = await home_form(hass, provider, entry)
    validate = AsyncMock(return_value=None)
    monkeypatch.setattr(ScopedEntryFlowMixin, "_async_validate_scope", validate)
    with patch(
        "custom_components.cap_alerts.async_setup_entry",
        new_callable=AsyncMock,
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
        await hass.async_block_till_done()
    expected = {CONF_PROVIDER: provider, CONF_USE_HOME: True}
    if provider == "meteoalarm":
        expected[CONF_COUNTRY] = "DE"
    if provider == "wmo":
        expected[CONF_SOURCE_ID] = "mx-smn-es"
    validated = {k: v for k, v in expected.items() if k != CONF_USE_HOME}
    validated[CONF_GPS_LOC] = home_gps(hass)
    if provider != "gdacs" and home_country(hass):
        expected[CONF_HOME_COUNTRY] = home_country(hass)
    validate.assert_awaited_once_with(validated)
    if entry:
        assert (
            result["type"] == "abort" and result["reason"] == "reconfigure_successful"
        )
        assert entry.data == expected and entry.options["scan_interval"] == 600
        assert entry.unique_id == compute_scope_key(expected)
    else:
        assert result["type"] == "create_entry" and result["data"] == expected
        entry = result["result"]
    assert "Home Assistant home" in entry.title
    assert is_fixed_source(entry)
    assert CONF_GPS_LOC not in entry.data
    assert home_gps(hass) not in entry.title


@pytest.mark.parametrize(
    "lat,lon",
    [
        (None, 5),
        (False, 5),
        (5, True),
        (float("nan"), 4),
        (5, float("inf")),
        (91, 4),
        (5, 181),
        (0, 0),
        (52.3731339, 4.8903147),
    ],
)
async def test_invalid_home_rejected_without_fetch(
    hass, enable_custom_integrations, monkeypatch, lat, lon
):
    """Missing and impossible coordinates do not become worldwide coverage."""
    hass.config.latitude, hass.config.longitude = lat, lon
    assert home_gps(hass) is None
    form = await home_form(hass, "bbk")
    assert form["errors"] == {"base": "home_location_unavailable"}
    validate = AsyncMock(return_value=None)
    monkeypatch.setattr(ScopedEntryFlowMixin, "_async_validate_scope", validate)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert result["errors"] == form["errors"]
    validate.assert_not_awaited()


async def test_validation_error_and_concurrent_home_change(
    hass, enable_custom_integrations, monkeypatch
):
    """Never save a home choice whose validation failed or whose point moved."""
    form = await home_form(hass, "dwd")
    monkeypatch.setattr(
        ScopedEntryFlowMixin,
        "_async_validate_scope",
        AsyncMock(return_value="dwd_unknown_location"),
    )
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert result["errors"] == {"base": "dwd_unknown_location"}

    async def moved(_self, _data):
        hass.config.latitude += 0.1

    monkeypatch.setattr(ScopedEntryFlowMixin, "_async_validate_scope", moved)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert result["errors"] == {"base": "home_location_changed"}


async def test_same_home_reference_aborts_duplicate(hass, enable_custom_integrations):
    """Home has a stable independent identity, not the current GPS hash."""
    data = {CONF_PROVIDER: "bbk", CONF_USE_HOME: True}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=compute_scope_key(data))
    entry.add_to_hass(hass)
    assert compute_scope_key(data) == "bbk:home:ha"
    assert (
        compute_scope_key({CONF_PROVIDER: "bbk", CONF_GPS_LOC: home_gps(hass)})
        != entry.unique_id
    )
    form = await home_form(hass, "bbk")
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert result["type"] == "abort" and result["reason"] == "already_configured"


def make_coordinator(hass, *, home=True):
    """Construct the real coordinator with a mockable provider and local store."""
    data = {
        CONF_PROVIDER: "dwd",
        **({CONF_USE_HOME: True} if home else {CONF_GPS_LOC: "51.0,6.0"}),
    }
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    provider = get_provider("dwd")
    return AlertsDataUpdateCoordinator(
        hass, entry, provider, USER_AGENT, GeometryStore()
    )


async def test_runtime_home_pin_and_reload(hass, monkeypatch):
    """Unchanged core settings do not reload; a move invalidates synchronously."""
    coord = make_coordinator(hass)
    before = home_gps(hass)
    config, _options = coord._resolve_config()
    assert config[CONF_GPS_LOC] == before and CONF_USE_HOME not in config
    assert coord.home_scope_current
    notify = MagicMock()
    reload = MagicMock()
    monkeypatch.setattr(coord, "async_update_listeners", notify)
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
    coord.async_home_config_changed(None)
    notify.assert_not_called()
    reload.assert_not_called()
    hass.config.latitude += 0.1
    assert not coord.home_scope_current
    coord.async_home_config_changed(None)
    coord.async_home_config_changed(None)
    notify.assert_called_once()
    reload.assert_called_once_with(coord.config_entry.entry_id)
    with pytest.raises(UpdateFailed, match="Home location"):
        coord._resolve_config()
    with pytest.raises(UpdateFailed, match="Home location"):
        await coord.async_apply([], fetched=True)
    health = source_health(coord, datetime.now(timezone.utc))
    assert health["status"] == "scope_changed" and not health["complete"]
    assert health["fresh_until"] is None


async def test_runtime_revalidates_only_once_and_rejects_moved_results(
    hass, monkeypatch
):
    """Validate the new point once per coordinator, never publish old results."""
    coord = make_coordinator(hass)
    validate = AsyncMock(return_value="dwd_unknown_location")
    monkeypatch.setattr(coord.provider, "async_validate_config", validate)
    fetch = AsyncMock(return_value=[])
    monkeypatch.setattr(coord.provider, "async_fetch", fetch)
    with pytest.raises(UpdateFailed, match="Home location validation failed"):
        await coord._async_update_data()
    fetch.assert_not_awaited()
    validate.return_value = None
    assert await coord._async_update_data() == {}
    assert await coord._async_update_data() == {}
    assert validate.await_count == 2 and fetch.await_count == 2

    async def moved(*_args, **_kwargs):
        hass.config.longitude += 0.1
        return [make_alert(id="old", provider="dwd")]

    monkeypatch.setattr(coord.provider, "async_fetch", moved)
    with pytest.raises(UpdateFailed, match="Home location changed"):
        await coord._async_update_data()
    assert not coord.home_scope_current


async def test_home_scope_change_survives_failed_fetch_and_restore(hass, monkeypatch):
    """A restored old-scope warning must not be retained after a partial new poll."""
    coord = make_coordinator(hass)
    new_config, options = coord._resolve_config()
    old_config = {**new_config, CONF_GPS_LOC: "50.0,7.0"}
    coord._scope_key = _scope_key(old_config, options)
    coord._store.restore(
        {
            "old": {
                "event": "Old location warning",
                "phase": "new",
                "expires": "2099-01-01T00:00:00Z",
                "severity_normalized": "severe",
            }
        },
        confirmed_at="2026-01-01T00:00:00Z",
    )
    monkeypatch.setattr(
        coord.provider, "async_validate_config", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        coord.provider, "async_fetch", AsyncMock(side_effect=ProviderError("network"))
    )
    with pytest.raises(UpdateFailed, match="network"):
        await coord._async_update_data()
    assert coord._scope_changed

    async def partial(*_args, **_kwargs):
        mark_incomplete("test_partial")
        return []

    monkeypatch.setattr(coord.provider, "async_fetch", partial)
    assert await coord._async_update_data() == {}
    assert coord.poll_issues == ("test_partial",)
    assert not coord._scope_changed


async def test_old_location_not_in_summary_or_aggregate(hass, hass_admin_user):
    """A changed home cannot expose old severe warnings or stale all-clear."""
    now = datetime.now(timezone.utc)
    alert = make_alert(
        id="old", provider="dwd", severity_normalized="severe", status="Actual"
    )
    entry, sensor = register_source(
        hass, records=[alert], home_scope_current=False, last_update_success_time=now
    )
    hass.config_entries.async_update_entry(
        entry, data={CONF_PROVIDER: "dwd", CONF_USE_HOME: True}
    )
    row = read_source_summary(hass, hass_admin_user, sensor, now)
    assert (
        row["coverage"] == "unknown"
        and row["active"]["count"] is None
        and row["active"]["top"] is None
    )
    assert row["last_success"] is None and row["valid_until"] is None
    e = source("dwd", home_scope_current=False, data={alert.id: alert})
    e.data = {CONF_PROVIDER: "dwd", CONF_USE_HOME: True}
    mock_hass, required = group(e)
    state, snap = location_snapshot(mock_hass, required, now)
    assert state == "unknown" and not snap["all_clear"] and not snap["alerts"]
    assert snap["sources"][0]["status"] == "scope_changed"
    assert required[e.entry_id]["scope"] == source_fingerprint(e)


async def test_location_group_rejects_mixed_scope_types(
    hass, enable_custom_integrations
):
    """A home move cannot leave a mixed-location group reporting all-clear."""
    home = MockConfigEntry(
        domain=DOMAIN, data={CONF_PROVIDER: "dwd", CONF_USE_HOME: True}
    )
    fixed = MockConfigEntry(
        domain=DOMAIN, data={CONF_PROVIDER: "bbk", CONF_GPS_LOC: "51.0,6.0"}
    )
    for entry in (home, fixed):
        entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "location_status"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"location_name": "Test", "location_sources": [home.entry_id, fixed.entry_id]},
    )
    assert result["errors"] == {"base": "mixed_location_scopes"}


@pytest.mark.parametrize(
    "provider,actual,expected",
    [
        ("bbk", "FR", True),
        ("dwd", "DE", False),
        ("eccc", "US", True),
        ("geosphere", "DE", True),
        ("meteoalarm", "GB", False),
        ("meteoalarm", "DE", True),
        ("gdacs", "FR", False),
    ],
)
def test_known_country_guard(hass, provider, actual, expected):
    """Use known HA country metadata and provider aliases, not a new geocoder."""
    hass.config.country = actual
    data = {CONF_PROVIDER: provider, CONF_COUNTRY: "UK"}
    assert bool(home_scope_error(hass, data)) is expected


async def test_country_mismatch_reconfigure_and_global_scope(
    hass, enable_custom_integrations
):
    """A country-bound source cannot claim coverage after a cross-border move."""
    hass.config.country = "DE"
    initial = home_reference(hass, {CONF_PROVIDER: "wmo", CONF_SOURCE_ID: "de-example"})
    assert initial[CONF_HOME_COUNTRY] == "DE"
    assert CONF_HOME_COUNTRY not in home_reference(hass, {CONF_PROVIDER: "gdacs"})
    hass.config.country = "FR"
    assert home_scope_error(hass, initial) == "home_location_country_mismatch"
    form = await home_form(hass, "bbk")
    assert form["errors"] == {"base": "home_location_country_mismatch"}
    hass.config.country = "DE"
    assert home_scope_error(hass, initial) is None


async def test_runtime_country_change_invalidates_pinned_home(hass, monkeypatch):
    """Country changes alone invalidate a national home reference, even with no GPS move."""
    hass.config.country = "DE"
    coord = make_coordinator(hass)
    notify = MagicMock()
    reload = MagicMock()
    monkeypatch.setattr(coord, "async_update_listeners", notify)
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
    assert coord.home_scope_current
    hass.config.country = "FR"
    assert not coord.home_scope_current
    coord.async_home_config_changed(None)
    notify.assert_called_once()
    reload.assert_called_once_with(coord.config_entry.entry_id)
    with pytest.raises(UpdateFailed):
        coord._resolve_config()
