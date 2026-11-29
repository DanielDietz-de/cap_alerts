"""Native Home Assistant weather entity for the optional weather fusion entry."""

from __future__ import annotations

from typing import Any, cast

from homeassistant.components.weather import (
    Forecast,
    WeatherEntity,
)
from homeassistant.components.weather.const import WeatherEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfLength,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .weather_data.coordinator import WeatherCoordinator
from .weather_data.model import Sample


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Expose the single fused weather entity, without creating any alert sensors."""
    async_add_entities([CAPWeather(entry.runtime_data, entry)])


def device_info(entry: ConfigEntry) -> DeviceInfo:
    """Give weather entities a separate device, preserving the existing alert devices."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="CAP",
        model="Weather fusion",
    )


def forecast_row(row: Sample) -> Forecast:
    """Serialize a canonical hour using HA native-unit forecast fields."""
    values = row.values
    result: dict[str, Any] = {"datetime": row.time.isoformat()}
    if row.condition is not None:
        result["condition"] = row.condition
    for name in (
        "temperature",
        "apparent_temperature",
        "dew_point",
        "pressure",
        "wind_speed",
        "wind_gust_speed",
        "precipitation",
    ):
        if name in values:
            result["native_" + name] = values[name]
    for name in (
        "humidity",
        "wind_bearing",
        "cloud_coverage",
        "uv_index",
        "precipitation_probability",
    ):
        if name in values:
            result[name] = values[name]
    return cast(Forecast, result)


class CAPWeather(CoordinatorEntity[WeatherCoordinator], WeatherEntity):
    """Native weather service, with forecast subscriptions and explicit data quality."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_native_visibility_unit = UnitOfLength.KILOMETERS
    _attr_native_precipitation_unit = UnitOfLength.MILLIMETERS
    _attr_supported_features = (
        WeatherEntityFeature.FORECAST_HOURLY | WeatherEntityFeature.FORECAST_DAILY
    )
    _unrecorded_attributes = frozenset(
        {
            "weather_sources",
            "weather_missing_sources",
            "weather_provenance",
            "weather_spread",
            "weather_source_times",
        }
    )

    def __init__(self, coordinator: WeatherCoordinator, entry: ConfigEntry) -> None:
        """Assign a stable entry-bound unique ID and a native weather device."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_weather"
        self._attr_device_info = device_info(entry)

    @property
    def available(self) -> bool:
        """Never display unknown data as a confirmed weather condition."""
        return (
            super().available
            and self.coordinator.data is not None
            and self.coordinator.data.condition is not None
        )

    @property
    def condition(self) -> str | None:
        """Return the fused condition, not any CAP alert state."""
        return self.coordinator.data.condition

    @property
    def native_temperature(self) -> float | None:
        """Return air temperature in Celsius."""
        return self.coordinator.data.values.get("temperature")

    @property
    def native_apparent_temperature(self) -> float | None:
        """Return apparent temperature in Celsius."""
        return self.coordinator.data.values.get("apparent_temperature")

    @property
    def native_dew_point(self) -> float | None:
        """Return dew point in Celsius."""
        return self.coordinator.data.values.get("dew_point")

    @property
    def humidity(self) -> float | None:
        """Return relative humidity in percent."""
        return self.coordinator.data.values.get("humidity")

    @property
    def native_pressure(self) -> float | None:
        """Return sea-level pressure in hPa."""
        return self.coordinator.data.values.get("pressure")

    @property
    def native_wind_speed(self) -> float | None:
        """Return wind speed in kilometers per hour."""
        return self.coordinator.data.values.get("wind_speed")

    @property
    def native_wind_gust_speed(self) -> float | None:
        """Return gust speed in kilometers per hour."""
        return self.coordinator.data.values.get("wind_gust_speed")

    @property
    def wind_bearing(self) -> float | None:
        """Return meteorological wind bearing, not the direction of travel."""
        return self.coordinator.data.values.get("wind_bearing")

    @property
    def cloud_coverage(self) -> int | None:
        """Return cloud coverage rounded to a native percentage."""
        value = self.coordinator.data.values.get("cloud_coverage")
        return None if value is None else round(value)

    @property
    def native_visibility(self) -> float | None:
        """Return visibility in kilometers."""
        return self.coordinator.data.values.get("visibility")

    @property
    def uv_index(self) -> float | None:
        """Return the UV index when a provider supplies it."""
        return self.coordinator.data.values.get("uv_index")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose provenance and optional scene details without coordinates or raw data."""
        data = self.coordinator.data
        return {
            "weather_schema": 1,
            "weather_sources": list(data.sources),
            "weather_missing_sources": list(data.missing),
            "weather_provenance": data.provenance,
            "weather_spread": data.spread,
            "weather_agreement": data.agreement,
            "weather_source_times": data.source_times,
            "weather_updated_at": data.observed_at.isoformat()
            if data.observed_at
            else None,
            "radar_precipitation_rate": data.radar_rate,
            "radar_observed_at": data.radar_observed_at.isoformat()
            if data.radar_observed_at
            else None,
            "radar_nowcast_start": data.radar_start.isoformat()
            if data.radar_start
            else None,
            "radar_nowcast_end": data.radar_end.isoformat() if data.radar_end else None,
            "radar_valid_until": data.radar_valid_until.isoformat()
            if data.radar_valid_until
            else None,
            "moon_phase": data.moon_phase,
            "precipitation_type": data.precipitation_type,
            "precipitation_rate": data.values.get("precipitation_rate"),
            "rain_rate": data.values.get("rain_rate"),
            "snowfall_rate": data.values.get("snowfall_rate"),
            "solar_radiation": data.values.get("solar_radiation"),
            "precipitation_rate_unit": "mm/h",
            "snowfall_rate_unit": "cm/h",
            "attribution": "Weather data: Open-Meteo (CC BY 4.0), DWD via Bright Sky, and selected native providers",
        }

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        """Return only the current snapshot's bounded, time-aligned hourly forecast."""
        return [forecast_row(row) for row in self.coordinator.data.hourly] or None

    async def async_forecast_daily(self) -> list[Forecast] | None:
        """Return the first source with complete daily forecast rows, if any."""
        result = []
        for row in self.coordinator.data.daily:
            values = dict(row)
            for name in (
                "temperature",
                "templow",
                "apparent_temperature",
                "dew_point",
                "pressure",
                "wind_speed",
                "wind_gust_speed",
                "precipitation",
            ):
                if name in values:
                    values["native_" + name] = values.pop(name)
            result.append(cast(Forecast, values))
        return result or None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Refresh entity and native forecast subscribers using the existing HA lifecycle."""
        super()._handle_coordinator_update()
        self.hass.async_create_task(self.async_update_listeners(("hourly", "daily")))
