"""Binary sensor platform for the Dolphin Boiler integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import BINARY_SENSOR_CONNECTIVITY_SUFFIX
from .coordinator import DolphinConfigEntry, UpdateCoordinator
from .entity import DolphinEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Dolphin binary sensor entities from a config entry."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []

    if coordinator.data:
        entities.extend(
            CloudConnectivity(coordinator=coordinator, device=device)
            for device in coordinator.data
        )

    async_add_entities(entities)


class CloudConnectivity(DolphinEntity, BinarySensorEntity):
    """Diagnostic connectivity binary sensor reflecting Dolphin cloud status."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "cloud_connection"

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = (
            f"{Platform.BINARY_SENSOR}.{device.lower()}_"
            f"{BINARY_SENSOR_CONNECTIVITY_SUFFIX}"
        )

    @property
    def available(self) -> bool:
        """Keep entity available so outages report 'off' instead of 'unavailable'."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True when the latest coordinator update succeeded."""
        return self.coordinator.last_update_success
