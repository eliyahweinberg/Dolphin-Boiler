from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .API.dolphin import (
    Device,
    Dolphin,
    DolphinAuthError,
    DolphinError,
    DolphinLoginError,
    DolphinResponseError,
    User,
)
from .API.dolphin_native import DolphinNative, DolphinNativeAuthError
from .API.models import parse_bool_flag
from .const import (
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_PASSWORD,
    CONF_USERNAME,
    DEFAULT_DEVICE_NAME,
    DOMAIN,
    DROP_SWITCH_COUNT,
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
        self._synced_schedule_modes: dict[str, bool] = {}
        self.cloud_device_id: str | None = None
        self._shower_tables: dict[str, ShowerPortionTable] = {}
        self._active_drops: dict[str, tuple[int, float]] = {}
        self._device_nicknames: dict[str, str] = {}
        self._login_lock = asyncio.Lock()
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

    async def _async_login_unlocked(self) -> User:
        """Log in and record nicknames; caller must hold _login_lock."""
        username, password = extract_entry_credentials(self.config_entry)
        self.user = await self.dolphin.login(username, password)
        self._record_nicknames(self.user)
        return self.user

    async def async_ensure_user(self) -> User:
        """Return the authenticated Dolphin user, logging in if needed."""
        if self.user is None:
            async with self._login_lock:
                if self.user is None:
                    return await self._async_login_unlocked()
        return self.user

    async def _async_call[T](
        self,
        method: Callable[..., Awaitable[T]],
        *args: Any,
    ) -> T:
        """Call a Dolphin API method, re-logging in once if the API key is rejected."""
        user = await self.async_ensure_user()
        key = user.api
        try:
            return await method(user, *args)
        except DolphinLoginError:
            raise
        except DolphinAuthError:
            async with self._login_lock:
                if self.user is None or self.user.api == key:
                    refreshed_user = await self._async_login_unlocked()
                else:
                    refreshed_user = self.user
            return await method(refreshed_user, *args)

    def handle_native_auth_error(self, err: DolphinNativeAuthError) -> None:
        """Clear outage state and trigger reauth after native API auth failure."""
        _LOGGER.warning("Dolphin native API rejected credentials: %s", err)
        self._outage_tracker.mark_up(self.config_entry.entry_id)
        self.config_entry.async_start_reauth(self.hass)

    async def async_send(
        self,
        method: Callable[..., Awaitable[None]],
        *args: Any,
    ) -> None:
        """Send a boiler command, retrying once on a rejected API key."""
        try:
            await self._async_call(method, *args)
        except DolphinLoginError as err:
            self.user = None
            self._outage_tracker.mark_up(self.config_entry.entry_id)
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except DolphinError as err:
            await self.async_request_refresh()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    def check_sabbath_mode(self, device: str) -> None:
        """Raise ServiceValidationError if the device is in Sabbath mode."""
        if self.data and device in self.data and self.data[device].shabbat:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="sabbath_mode",
            )

    async def async_stop_heating(self, device: str) -> bool:
        """Turn off manual heating and fixed temperature if active."""
        device_data = self.data.get(device) if self.data else None
        if device_data is None:
            return False

        changed = False
        try:
            if device_data.power:
                await self.async_send(self.dolphin.turnOffManually, device)
                device_data.power = False
                self._active_drops.pop(device, None)
                changed = True
            if device_data.fixedTemperature:
                await self.async_send(self.dolphin.turnOffFixedTemperature, device)
                device_data.fixedTemperature = False
                changed = True
        finally:
            if changed:
                self.async_update_listeners()
        return changed

    async def async_fetch_energy_meters(self) -> None:
        """Fetch and cache whether each device has an energy meter enabled."""
        ent_reg = er.async_get(self.hass)
        for device in self.data or {}:
            if (
                ent_reg.async_get_entity_id(
                    Platform.SENSOR,
                    DOMAIN,
                    f"{Platform.SENSOR}.{device.lower()}_electric_current",
                )
                is not None
            ):
                self.energy_meters[device] = True
                continue
            try:
                self.energy_meters[device] = (
                    await self._async_call(self.dolphin.isEnergyMeter, device)
                    == ENERGY_METER_ENABLED
                )
            except DolphinResponseError as err:
                _LOGGER.warning(
                    "Could not check energy meter for %s: %s",
                    device,
                    err,
                )
                self.energy_meters[device] = False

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
        """Keep active drop selections aligned with device state after polling."""
        for stale_device in set(self._active_drops) - set(devices):
            self._active_drops.pop(stale_device, None)

        for device_name, device in devices.items():
            if not device.online:
                continue
            if not device.power or device.fixedTemperature or device.shabbat:
                self._active_drops.pop(device_name, None)
                continue
            target = device.targetTemperature
            if (
                device_name in self._active_drops
                and self._active_drops[device_name][1] == target
            ):
                continue
            self._active_drops.pop(device_name, None)
            if target is not None:
                for idx in range(1, DROP_SWITCH_COUNT + 1):
                    if device.shower_temperature(idx) == target:
                        self._active_drops[device_name] = (idx, target)
                        break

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
            self._outage_tracker.mark_up(self.config_entry.entry_id)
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
            previous_mode = self._synced_schedule_modes.get(device_name)
            new_mode = parse_bool_flag(
                settings[SETTING_KEY_FIXED_TEMPERATURE_ENABLED]
            )
            device.is_fixed_temperature_enabled = new_mode
            if previous_mode is not None and new_mode != previous_mode:
                self.timers_synced.discard(device_name)
            self._synced_schedule_modes[device_name] = new_mode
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
            self._outage_tracker.mark_up(self.config_entry.entry_id)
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

    async def async_refresh_device_schedules(self, device_name: str) -> None:
        """Refresh coordinator data, and native schedules even if boiler is offline."""
        await self.async_refresh()
        if (
            self.native_api is None
            or not self.data
            or (device := self.data.get(device_name)) is None
            or (self.last_update_success and device.online)
        ):
            return
        try:
            await self._async_update_device_settings(device_name, device)
            await self._async_update_device_timers(device_name, device)
        except ConfigEntryAuthFailed:
            self.config_entry.async_start_reauth(self.hass)
            raise
        self.async_update_listeners()

    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch data from Dolphin."""
        try:
            devices = await self._async_call(self.dolphin.update)
        except ConfigEntryError:
            raise
        except DolphinLoginError as err:
            self.user = None
            self._outage_tracker.mark_up(self.config_entry.entry_id)
            raise ConfigEntryAuthFailed(str(err)) from err
        except DolphinError as err:
            self._outage_tracker.mark_down(
                self.config_entry.entry_id,
                err,
                title=self.config_entry.title,
            )
            raise UpdateFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(f"Error communicating with Dolphin API: {err}") from err

        if self.data is not None:
            self._outage_tracker.mark_up(self.config_entry.entry_id)
        self._sync_shower_portion_tables(devices)
        self._sync_active_drops(devices)

        if self.native_api is not None:
            for device_name, device in devices.items():
                if not device.online:
                    continue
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
    return username.strip(), password


def build_device_info(coordinator: UpdateCoordinator, device: str) -> DeviceInfo:
    """Build Home Assistant DeviceInfo for a Dolphin boiler device."""
    info = DeviceInfo(
        identifiers={(DOMAIN, device)},
        manufacturer=MANUFACTURER,
        name=coordinator.get_device_name(device),
    )
    if coordinator.cloud_device_id is not None:
        info["via_device_id"] = coordinator.cloud_device_id
    return info


def build_cloud_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Build Home Assistant DeviceInfo for the account-level Dolphin Cloud hub."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        entry_type=DeviceEntryType.SERVICE,
        manufacturer=MANUFACTURER,
        name=f"Dolphin ({entry.title})" if entry.title else DEFAULT_DEVICE_NAME,
    )
