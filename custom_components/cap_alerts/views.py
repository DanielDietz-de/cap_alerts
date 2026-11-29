"""REST view for externalized alert geometry (RFC §2.4)."""

from __future__ import annotations

from typing import Any

from aiohttp import web
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView

from .geometry_access import can_read_geometry
from .geometry_store import GeometryStore


def _feature_collection(ref: str, geometry: dict[str, Any]) -> dict[str, Any]:
    """Wrap a verified geometry in the public GeoJSON FeatureCollection contract."""
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {"ref": ref},
            }
        ],
    }


class CapAlertsGeometryView(HomeAssistantView):
    """Serve geometry by ref as a GeoJSON FeatureCollection."""

    url = "/api/cap_alerts/geometry/{geometry_ref}"
    name = "api:cap_alerts:geometry"

    def __init__(self, store: GeometryStore) -> None:
        """Bind the authenticated REST view to the bounded geometry store."""
        self._store = store

    async def get(self, request: web.Request, geometry_ref: str) -> web.Response:
        """Authorize the owning incident and return its geometry or a generic not-found."""
        if not can_read_geometry(
            request.app[KEY_HASS], request.get(KEY_HASS_USER), geometry_ref
        ):
            return self.json_message("Not found", status_code=404)
        geom = await self._store.get(geometry_ref)
        if geom is None:
            return self.json_message("Not found", status_code=404)
        return self.json(_feature_collection(geometry_ref, geom))
