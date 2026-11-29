"""Optional home weather configuration, separate from alert scopes."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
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
    local_sensor_valid,
    scope_binding,
    validated_native,
)
from ..weather_data.model import valid_time
from ..weather_data.providers import OPEN_MODELS, native_platform
from .common import ScopedEntryFlowMixin


def _weather_candidates(hass: HomeAssistant) -> dict[str, list[str]]:
    """Offer enabled, compatible registry entities, not unrelated provider sensors.

    Registry translation keys identify the HymecNG type and native Moon
    phase even when the entities are unavailable or have been renamed.
    Existing external entities still need the same-location confirmation.
    """
    candidates: dict[str, list[str]] = {
        NATIVE_ENTITIES: [],
        RADAR_ENTITY: [],
        MOON_ENTITY: [],
        TEMPERATURE_ENTITY: [],
    }
    for entity in er.async_get(hass).entities.values():
        if entity.disabled_by is not None:
            continue
        entity_id = entity.entity_id
        if entity.domain == "weather" and native_platform(hass, entity_id):
            candidates[NATIVE_ENTITIES].append(entity_id)
        elif entity.domain == "sensor":
            if (
                entity.platform == "dwd_precipitation"
                and entity.translation_key == "precipitation_type_now"
            ):
                candidates[RADAR_ENTITY].append(entity_id)
            elif entity.platform == "moon" and entity.translation_key == "phase":
                candidates[MOON_ENTITY].append(entity_id)
            elif local_sensor_valid(hass, entity_id):
                state = hass.states.get(entity_id)
                device_class = entity.device_class or entity.original_device_class
                if device_class == "temperature" or (
                    state is not None
                    and state.attributes.get("device_class") == "temperature"
                ):
                    candidates[TEMPERATURE_ENTITY].append(entity_id)
    return {key: sorted(ids) for key, ids in candidates.items()}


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
        candidates = _weather_candidates(self.hass)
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
                or any(
                    user_input.get(key) and user_input[key] not in candidates[key]
                    for key in (RADAR_ENTITY, MOON_ENTITY, TEMPERATURE_ENTITY)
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
        # Keep submitted values when validation fails. Suggested values never
        # materialize omitted optional fields on save, so clearing still works.
        values = previous if user_input is None else user_input
        schema: dict[Any, Any] = {
            vol.Required(OPEN_METEO, default=values.get(OPEN_METEO, False)): bool,
            vol.Required(
                OPEN_MODEL, default=values.get(OPEN_MODEL, "best_match")
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(OPEN_MODELS), mode=SelectSelectorMode.DROPDOWN
                )
            ),
            vol.Required(BRIGHT_SKY, default=values.get(BRIGHT_SKY, False)): bool,
            vol.Required(BRIGHT_RADAR, default=values.get(BRIGHT_RADAR, False)): bool,
        }
        for key, ids in candidates.items():
            if not ids:
                # The form description explains how to add the missing source.
                continue
            config = EntitySelectorConfig(
                domain="weather" if key == NATIVE_ENTITIES else "sensor",
                include_entities=ids,
            )
            if key == NATIVE_ENTITIES:
                config["multiple"] = True
                config["reorder"] = True
                field = vol.Optional(
                    key,
                    description={
                        "suggested_value": [
                            entity_id
                            for entity_id in values.get(key, [])
                            if entity_id in ids
                        ]
                    },
                )
            else:
                field = (
                    vol.Optional(key, description={"suggested_value": values[key]})
                    if values.get(key) in ids
                    else vol.Optional(key)
                )
            schema[field] = EntitySelector(config)
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "dwd_precipitation_url": "https://github.com/Hoffmann77/ha-dwd-precipitation"
            },
        )
