from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .API.dolphin import Device, Dolphin, User
from .API.dolphin_native import DolphinNative
from .API.models import parse_bool_flag
from .const import (
    CONF_ENABLE_SCHEDULE_LABEL,
    DEFAULT_DEVICE_NAME,
    DOMAIN,
    MANUFACTURER,
    UPDATE_INTERVAL,
)
from .schedules import get_schedule_handler, resolve_schedule_label_name
from .shower_counter import (
    ShowerPortionTable,
    build_shower_portion_table,
    parse_shower_points,
)

_LOGGER: logging.Logger = logging.getLogger(__package__)

SETTING_KEY_FIXED_TEMPERATURE_ENABLED = "isFixedTemperatureEnabled"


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
        self.settings_synced: set[str] = set()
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

    @property
    def schedule_label_enabled(self) -> bool:
        """Return whether automatic HA schedule label assignment is enabled."""
        return (
            self.native_api_enabled
            and self.config_entry is not None
            and bool(self.config_entry.options.get(CONF_ENABLE_SCHEDULE_LABEL, False))
        )

    @property
    def schedule_label_name(self) -> str:
        """Return the configured HA label name for schedule switches."""
        return resolve_schedule_label_name(
            self.config_entry.options if self.config_entry is not None else None
        )

    def get_device_name(self, device: str) -> str:
        """Return the configured nickname for a device, or 'Dolphin'."""
        device_entry = next(
            (i for i in self.user.device if i.get("deviceName") == device),
            None,
        )
        nickname = device_entry.get("nickname") if device_entry else None
        return (
            nickname
            if isinstance(nickname, str) and nickname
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

    async def _async_update_device_settings(
        self,
        device_name: str,
        device: Device,
    ) -> None:
        """Fetch device settings and preserve previous mode on failure."""
        if self.native_api is None:
            return

        try:
            settings = await self.native_api.get_settings(device_name)
        except Exception as err:
            _LOGGER.warning(
                "Failed to fetch settings for device %s: %s",
                device_name,
                err,
            )
            settings = None
        else:
            if (
                not isinstance(settings, dict)
                or SETTING_KEY_FIXED_TEMPERATURE_ENABLED not in settings
            ):
                _LOGGER.warning(
                    "Failed to fetch settings for device %s",
                    device_name,
                )

        if (
            isinstance(settings, dict)
            and SETTING_KEY_FIXED_TEMPERATURE_ENABLED in settings
        ):
            device.is_fixed_temperature_enabled = parse_bool_flag(
                settings[SETTING_KEY_FIXED_TEMPERATURE_ENABLED]
            )
            self.settings_synced.add(device_name)
        elif self.data and device_name in self.data:
            device.is_fixed_temperature_enabled = self.data[
                device_name
            ].is_fixed_temperature_enabled

    def _preserve_previous_timers(self, device_name: str, device: Device) -> None:
        """Preserve previously synced timers when settings or timers fail to update."""
        if self.data and device_name in self.data:
            previous = self.data[device_name]
            if not device.timers:
                device.timers = dict(previous.timers)
            if not device.fixed_timers:
                device.fixed_timers = dict(previous.fixed_timers)

    async def _async_update_device_timers(
        self,
        device_name: str,
        device: Device,
    ) -> None:
        """Fetch active-mode timers for one device, preserving state on failure."""
        if self.native_api is None:
            return
        if device_name not in self.settings_synced:
            self._preserve_previous_timers(device_name, device)
            return

        handler = get_schedule_handler(device.is_fixed_temperature_enabled)
        try:
            fetched: list[Any] | None = await handler.async_fetch(
                self.native_api,
                device_name,
            )
        except Exception as err:
            _LOGGER.warning(
                "Failed to fetch timers for device %s: %s",
                device_name,
                err,
            )
            fetched = None
        else:
            if fetched is None:
                _LOGGER.warning(
                    "Failed to fetch timers for device %s",
                    device_name,
                )

        if fetched is not None:
            by_id = {timer.id: timer for timer in fetched}
            handler.set_timers(device, by_id)
            self.timers_synced.add(device_name)
        else:
            self._preserve_previous_timers(device_name, device)

    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch data from Dolphin."""
        try:
            devices = await self.dolphin.update(self.user)
        except Exception as err:
            raise UpdateFailed(f"Error communicating with Dolphin API: {err}") from err

        self._sync_shower_portion_tables(devices)

        if self.native_api is not None:
            for device_name, device in devices.items():
                await self._async_update_device_settings(device_name, device)
                await self._async_update_device_timers(device_name, device)

        return devices


def build_device_info(coordinator: UpdateCoordinator, device: str) -> DeviceInfo:
    """Build Home Assistant DeviceInfo for a Dolphin boiler device."""
    return DeviceInfo(
        identifiers={(DOMAIN, device)},
        manufacturer=MANUFACTURER,
        name=coordinator.get_device_name(device),
    )
