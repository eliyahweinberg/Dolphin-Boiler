from __future__ import annotations

import logging

from homeassistant.components.sensor import (
    ENTITY_ID_FORMAT,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .API.models import Device
from .const import (
    DOMAIN,
    ENERGY_METER_ENABLED,
    MANUFACTURER,
    SENSOR_AVAILABLE_SHOWERS_ICON,
    SENSOR_AVAILABLE_SHOWERS_NAME,
    SENSOR_AVAILABLE_SHOWERS_SUFFIX,
    UNIT_SHOWERS,
)
from .coordinator import UpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Dolphin sensor entities from a config entry."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = []

    if coordinator.data:
        for device in coordinator.data:
            is_energy_meter = await coordinator.dolphin.isEnergyMeter(
                coordinator.user, device
            )
            if is_energy_meter == ENERGY_METER_ENABLED:
                entities.append(
                    PowerSensor(hass=hass, coordinator=coordinator, device=device)
                )
            entities.extend(
                [
                    EstimatedTimeSensor(
                        hass=hass, coordinator=coordinator, device=device
                    ),
                    AvailableShowersSensor(
                        hass=hass, coordinator=coordinator, device=device
                    ),
                ]
            )

    async_add_entities(entities)


class _BaseDolphinSensor(CoordinatorEntity[UpdateCoordinator], SensorEntity):
    """Shared base class for Dolphin boiler sensor entities."""

    _entity_suffix: str

    def __init__(
        self, hass: HomeAssistant, coordinator: UpdateCoordinator, device: str
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = device
        self._attr_unique_id = (
            f"{Platform.SENSOR}.{device.lower()}_{self._entity_suffix}"
        )
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT, f"{device}_{self._entity_suffix}", hass=hass
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            manufacturer=MANUFACTURER,
            name=coordinator.get_device_name(device),
        )

    def _get_device(self) -> Device | None:
        """Return the latest coordinator Device payload for this entity."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get(self._device)

    @property
    def available(self) -> bool:
        """Return availability."""
        return super().available and self._get_device() is not None


class PowerSensor(_BaseDolphinSensor):
    """Sensor exposing the Dolphin boiler's electric current."""

    _entity_suffix = "electric_current"
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_name = "Electric current"
    _attr_icon = "mdi:lightning-bolt"

    @property
    def native_value(self) -> float | None:
        """Return the electric current."""
        device = self._get_device()
        return device.energy if device is not None else None


class EstimatedTimeSensor(_BaseDolphinSensor):
    """Sensor exposing the Dolphin boiler's estimated target time."""

    _entity_suffix = "estimated_target_time"
    _attr_name = "Estimated target time"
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


class AvailableShowersSensor(_BaseDolphinSensor):
    """Sensor exposing the estimated number of available hot showers."""

    _entity_suffix = SENSOR_AVAILABLE_SHOWERS_SUFFIX
    _attr_name = SENSOR_AVAILABLE_SHOWERS_NAME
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
