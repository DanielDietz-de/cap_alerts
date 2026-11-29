"""Resolve the explicitly selected Home Assistant home without storing its GPS."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    CONF_COUNTRY,
    CONF_HOME_COUNTRY,
    CONF_PROVIDER,
    HA_ONBOARDING_LATITUDE,
    HA_ONBOARDING_LONGITUDE,
    METEOALARM_COUNTRY_CODE_ALIASES,
)


def home_gps(hass: HomeAssistant) -> str | None:
    """Return the configured valid point, never an onboarding/unset sentinel."""
    lat, lon = hass.config.latitude, hass.config.longitude
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    if isinstance(lat, bool) or isinstance(lon, bool):
        return None
    if not (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90 <= lat <= 90
        and -180 <= lon <= 180
    ):
        return None
    if (lat, lon) in ((0, 0), (HA_ONBOARDING_LATITUDE, HA_ONBOARDING_LONGITUDE)):
        return None
    return f"{lat},{lon}"


# Only national feeds whose geographic country is explicit. Other providers
# keep their own authoritative scope validator and the selected authority.
_NATIONAL_COUNTRIES = {"bbk": "DE", "dwd": "DE", "eccc": "CA", "geosphere": "AT"}


def home_country(hass: HomeAssistant) -> str | None:
    """Use HA's configured country only, never infer it from a GPS point."""
    value = hass.config.country
    return value.upper() if isinstance(value, str) and value else None


def home_scope_error(hass: HomeAssistant, data: Mapping[str, Any]) -> str | None:
    """Reject unset home or a known country mismatch without any network call."""
    if home_gps(hass) is None:
        return "home_location_unavailable"
    country = home_country(hass)
    if data.get(CONF_HOME_COUNTRY) and country != data[CONF_HOME_COUNTRY]:
        return "home_location_country_mismatch"
    provider = str(data.get(CONF_PROVIDER, ""))
    expected = _NATIONAL_COUNTRIES.get(provider)
    if provider == "meteoalarm":
        expected = data.get(CONF_COUNTRY)
        if country is not None:
            country = METEOALARM_COUNTRY_CODE_ALIASES.get(country, country)
    if expected and country and country != expected:
        return "home_location_country_mismatch"
    return None


def home_reference(hass: HomeAssistant, data: Mapping[str, Any]) -> dict[str, Any]:
    """Persist known country for non-global sources so cross-border moves fail closed."""
    result = dict(data)
    if data.get(CONF_PROVIDER) != "gdacs" and (country := home_country(hass)):
        result[CONF_HOME_COUNTRY] = country
    return result
