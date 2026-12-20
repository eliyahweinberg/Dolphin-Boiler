"""Binary sensor platform for the Dolphin Boiler integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    BINARY_SENSOR_CONNECTIVITY_SUFFIX,
    BINARY_SENSOR_HA_CLOUD_CONNECTIVITY_SUFFIX,
)
from .coordinator import (
    DolphinConfigEntry,
    UpdateCoordinator,
    build_cloud_device_info,
)
from .entity import DolphinEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Dolphin binary sensor entities from a config entry."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        DolphinCloudConnectivity(coordinator=coordinator, entry=entry)
    ]

    if coordinator.data:
        entities.extend(
            CloudConnectivity(coordinator=coordinator, device=device)
            for device in coordinator.data
        )

    async_add_entities(entities)


class DolphinCloudConnectivity(
    CoordinatorEntity[UpdateCoordinator], BinarySensorEntity
):
    """Entry-level connectivity sensor reflecting HA <-> Dolphin Cloud status."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "ha_cloud_connection"

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        entry: DolphinConfigEntry,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{Platform.BINARY_SENSOR}.{entry.entry_id}_"
            f"{BINARY_SENSOR_HA_CLOUD_CONNECTIVITY_SUFFIX}"
        )
        self._attr_device_info = build_cloud_device_info(entry)

    @property
    def available(self) -> bool:
        """Keep entity available so outages report 'off' instead of 'unavailable'."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True when the latest cloud coordinator update succeeded."""
        return self.coordinator.last_update_success


class CloudConnectivity(DolphinEntity, BinarySensorEntity):
    """Per-boiler diagnostic connectivity binary sensor."""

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
        """Return True when cloud polling succeeded and this boiler is online."""
        device = self._get_device()
        return (
            self.coordinator.last_update_success
            and device is not None
            and device.online
        )
