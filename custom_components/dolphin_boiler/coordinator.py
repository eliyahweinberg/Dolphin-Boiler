from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .API.dolphin import Device, Dolphin, DolphinAuthError, DolphinError, User
from .API.dolphin_native import DolphinNative, DolphinNativeAuthError
from .API.models import parse_bool_flag
from .const import (
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_PASSWORD,
    CONF_USERNAME,
    DEFAULT_DEVICE_NAME,
    DOMAIN,
    ENERGY_METER_ENABLED,
    MANUFACTURER,
    UPDATE_INTERVAL,
)
from .outage import get_outage_tracker
from .schedules import get_schedule_handler, resolve_schedule_label_name
from .shower_counter import (
    ShowerPortionTable,
    build_shower_portion_table,
    parse_shower_points,
)

_LOGGER: logging.Logger = logging.getLogger(__package__)

SETTING_KEY_FIXED_TEMPERATURE_ENABLED = "isFixedTemperatureEnabled"


type DolphinConfigEntry = ConfigEntry[UpdateCoordinator]


class UpdateCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Class to manage fetching Dolphin data from single endpoint."""

    config_entry: DolphinConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DolphinConfigEntry,
        dolphin: Dolphin,
        user: User | None = None,
        native_api: DolphinNative | None = None,
    ) -> None:
        """Initialize global Dolphin data updater."""
        self.dolphin = dolphin
        self.user: User | None = user
        self.native_api: DolphinNative | None = native_api
        self.energy_meters: dict[str, bool] = {}
        self.timers_synced: set[str] = set()
        self.settings_synced: set[str] = set()
        self._shower_tables: dict[str, ShowerPortionTable] = {}
        self._active_drops: dict[str, tuple[int, float]] = {}
        self._device_nicknames: dict[str, str] = {}
        self._outage_tracker = get_outage_tracker(hass)
        if user is not None:
            self._record_nicknames(user)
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
        return self.native_api_enabled and bool(
            self.config_entry.options.get(CONF_ENABLE_SCHEDULE_LABEL, False)
        )

    @property
    def schedule_label_name(self) -> str:
        """Return the configured HA label name for schedule switches."""
        return resolve_schedule_label_name(self.config_entry.options)

    def _record_nicknames(self, user: User) -> None:
        """Cache valid device nicknames from the user's device list."""
        for device_entry in user.device:
            device_name = device_entry.get("deviceName")
            if not isinstance(device_name, str):
                continue
            nickname = device_entry.get("nickname")
            if isinstance(nickname, str) and nickname:
                self._device_nicknames[device_name] = nickname
            else:
                self._device_nicknames.pop(device_name, None)

    def get_device_name(self, device: str) -> str:
        """Return the configured nickname for a device, or 'Dolphin'."""
        if self.user is not None:
            self._record_nicknames(self.user)
        return self._device_nicknames.get(device, DEFAULT_DEVICE_NAME)

    async def async_ensure_user(self) -> User:
        """Return the authenticated Dolphin user, logging in if needed."""
        if self.user is None:
            username, password = extract_entry_credentials(self.config_entry)
            self.user = await self.dolphin.login(username, password)
            self._record_nicknames(self.user)
        return self.user

    async def async_fetch_energy_meters(self) -> None:
        """Fetch and cache whether each device has an energy meter enabled."""
        user = await self.async_ensure_user()
        for device in self.data or {}:
            self.energy_meters[device] = (
                await self.dolphin.isEnergyMeter(user, device)
                == ENERGY_METER_ENABLED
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

    def get_active_drop(self, device: str) -> int | None:
        """Return the active drop index for a device, if one is set."""
        active = self._active_drops.get(device)
        return active[0] if active is not None else None

    def set_active_drop(
        self,
        device: str,
        drop_index: int,
        target_temperature: float,
    ) -> None:
        """Record the active drop index and target temperature for a device."""
        self._active_drops[device] = (drop_index, target_temperature)
        self.async_update_listeners()

    def clear_active_drop(self, device: str) -> None:
        """Clear the active drop state for a device and notify listeners if changed."""
        if self._active_drops.pop(device, None) is not None:
            self.async_update_listeners()

    def _sync_active_drops(self, devices: dict[str, Device]) -> None:
        """Clear stale or overridden active drop selections after polling."""
        for stale_device in set(self._active_drops) - set(devices):
            self._active_drops.pop(stale_device, None)

        for device_name, (_drop_index, drop_temp) in list(self._active_drops.items()):
            device = devices[device_name]
            if (
                not device.power
                or device.shabbat
                or device.fixedTemperature
                or (
                    device.targetTemperature is not None
                    and device.targetTemperature != drop_temp
                )
            ):
                self._active_drops.pop(device_name, None)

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
        except DolphinNativeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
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
        except DolphinNativeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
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
            user = await self.async_ensure_user()
            devices = await self.dolphin.update(user)
        except ConfigEntryError:
            raise
        except DolphinAuthError as err:
            self.user = None
            raise ConfigEntryAuthFailed(str(err)) from err
        except DolphinError as err:
            self.user = None
            self._outage_tracker.mark_down(self.config_entry.entry_id, err)
            raise UpdateFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(f"Error communicating with Dolphin API: {err}") from err

        if self.data is not None:
            self._outage_tracker.mark_up(self.config_entry.entry_id)
        self._sync_shower_portion_tables(devices)
        self._sync_active_drops(devices)

        if self.native_api is not None:
            for device_name, device in devices.items():
                await self._async_update_device_settings(device_name, device)
                await self._async_update_device_timers(device_name, device)

        return devices


def extract_entry_credentials(entry: ConfigEntry) -> tuple[str, str]:
    """Validate and return (username, password) from a config entry."""
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    if (
        not isinstance(username, str)
        or not username.strip()
        or not isinstance(password, str)
        or not password
    ):
        raise ConfigEntryError(
            "Config entry has no credentials; "
            "delete it and add the Dolphin integration again"
        )
    return username, password


def build_device_info(coordinator: UpdateCoordinator, device: str) -> DeviceInfo:
    """Build Home Assistant DeviceInfo for a Dolphin boiler device."""
    return DeviceInfo(
        identifiers={(DOMAIN, device)},
        manufacturer=MANUFACTURER,
        name=coordinator.get_device_name(device),
    )
