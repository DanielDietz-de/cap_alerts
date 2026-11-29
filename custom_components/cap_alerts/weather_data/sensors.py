"""Small native sensors for weather-only values and diagnostics."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..weather import device_info
from .coordinator import WeatherCoordinator

METRICS = {
    "radar_rate": ("Radar precipitation rate", "mm/h"),
    "radar_start": ("Radar precipitation start", None),
    "radar_end": ("Radar precipitation end", None),
    "radar_valid_until": ("Radar forecast valid until", None),
    "precipitation_rate": ("Model precipitation rate", "mm/h"),
    "rain_rate": ("Model rain rate", "mm/h"),
    "snowfall_rate": ("Model snowfall rate", "cm/h"),
    "solar_radiation": ("Solar radiation", "W/m²"),
    "moon_phase": ("Moon phase", None),
    "precipitation_type": ("Radar precipitation type", None),
    "agreement": ("Weather agreement", None),
    "sources": ("Weather sources available", None),
}


class WeatherMetric(CoordinatorEntity[WeatherCoordinator], SensorEntity):
    """A stable optional metric, separate from the CAP incident sensor namespace."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: WeatherCoordinator, entry: ConfigEntry, key: str
    ) -> None:
        """Bind one bounded canonical metric or diagnostic to its weather entry."""
        super().__init__(coordinator)
        self.key = key
        self._attr_unique_id = f"{entry.entry_id}_weather_{key}"
        self._attr_device_info = device_info(entry)
        self._attr_name, self._attr_native_unit_of_measurement = METRICS[key]
        if key in {"radar_start", "radar_end", "radar_valid_until"}:
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        if key in {"agreement", "sources"}:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | float | int | datetime | None:
        """Do not convert missing values into an artificial zero."""
        data = self.coordinator.data
        if data is None:
            return None
        if self.key == "sources":
            return len(data.sources)
        if self.key == "agreement":
            return data.agreement
        if self.key == "moon_phase":
            return data.moon_phase
        if self.key == "precipitation_type":
            return data.precipitation_type
        if self.key == "radar_rate":
            return data.radar_rate
        if self.key == "radar_start":
            return data.radar_start
        if self.key == "radar_end":
            return data.radar_end
        if self.key == "radar_valid_until":
            return data.radar_valid_until
        return data.values.get(self.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose compact source status for the diagnostic entity."""
        data = self.coordinator.data
        if self.key == "sources" and data is not None:
            return {
                "available_sources": list(data.sources),
                "missing_sources": list(data.missing),
            }
        return None


def weather_sensors(entry: ConfigEntry) -> list[WeatherMetric]:
    """Create the fixed metric list for a weather entry only."""
    return [WeatherMetric(entry.runtime_data, entry, key) for key in METRICS]
