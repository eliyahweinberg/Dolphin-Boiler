from __future__ import annotations

import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import Platform, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    SENSOR_AVAILABLE_SHOWERS_ICON,
    SENSOR_AVAILABLE_SHOWERS_SUFFIX,
    UNIT_SHOWERS,
)
from .coordinator import DolphinConfigEntry, UpdateCoordinator
from .entity import DolphinEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Dolphin sensor entities from a config entry."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []

    if coordinator.data:
        for device in coordinator.data:
            if coordinator.energy_meters.get(device):
                entities.append(
                    PowerSensor(coordinator=coordinator, device=device)
                )
            entities.extend(
                [
                    EstimatedTimeSensor(
                        coordinator=coordinator,
                        device=device,
                    ),
                    AvailableShowersSensor(
                        coordinator=coordinator,
                        device=device,
                    ),
                ]
            )

    async_add_entities(entities)


class BaseDolphinSensor(DolphinEntity, SensorEntity):
    """Shared base class for Dolphin boiler sensor entities."""

    _entity_suffix: str

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = (
            f"{Platform.SENSOR}.{device.lower()}_{self._entity_suffix}"
        )


class PowerSensor(BaseDolphinSensor):
    """Sensor exposing the Dolphin boiler's electric current."""

    _entity_suffix = "electric_current"
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "electric_current"
    _attr_icon = "mdi:lightning-bolt"

    @property
    def native_value(self) -> float | None:
        """Return the electric current."""
        device = self._get_device()
        return device.energy if device is not None else None


class EstimatedTimeSensor(BaseDolphinSensor):
    """Sensor exposing the Dolphin boiler's estimated target time."""

    _entity_suffix = "estimated_target_time"
    _attr_translation_key = "estimated_target_time"
    _attr_icon = "mdi:timer-sand"

    @property
    def available(self) -> bool:
        """Return availability."""
        device = self._get_device()
        return (
            super().available
            and device is not None
            and device.power
            and device.estimatedTargetTime is not None
        )

    @property
    def native_value(self) -> str | None:
        """Return the estimated target time."""
        device = self._get_device()
        return device.estimatedTargetTime if device is not None else None


class AvailableShowersSensor(BaseDolphinSensor):
    """Sensor exposing the estimated number of available hot showers."""

    _entity_suffix = SENSOR_AVAILABLE_SHOWERS_SUFFIX
    _attr_translation_key = "available_showers"
    _attr_icon = SENSOR_AVAILABLE_SHOWERS_ICON
    _attr_native_unit_of_measurement = UNIT_SHOWERS
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def available(self) -> bool:
        """Return availability."""
        device = self._get_device()
        return (
            super().available
            and device is not None
            and device.temperature is not None
            and self.coordinator.get_shower_portion_table(self._device) is not None
        )

    @property
    def native_value(self) -> int | float | None:
        """Return the estimated number of available showers."""
        if not super().available:
            return None
        device = self._get_device()
        table = self.coordinator.get_shower_portion_table(self._device)
        if device is None or device.temperature is None or table is None:
            return None
        return table.get_showers(device.temperature)
