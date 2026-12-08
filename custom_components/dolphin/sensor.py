import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, ENERGY_METER_ENABLED, MANUFACTURER
from .coordinator import UpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[PowerSensor] = []

    if coordinator.data:
        for device in coordinator.data:
            is_energy_meter = await coordinator.dolphin.isEnergyMeter(
                coordinator.user, device
            )
            if is_energy_meter == ENERGY_METER_ENABLED:
                entities.append(
                    PowerSensor(hass=hass, coordinator=coordinator, device=device)
                )

    async_add_entities(entities)


class PowerSensor(CoordinatorEntity[UpdateCoordinator], SensorEntity):
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_name = "Electric current"
    _attr_icon = "mdi:lightning-bolt"

    def __init__(
        self, hass: HomeAssistant, coordinator: UpdateCoordinator, device: str
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = device
        self._attr_unique_id = f"sensor.{device.lower()}_electric_current"
        self.entity_id = async_generate_entity_id(
            "sensor.{}", f"{device}_electric_current", hass=hass
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            manufacturer=MANUFACTURER,
            name=coordinator.get_device_name(device),
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.data is not None
            and self._device in self.coordinator.data
        )

    @property
    def native_value(self) -> float | None:
        """Return the electric current."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return self.coordinator.data[self._device].energy
