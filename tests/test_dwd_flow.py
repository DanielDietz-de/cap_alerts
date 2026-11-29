"""Real HA config flows for static GPS and warning-cell scopes."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cap_alerts.flows.common import ScopedEntryFlowMixin

DOMAIN = "cap_alerts"


@pytest.fixture
def scope_check(monkeypatch):
    async def check(self, data):
        if data.get("zone_id") == "705111002" or data.get("gps_loc") == "51.0,7.0":
            return "dwd_unknown_location"
        return None

    monkeypatch.setattr(ScopedEntryFlowMixin, "_async_validate_scope", check)


@pytest.mark.parametrize(
    "mode,field,value,bad,unknown",
    [
        ("gps_loc", "gps_loc", "51.23,6.78", "invalid", "51,7"),
        ("cell", "zone_id", "705111001", "x", "705111002"),
    ],
)
@pytest.mark.parametrize("reconfigure", [False, True])
async def test_static_scope(
    hass,
    enable_custom_integrations,
    scope_check,
    mode,
    field,
    value,
    bad,
    unknown,
    reconfigure,
):
    if reconfigure:
        entry = MockConfigEntry(
            domain=DOMAIN, data={"provider": "dwd", "zone_id": "105111000"}, title="old"
        )
        entry.add_to_hass(hass)
        result = await entry.start_reconfigure_flow(hass)
        prefix = "reconfigure_"
    else:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        prefix = ""
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "weather_warnings"}
        )
    for step in (prefix + "dwd", prefix + "dwd_" + mode):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": step}
        )
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {field: bad}
    )
    assert result["errors"]["base"] in {"invalid_gps", "dwd_unknown_location"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {field: unknown}
    )
    assert result["errors"]["base"] == "dwd_unknown_location"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {field: value}
    )
    if reconfigure:
        assert (
            result["type"] == "abort" and result["reason"] == "reconfigure_successful"
        )
        assert entry.data == {"provider": "dwd", field: value}
    else:
        assert result["type"] == "create_entry"
        assert result["data"] == {"provider": "dwd", field: value}
