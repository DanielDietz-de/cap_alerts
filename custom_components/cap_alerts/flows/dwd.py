"""Fixed GPS or DWD warning-cell configuration."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult

from ..const import CONF_GPS_LOC, CONF_PROVIDER, CONF_ZONE_ID
from ..providers.dwd import valid_cell
from ..schema import vol
from .common import ScopedEntryFlowMixin, _gps_schema, _home_gps, _validate_gps


def _cell_schema(default: str = "") -> vol.Schema:
    """Build a form requiring a DWD warning-cell identifier."""
    return vol.Schema({vol.Required(CONF_ZONE_ID, default=default): str})


class DWDFlowMixin(ScopedEntryFlowMixin):
    """DWD setup and reconfiguration."""

    async def async_step_dwd(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer fixed-coordinate and warning-cell configuration modes."""
        return self.async_show_menu(
            step_id="dwd", menu_options=["dwd_home", "dwd_gps_loc", "dwd_cell", "user"]
        )

    async def async_step_dwd_home(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure this provider to follow the Home Assistant home."""
        return await self._async_home_location_step(
            "dwd_home", {CONF_PROVIDER: "dwd"}, user_input
        )

    async def async_step_dwd_gps_loc(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate and create the entry using the fixed German GPS location."""
        errors = {}
        if user_input is not None:
            gps, err = _validate_gps(user_input[CONF_GPS_LOC])
            data = {CONF_PROVIDER: "dwd", CONF_GPS_LOC: gps}
            if err or (err := await self._async_validate_scope(data)):
                errors["base"] = err
            else:
                return await self._async_create_scoped_entry(data)
        return self.async_show_form(
            step_id="dwd_gps_loc",
            data_schema=_gps_schema(_home_gps(self.hass)),
            errors=errors,
        )

    async def async_step_dwd_cell(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate and create the entry using the official nine-digit warning-cell ID."""
        errors = {}
        if user_input is not None:
            cell = user_input[CONF_ZONE_ID].strip()
            data = {CONF_PROVIDER: "dwd", CONF_ZONE_ID: cell}
            if not valid_cell(cell):
                errors["base"] = "dwd_unknown_location"
            elif err := await self._async_validate_scope(data):
                errors["base"] = err
            else:
                return await self._async_create_scoped_entry(data)
        return self.async_show_form(
            step_id="dwd_cell", data_schema=_cell_schema(), errors=errors
        )

    async def async_step_reconfigure_dwd(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer supported direct German weather scope modes for reconfiguration."""
        return self.async_show_menu(
            step_id="reconfigure_dwd",
            menu_options=[
                "reconfigure_dwd_home",
                "reconfigure_dwd_gps_loc",
                "reconfigure_dwd_cell",
                "reconfigure",
            ],
        )

    async def async_step_reconfigure_dwd_home(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure this provider to follow the Home Assistant home."""
        return await self._async_home_location_step(
            "reconfigure_dwd_home",
            {CONF_PROVIDER: "dwd"},
            user_input,
            self._get_reconfigure_entry(),
        )

    async def async_step_reconfigure_dwd_gps_loc(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate and update the existing entry using the fixed German GPS location."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            gps, err = _validate_gps(user_input[CONF_GPS_LOC])
            data = {CONF_PROVIDER: "dwd", CONF_GPS_LOC: gps}
            if err or (err := await self._async_validate_scope(data)):
                errors["base"] = err
            else:
                return await self._async_update_scoped_entry(entry, data)
        return self.async_show_form(
            step_id="reconfigure_dwd_gps_loc",
            data_schema=_gps_schema(
                entry.data.get(CONF_GPS_LOC) or _home_gps(self.hass)
            ),
            errors=errors,
        )

    async def async_step_reconfigure_dwd_cell(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate and update the existing entry using the official nine-digit warning-cell ID."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            cell = user_input[CONF_ZONE_ID].strip()
            data = {CONF_PROVIDER: "dwd", CONF_ZONE_ID: cell}
            if not valid_cell(cell):
                errors["base"] = "dwd_unknown_location"
            elif err := await self._async_validate_scope(data):
                errors["base"] = err
            else:
                return await self._async_update_scoped_entry(entry, data)
        return self.async_show_form(
            step_id="reconfigure_dwd_cell",
            data_schema=_cell_schema(entry.data.get(CONF_ZONE_ID, "")),
            errors=errors,
        )
