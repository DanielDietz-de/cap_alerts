"""Websocket command for externalized alert geometry (RFC §2.4)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.const import ERR_NOT_FOUND
from homeassistant.components.websocket_api.decorators import (
    async_response,
    websocket_command,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .geometry_access import can_read_geometry
from .location import MAX_SOURCES
from .schema import vol
from .summary import read_source_summary


def async_register(hass: HomeAssistant) -> None:
    """Register the authenticated geometry and warning-summary read APIs."""
    websocket_api.async_register_command(hass, _ws_get_geometry)
    websocket_api.async_register_command(hass, _ws_get_summary)


@websocket_command(
    {
        vol.Required("type"): "cap_alerts/geometry",
        vol.Required("geometry_ref"): str,
    }
)
@async_response
async def _ws_get_geometry(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Authorize the incident entity and return its externalized GeoJSON geometry."""
    store = hass.data[DOMAIN]["geometry_store"]
    ref = msg["geometry_ref"]
    if not can_read_geometry(hass, connection.user, ref):
        connection.send_error(msg["id"], ERR_NOT_FOUND, "Unknown geometry_ref")
        return
    geom = await store.get(ref)
    if geom is None:
        connection.send_error(msg["id"], ERR_NOT_FOUND, "Unknown geometry_ref")
        return
    connection.send_result(
        msg["id"],
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": {"ref": ref},
                }
            ],
        },
    )


@websocket_command(
    {
        vol.Required("type"): "cap_alerts/summary",
        vol.Required("entity_ids"): vol.All(
            [
                vol.All(
                    str, vol.Length(min=8, max=255), vol.Match(r"^sensor\.[a-z0-9_]+$")
                )
            ],
            vol.Length(min=1, max=MAX_SOURCES),
            vol.Unique(),
        ),
    }
)
@async_response
async def _ws_get_summary(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Project selected scopes atomically through the existing coordinator."""
    now = datetime.now(timezone.utc)
    connection.send_result(
        msg["id"],
        {
            "schema": 1,
            "observed_at": now.isoformat(),
            "sources": [
                read_source_summary(hass, connection.user, entity_id, now)
                for entity_id in msg["entity_ids"]
            ],
        },
    )
