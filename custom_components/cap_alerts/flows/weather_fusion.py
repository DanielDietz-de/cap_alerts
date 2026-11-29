"""Optional home weather configuration, separate from alert scopes."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from ..const import CONF_PROVIDER, CONF_USE_HOME, WEATHER_PROVIDER
from ..home_location import home_country, home_gps
from ..schema import vol
from ..weather_data.coordinator import (
    BRIGHT_RADAR,
    BRIGHT_SKY,
    MOON_ENTITY,
    NATIVE_ENTITIES,
    OPEN_METEO,
    OPEN_MODEL,
    RADAR_ENTITY,
    TEMPERATURE_ENTITY,
    allowed_sensor,
    local_sensor_valid,
    scope_binding,
    validated_native,
)
from ..weather_data.model import valid_time
from ..weather_data.providers import OPEN_MODELS
from .common import ScopedEntryFlowMixin


class WeatherFlowMixin(ScopedEntryFlowMixin):
    async def async_step_weather_fusion(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the optional weather service for HA's configured home."""
        return await self._weather_form("weather_fusion", user_input)

    async def async_step_reconfigure_weather_fusion(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure only the weather entry, never convert a warning source."""
        return await self._weather_form(
            "reconfigure_weather_fusion", user_input, self._get_reconfigure_entry()
        )

    async def _weather_form(
        self,
        step: str,
        user_input: dict[str, Any] | None,
        entry: ConfigEntry | None = None,
    ) -> ConfigFlowResult:
        """Require explicitly selected home sources and opt-in external polling."""
        previous = entry.data if entry is not None else {}
        errors: dict[str, str] = {}
        if user_input is not None:
            native = user_input.get(NATIVE_ENTITIES, [])
            direct = user_input.get(OPEN_METEO, False)
            bright = user_input.get(BRIGHT_SKY, False)
            radar = user_input.get(BRIGHT_RADAR, False)
            model = user_input.get(OPEN_MODEL, "best_match")
            if home_gps(self.hass) is None:
                errors["base"] = "home_location_unavailable"
            elif (
                not validated_native(self.hass, native)
                or not (direct or native or bright)
                or model not in OPEN_MODELS
                or ((bright or radar) and home_country(self.hass) != "DE")
                or (
                    user_input.get(RADAR_ENTITY)
                    and not allowed_sensor(
                        self.hass,
                        user_input[RADAR_ENTITY],
                        frozenset({"dwd_precipitation"}),
                    )
                )
                or (
                    user_input.get(MOON_ENTITY)
                    and not allowed_sensor(
                        self.hass, user_input[MOON_ENTITY], frozenset({"moon"})
                    )
                )
                or (
                    user_input.get(TEMPERATURE_ENTITY)
                    and not local_sensor_valid(
                        self.hass, user_input[TEMPERATURE_ENTITY]
                    )
                )
            ):
                errors["base"] = "invalid_weather_sources"
            elif user_input.get(RADAR_ENTITY) and (
                (radar_state := self.hass.states.get(user_input[RADAR_ENTITY])) is None
                or valid_time(radar_state.attributes.get("source_timestamp")) is None
            ):
                errors["base"] = "radar_timestamp_required"
            else:
                data = {
                    CONF_PROVIDER: WEATHER_PROVIDER,
                    CONF_USE_HOME: True,
                    OPEN_METEO: bool(direct),
                    OPEN_MODEL: model,
                    BRIGHT_SKY: bool(bright),
                    BRIGHT_RADAR: bool(radar),
                    NATIVE_ENTITIES: native,
                    **scope_binding(self.hass),
                }
                data.update(
                    {
                        k: user_input[k]
                        for k in (RADAR_ENTITY, MOON_ENTITY, TEMPERATURE_ENTITY)
                        if user_input.get(k)
                    }
                )
                if entry is not None:
                    return await self._async_update_scoped_entry(entry, data)
                return await self._async_create_scoped_entry(data)
        schema: dict[Any, Any] = {
            vol.Required(OPEN_METEO, default=previous.get(OPEN_METEO, False)): bool,
            vol.Required(
                OPEN_MODEL, default=previous.get(OPEN_MODEL, "best_match")
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(OPEN_MODELS), mode=SelectSelectorMode.DROPDOWN
                )
            ),
            vol.Required(BRIGHT_SKY, default=previous.get(BRIGHT_SKY, False)): bool,
            vol.Required(BRIGHT_RADAR, default=previous.get(BRIGHT_RADAR, False)): bool,
            vol.Optional(
                NATIVE_ENTITIES,
                description={"suggested_value": previous.get(NATIVE_ENTITIES, [])},
            ): EntitySelector(
                EntitySelectorConfig(domain="weather", multiple=True, reorder=True)
            ),
        }
        for key, domain, integration in (
            (RADAR_ENTITY, "sensor", "dwd_precipitation"),
            (MOON_ENTITY, "sensor", "moon"),
            (TEMPERATURE_ENTITY, "sensor", None),
        ):
            field = (
                vol.Optional(key, description={"suggested_value": previous[key]})
                if previous.get(key)
                else vol.Optional(key)
            )
            config = EntitySelectorConfig(domain=domain)
            if integration:
                config["integration"] = integration
            if key == TEMPERATURE_ENTITY:
                config["device_class"] = "temperature"
            schema[field] = EntitySelector(config)
        return self.async_show_form(
            step_id=step, data_schema=vol.Schema(schema), errors=errors
        )
