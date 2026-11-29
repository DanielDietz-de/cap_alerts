"""Authorize externalized geometry exactly like the owning alert entity."""

from __future__ import annotations

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN


def can_read_geometry(hass: HomeAssistant, user: User | None, ref: str) -> bool:
    """Return false for malformed, orphaned or unauthorized geometry handles."""
    if user is None:
        return False
    try:
        base, digest = ref.rsplit(":", 1)
        entry_id, provider, alert_id = base.split(":", 2)
    except ValueError:
        return False
    if not all((entry_id, provider, alert_id)) or len(digest) != 8:
        return False
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_{provider}_{alert_id}"
    )
    return entity_id is not None and user.permissions.check_entity(
        entity_id, POLICY_READ
    )
