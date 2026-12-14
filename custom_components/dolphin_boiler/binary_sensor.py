"""Binary sensor platform for the Dolphin Boiler integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    ENTITY_ID_FORMAT,
    BinarySensorEntity,
)
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    BINARY_SENSOR_CONNECTIVITY_NAME,
    BINARY_SENSOR_CONNECTIVITY_SUFFIX,
    DOMAIN,
)
from .coordinator import UpdateCoordinator, build_device_info

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Dolphin binary sensor entities from a config entry."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = []

    if coordinator.data:
        entities.extend(
            CloudConnectivity(hass=hass, coordinator=coordinator, device=device)
            for device in coordinator.data
        )

    async_add_entities(entities)


class CloudConnectivity(CoordinatorEntity[UpdateCoordinator], BinarySensorEntity):
    """Diagnostic connectivity binary sensor reflecting Dolphin cloud status."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = BINARY_SENSOR_CONNECTIVITY_NAME

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = (
            f"{Platform.BINARY_SENSOR}.{device.lower()}_"
            f"{BINARY_SENSOR_CONNECTIVITY_SUFFIX}"
        )
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{device}_{BINARY_SENSOR_CONNECTIVITY_SUFFIX}",
            hass=hass,
        )
        self._attr_device_info = build_device_info(coordinator, device)

    @property
    def available(self) -> bool:
        """Keep entity available so outages report 'off' instead of 'unavailable'."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True when the latest coordinator update succeeded."""
        return self.coordinator.last_update_success
