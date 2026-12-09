from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .API.dolphin import Device, Dolphin, User
from .API.dolphin_native import DolphinNative
from .const import DEFAULT_DEVICE_NAME, DOMAIN, UPDATE_INTERVAL
from .shower_counter import (
    ShowerPortionTable,
    build_shower_portion_table,
    parse_shower_points,
)

_LOGGER: logging.Logger = logging.getLogger(__package__)


class UpdateCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Class to manage fetching Dolphin data from single endpoint."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        dolphin: Dolphin,
        user: User,
        native_api: DolphinNative | None = None,
    ) -> None:
        """Initialize global Dolphin data updater."""
        self.dolphin = dolphin
        self.user: User = user
        self.native_api: DolphinNative | None = native_api
        self.timers_synced: set[str] = set()
        self._shower_tables: dict[str, ShowerPortionTable] = {}
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )

    @property
    def native_api_enabled(self) -> bool:
        """Return whether the optional native mobile API is enabled."""
        return self.native_api is not None

    def get_device_name(self, device: str) -> str:
        """Return the configured nickname for a device, or 'Dolphin'."""
        device_entry = next(
            (i for i in self.user.device if i.get("deviceName") == device), None
        )
        nickname = device_entry.get("nickname") if device_entry else None
        return (
            nickname if isinstance(nickname, str) and nickname
            else DEFAULT_DEVICE_NAME
        )

    def get_shower_portion_table(self, device: str) -> ShowerPortionTable | None:
        """Return the pre-computed shower portion table for a device, if available."""
        return self._shower_tables.get(device)

    def _sync_shower_portion_tables(self, devices: dict[str, Device]) -> None:
        """Keep cached shower portion tables in sync with device payloads."""
        for stale_device in set(self._shower_tables) - set(devices):
            self._shower_tables.pop(stale_device, None)

        for device_name, device in devices.items():
            points = parse_shower_points(device.showerTemperature)
            if not points:
                self._shower_tables.pop(device_name, None)
                continue

            existing = self._shower_tables.get(device_name)
            if existing is not None and existing.source_points == points:
                continue

            table = build_shower_portion_table(points)
            if table is None:
                self._shower_tables.pop(device_name, None)
            else:
                self._shower_tables[device_name] = table

    async def _async_update_device_timers(
        self, device_name: str, device: Device
    ) -> None:
        """Fetch timers for one device and preserve previous timers on failure."""
        if self.native_api is None:
            return

        try:
            timers = await self.native_api.get_timers(device_name)
        except Exception as err:
            _LOGGER.warning(
                "Failed to fetch timers for device %s: %s", device_name, err
            )
            timers = None
        else:
            if timers is None:
                _LOGGER.warning(
                    "Failed to fetch timers for device %s", device_name
                )

        if timers is not None:
            device.timers = {timer.id: timer for timer in timers}
            self.timers_synced.add(device_name)
        elif not device.timers and self.data and device_name in self.data:
            device.timers = dict(self.data[device_name].timers)

    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch data from Dolphin."""
        try:
            devices = await self.dolphin.update(self.user)
        except Exception as err:
            raise UpdateFailed(f"Error communicating with Dolphin API: {err}") from err

        self._sync_shower_portion_tables(devices)

        if self.native_api is not None:
            for device_name, device in devices.items():
                await self._async_update_device_timers(device_name, device)

        return devices
