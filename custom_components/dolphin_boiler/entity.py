"""Shared base entity for the Dolphin Boiler integration."""

from __future__ import annotations

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .API.models import Device
from .coordinator import UpdateCoordinator, build_device_info


class DolphinEntity(CoordinatorEntity[UpdateCoordinator]):
    """Base class for Dolphin Boiler coordinator-backed entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UpdateCoordinator, device: str) -> None:
        """Initialize shared device identity and DeviceInfo."""
        super().__init__(coordinator)
        self._device = device
        self._attr_device_info = build_device_info(coordinator, device)

    @property
    def available(self) -> bool:
        """Return True when the coordinator is healthy and the device is online."""
        device = self._get_device()
        return super().available and device is not None and device.online

    def _get_device(self) -> Device | None:
        """Return the latest coordinator Device payload for this entity."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get(self._device)
