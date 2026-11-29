"""Explicit, static location composition. No moving trackers."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from ..const import (
    CONF_LOCATION_NAME,
    CONF_LOCATION_SOURCES,
    CONF_PROVIDER,
    CONF_USE_HOME,
    LOCATION_PROVIDER,
)
from ..location import MAX_SOURCES, configured_sources, source_fingerprint
from ..schema import vol
from .common import ScopedEntryFlowMixin


class LocationFlowMixin(ScopedEntryFlowMixin):
    async def async_step_location_status(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Open the form for an explicitly composed fixed-location warning status."""
        return await self._location_form("location_status", user_input)

    async def async_step_reconfigure_location_status(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reopen the location form with the existing required sources selected."""
        return await self._location_form(
            "reconfigure_location_status", user_input, self._get_reconfigure_entry()
        )

    async def _location_form(
        self,
        step: str,
        user_input: dict[str, Any] | None,
        entry: ConfigEntry | None = None,
    ) -> ConfigFlowResult:
        """Validate the name and bounded source selection before storing scope fingerprints."""
        available = {
            e.entry_id: e
            for e in configured_sources(self.hass)
            if entry is None or e.entry_id != entry.entry_id
        }
        errors: dict[str, str] = {}
        previous = entry.data if entry is not None else {}
        if user_input is not None:
            name = str(user_input[CONF_LOCATION_NAME]).strip()
            ids = list(dict.fromkeys(user_input[CONF_LOCATION_SOURCES]))
            if (
                not name
                or len(name) > 64
                or not ids
                or len(ids) > MAX_SOURCES
                or not all(i in available for i in ids)
            ):
                errors["base"] = "invalid_location_sources"
            elif len({bool(available[i].data.get(CONF_USE_HOME)) for i in ids}) > 1:
                errors["base"] = "mixed_location_scopes"
            else:
                data = {
                    CONF_PROVIDER: LOCATION_PROVIDER,
                    CONF_LOCATION_NAME: name,
                    CONF_LOCATION_SOURCES: {
                        i: {
                            "scope": source_fingerprint(available[i]),
                            "provider": available[i].data[CONF_PROVIDER],
                        }
                        for i in ids
                    },
                }
                if entry is not None:
                    return await self._async_update_scoped_entry(entry, data)
                return await self._async_create_scoped_entry(data)
        source_options = [
            SelectOptionDict(value=e.entry_id, label=e.title)
            for e in available.values()
        ]
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_LOCATION_NAME,
                        default=previous.get(CONF_LOCATION_NAME, "Home"),
                    ): str,
                    vol.Required(
                        CONF_LOCATION_SOURCES,
                        default=[
                            i
                            for i in previous.get(CONF_LOCATION_SOURCES, {})
                            if i in available
                        ],
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=source_options,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                }
            ),
            errors=errors,
        )
