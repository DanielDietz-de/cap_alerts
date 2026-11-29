"""Public HTTP headers must never identify the HA installation."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cap_alerts.const import BBK_DASHBOARD_URL, DOMAIN, USER_AGENT


def test_generic_user_agent():
    assert (
        USER_AGENT
        == "HomeAssistant-CAPAlerts (+https://github.com/DanielDietz-de/cap_alerts)"
    )


@pytest.mark.asyncio
async def test_setup_never_reads_or_transmits_instance_id(
    hass, aioclient_mock, enable_custom_integrations
):
    url = BBK_DASHBOARD_URL.format(ars="100410000000")
    aioclient_mock.get(url, json=[])
    entry = MockConfigEntry(
        domain=DOMAIN, title="bbk", data={"provider": "bbk", "zone_id": "100410000000"}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.helpers.instance_id.async_get", new_callable=AsyncMock
    ) as get_id:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        get_id.assert_not_awaited()
    headers = [
        h for _, requested, _, h in aioclient_mock.mock_calls if str(requested) == url
    ]
    assert headers
    assert all(h.get("User-Agent") == USER_AGENT for h in headers)
