"""REST view + WS command: happy path and miss."""

from __future__ import annotations

import inspect
import json
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.http.const import KEY_HASS, KEY_HASS_USER

from custom_components.cap_alerts import geometry_store as gs_mod
from custom_components.cap_alerts import views as views_mod
from custom_components.cap_alerts import websocket as websocket_mod

# ``async_response``/``websocket_command`` wrap the handler in a scheduling
# callback; unwrap back to the original coroutine function.
_ws_get_geometry = inspect.unwrap(websocket_mod._ws_get_geometry)


def _resp_payload(resp):
    """JSON payload of an aiohttp response."""
    return json.loads(resp.body)


@pytest.mark.asyncio
async def test_rest_view_returns_feature_collection(monkeypatch):
    monkeypatch.setattr(views_mod, "can_read_geometry", lambda *_: True)
    request = MagicMock()
    store = gs_mod.GeometryStore()
    geom = {"type": "Point", "coordinates": [-75.0, 35.0]}
    await store.put("nws:a", geom)

    view = views_mod.CapAlertsGeometryView(store)
    resp = await view.get(request=request, geometry_ref="nws:a")

    assert resp.status == 200
    payload = _resp_payload(resp)
    assert payload["type"] == "FeatureCollection"
    assert payload["features"][0]["geometry"] == geom
    assert payload["features"][0]["properties"]["ref"] == "nws:a"


@pytest.mark.asyncio
async def test_rest_view_404_on_unknown_ref(monkeypatch):
    monkeypatch.setattr(views_mod, "can_read_geometry", lambda *_: True)
    request = MagicMock()
    store = gs_mod.GeometryStore()
    view = views_mod.CapAlertsGeometryView(store)
    resp = await view.get(request=request, geometry_ref="nws:missing")
    assert resp.status == 404


@pytest.mark.asyncio
async def test_ws_command_returns_feature_collection(monkeypatch):
    monkeypatch.setattr(websocket_mod, "can_read_geometry", lambda *_: True)
    store = gs_mod.GeometryStore()
    geom = {"type": "Point", "coordinates": [-75.0, 35.0]}
    await store.put("nws:a", geom)

    hass = MagicMock()
    hass.data = {"cap_alerts": {"geometry_store": store}}
    conn = MagicMock()
    conn.send_result = MagicMock()
    conn.send_error = MagicMock()

    msg = {"id": 1, "type": "cap_alerts/geometry", "geometry_ref": "nws:a"}
    await _ws_get_geometry(hass, conn, msg)

    conn.send_result.assert_called_once()
    _id, payload = conn.send_result.call_args.args
    assert _id == 1
    assert payload["type"] == "FeatureCollection"
    assert payload["features"][0]["geometry"] == geom
    conn.send_error.assert_not_called()


@pytest.mark.asyncio
async def test_ws_command_sends_error_on_unknown_ref(monkeypatch):
    monkeypatch.setattr(websocket_mod, "can_read_geometry", lambda *_: True)
    store = gs_mod.GeometryStore()

    hass = MagicMock()
    hass.data = {"cap_alerts": {"geometry_store": store}}
    conn = MagicMock()
    conn.send_result = MagicMock()
    conn.send_error = MagicMock()

    msg = {"id": 7, "type": "cap_alerts/geometry", "geometry_ref": "nws:missing"}
    await _ws_get_geometry(hass, conn, msg)

    conn.send_error.assert_called_once()
    conn.send_result.assert_not_called()


@pytest.mark.asyncio
async def test_geometry_permission_denied(monkeypatch):
    from custom_components.cap_alerts.geometry_access import can_read_geometry

    hass = MagicMock()
    user = MagicMock()
    ref = "entry:bbk:a:12345678"
    with patch("custom_components.cap_alerts.geometry_access.er.async_get") as registry:
        registry.return_value.async_get_entity_id.return_value = "sensor.secret"
        user.permissions.check_entity.return_value = False
        assert not can_read_geometry(hass, user, ref)
        user.permissions.check_entity.return_value = True
        assert can_read_geometry(hass, user, ref)
        registry.return_value.async_get_entity_id.return_value = None
        assert not can_read_geometry(hass, user, ref)
    assert not can_read_geometry(hass, user, "broken")
    assert not can_read_geometry(hass, None, ref)

    store = gs_mod.GeometryStore()
    await store.put(ref, {"type": "Point", "coordinates": [0, 0]})
    request = MagicMock()
    request.app = {KEY_HASS: hass}
    request.get = lambda key: user if key == KEY_HASS_USER else None
    monkeypatch.setattr(views_mod, "can_read_geometry", lambda *_: False)
    assert (
        await views_mod.CapAlertsGeometryView(store).get(request, ref)
    ).status == 404
    monkeypatch.setattr(websocket_mod, "can_read_geometry", lambda *_: False)
    hass.data = {"cap_alerts": {"geometry_store": store}}
    conn = MagicMock()
    await _ws_get_geometry(hass, conn, {"id": 1, "geometry_ref": ref})
    conn.send_error.assert_called_once()
    conn.send_result.assert_not_called()
