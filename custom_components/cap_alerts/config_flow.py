"""Config flow for CAP Alerts: setup, reconfigure, and options flows.

The flow handler is one class per Home Assistant's contract, assembled here
from one mixin per provider. Each module under ``flows/`` owns its steps, its
validators, and the option fields only it renders; this module owns the
entry points that pick a provider and the options flow's shared fields.

The steps sit in a sibling package rather than a ``config_flow/`` package of
their own because hassfest requires the flow to be defined in a file literally
named ``config_flow.py``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_EXCLUDE_MARINE,
    CONF_GDACS_EVENT_TYPES,
    CONF_GEOCODE_PREFIXES,
    CONF_INCLUDE_TEST_MESSAGES,
    CONF_PROVIDER,
    CONF_SCAN_INTERVAL,
    CONF_TIMEOUT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DOMAIN,
    GDACS_EVENT_TYPES,
    LOCATION_PROVIDER,
    WEATHER_PROVIDER,
)
from .conventions import row_for
from .flows import (
    au,
    bbk,
    dwd,
    eccc,
    gdacs,
    geosphere,
    location,
    meteoalarm,
    nws,
    twc,
    weather_fusion,
    wmo,
)
from .flows.common import OptionsSchema, _validate_geocode_prefixes
from .providers import get_provider
from .schema import vol

# Providers that add fields to the options form, in the order the setup menu
# offers them. A provider absent here (NWS) has nothing beyond the shared
# polling fields.
_OPTIONS_SCHEMAS: dict[str, Callable[[ConfigEntry], OptionsSchema]] = {
    "eccc": eccc.options_schema,
    "meteoalarm": meteoalarm.options_schema,
    "wmo": wmo.options_schema,
    "gdacs": gdacs.options_schema,
    "bbk": bbk.options_schema,
    "au": au.options_schema,
    "geosphere": geosphere.options_schema,
}

# Providers whose records never carry a CAP status of their own: GDACS (RSS
# items) and GeoSphere (GeoJSON) are built as ``Actual``, so the test-message
# toggle (#438) has nothing to admit there. Every other provider gets it.
_SYNTHETIC_STATUS_PROVIDERS = frozenset({"gdacs", "geosphere"})

# Providers that check a submitted option against the network before it is
# saved, called after the shared validators pass and before the entry is
# written. Each returns a ``strings.json`` ``options.error`` key or ``None``.
_OPTIONS_VALIDATORS: dict[
    str,
    Callable[[HomeAssistant, ConfigEntry, Mapping[str, Any]], Awaitable[str | None]],
] = {
    "wmo": wmo.async_validate_options,
}


class CAPAlertsFlowHandler(
    nws.NWSFlowMixin,
    eccc.ECCCFlowMixin,
    meteoalarm.MeteoAlarmFlowMixin,
    wmo.WMOFlowMixin,
    gdacs.GDACSFlowMixin,
    bbk.BBKFlowMixin,
    au.AUFlowMixin,
    geosphere.GeoSphereFlowMixin,
    twc.TWCFlowMixin,
    dwd.DWDFlowMixin,
    location.LocationFlowMixin,
    weather_fusion.WeatherFlowMixin,
    ConfigFlow,
    domain=DOMAIN,
):
    """Handle config flow for CAP Alerts."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Select the behavior options flow for the configured entry type."""
        if config_entry.data.get(CONF_PROVIDER) in (
            LOCATION_PROVIDER,
            WEATHER_PROVIDER,
        ):
            return ScopeOptionsFlow()
        return CAPAlertsOptionsFlowHandler()

    # ── Initial setup ──

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the purpose of the new hub before choosing a source."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[
                "weather_fusion",
                "weather_warnings",
                "civil_warnings",
                "location_status",
            ],
        )

    async def async_step_weather_warnings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """List providers that deliver weather warnings, not forecasts."""
        return self.async_show_menu(
            step_id="weather_warnings",
            menu_options=[
                "dwd",
                "meteoalarm",
                "nws",
                "eccc",
                "geosphere",
                "wmo",
                "bbk",
                "user",
            ],
        )

    async def async_step_civil_warnings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """List providers that deliver public safety and disaster warnings."""
        return self.async_show_menu(
            step_id="civil_warnings",
            menu_options=["bbk", "gdacs", "au", "twc", "user"],
        )

    # ── Reconfigure flow ──

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow full reconfiguration including provider change."""
        if self._get_reconfigure_entry().data.get(CONF_PROVIDER) == WEATHER_PROVIDER:
            return await self.async_step_reconfigure_weather_fusion()
        if self._get_reconfigure_entry().data.get(CONF_PROVIDER) == LOCATION_PROVIDER:
            return await self.async_step_reconfigure_location_status()
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=[
                "reconfigure_nws",
                "reconfigure_eccc",
                "reconfigure_meteoalarm",
                "reconfigure_wmo",
                "reconfigure_gdacs",
                "reconfigure_bbk",
                "reconfigure_au",
                "reconfigure_geosphere",
                "reconfigure_twc",
                "reconfigure_dwd",
            ],
        )


class CAPAlertsOptionsFlowHandler(OptionsFlow):
    """Handle options flow for CAP Alerts."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate provider options and preserve the scope of the existing entry."""
        errors: dict[str, str] = {}
        provider = self.config_entry.data.get(CONF_PROVIDER)
        if user_input is not None:
            prefixes, err = _validate_geocode_prefixes(
                str(user_input.get(CONF_GEOCODE_PREFIXES, "") or "")
            )
            validator = _OPTIONS_VALIDATORS.get(provider or "")
            if not err and validator is not None:
                err = await validator(self.hass, self.config_entry, user_input)
            if err:
                errors["base"] = err
            else:
                data = {**user_input}
                # Absent rather than empty when unset, so the coordinator's
                # `.get(...) or []` short-circuits and options stay tidy.
                if prefixes:
                    data[CONF_GEOCODE_PREFIXES] = prefixes
                else:
                    data.pop(CONF_GEOCODE_PREFIXES, None)
                # The GDACS multiselect materializes its all-types default into
                # user_input on save, and a stored list is a closed set — a
                # hazard code GDACS adds later would be silently dropped by an
                # entry that never chose to narrow. All types selected (or
                # none) means "no narrowing", and no narrowing is spelled
                # "absent", same as the prefixes above.
                event_types = data.get(CONF_GDACS_EVENT_TYPES)
                if event_types is not None and (
                    not event_types or set(event_types) == set(GDACS_EVENT_TYPES)
                ):
                    data.pop(CONF_GDACS_EVENT_TYPES)
                return self.async_create_entry(title="", data=data)

        schema: OptionsSchema = {
            vol.Optional(
                CONF_SCAN_INTERVAL,
                default=self.config_entry.options.get(
                    CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                ),
            ): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
            vol.Optional(
                CONF_TIMEOUT,
                default=self.config_entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT),
            ): vol.All(vol.Coerce(int), vol.Range(min=5, max=120)),
        }

        provider_schema = _OPTIONS_SCHEMAS.get(provider or "")
        if provider_schema is not None:
            schema.update(provider_schema(self.config_entry))

        # Marine-alert exclusion is only meaningful for providers that classify
        # marine zones (NWS UGC prefixes, ECCC CLC "00…"). Asked of the
        # provider's own row rather than re-listing them here, so a provider
        # that gains a marine discriminator gets the toggle without a second
        # edit. Read off the provider, not the rows in force, so the form is
        # right for an entry that has not loaded.
        row = row_for(get_provider(provider or "").conventions, provider or "")
        if row.classifies_marine:
            schema[
                vol.Optional(
                    CONF_EXCLUDE_MARINE,
                    default=self.config_entry.options.get(CONF_EXCLUDE_MARINE, False),
                )
            ] = bool

        # Test and Exercise messages are dropped at ingest unless the entry opts
        # in, for running an automation end to end against a scheduled drill.
        if provider not in _SYNTHETIC_STATUS_PROVIDERS:
            schema[
                vol.Optional(
                    CONF_INCLUDE_TEST_MESSAGES,
                    default=self.config_entry.options.get(
                        CONF_INCLUDE_TEST_MESSAGES, False
                    ),
                )
            ] = bool

        # Area-code narrowing composes with every location mode, but only on
        # sources that publish geocodes at all — GDACS never does, so there the
        # field's only possible effect is a permanently unavailable entry.
        # Asked of the provider's row, like the marine toggle above. The
        # field re-renders from the rejected input rather than the stored
        # value, so a typo is shown back to the user to correct instead of
        # silently reverting.
        if row.publishes_geocodes:
            stored_prefixes = self.config_entry.options.get(CONF_GEOCODE_PREFIXES) or []
            prefix_default = (
                str(user_input.get(CONF_GEOCODE_PREFIXES, "") or "")
                if user_input is not None
                else ",".join(stored_prefixes)
            )
            schema[vol.Optional(CONF_GEOCODE_PREFIXES, default=prefix_default)] = str

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            errors=errors,
        )


class ScopeOptionsFlow(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Direct the user to the canonical weather or warning scope editor."""
        if self.config_entry.data.get(CONF_PROVIDER) == WEATHER_PROVIDER:
            return self.async_abort(reason="weather_reconfigure_only")
        return self.async_abort(reason="location_reconfigure_only")
