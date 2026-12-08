"""Dolphin integration."""

import logging
import re
from collections.abc import Mapping
from datetime import time as dt_time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .API.dolphin import Dolphin, User
from .API.dolphin_native import DolphinNative
from .config_flow import is_native_api_enabled
from .const import (
    API_AUTH_FAILED,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_TIME,
    ATTR_TIMER_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    DROP_SWITCH_COUNT,
    MAX_TEMP,
    PLATFORMS,
    SERVICE_DELETE_TIMER,
    SERVICE_EDIT_TIMER,
    SERVICE_SET_TIMER,
    TIMER_UNIQUE_ID_MARKER,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator

_LOGGER = logging.getLogger(__name__)
_TIME_PATTERN = re.compile(r"^(?:\d|[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")
_VALID_DAYS_BY_LOWER = {day.lower(): day for day in VALID_TIMER_DAYS}
_NON_TIMER_SWITCH_SUFFIXES = (
    "_sabbath_mode",
    "_fixed_temperature",
    *(f"_drop{i}" for i in range(1, DROP_SWITCH_COUNT + 1)),
)
_TIMER_SERVICES = (
    SERVICE_SET_TIMER,
    SERVICE_EDIT_TIMER,
    SERVICE_DELETE_TIMER,
)


def _resolve_native_device(
    hass: HomeAssistant, raw_device_name: Any
) -> tuple[UpdateCoordinator, DolphinNative, str]:
    """Resolve target coordinator, native API client, and device_name."""
    available_devices: list[tuple[UpdateCoordinator, str]] = [
        (coordinator, dev_name)
        for coordinator in hass.data.get(DOMAIN, {}).values()
        if isinstance(coordinator, UpdateCoordinator) and coordinator.data
        for dev_name in coordinator.data
    ]

    if raw_device_name is not None:
        if not isinstance(raw_device_name, str) or not raw_device_name.strip():
            raise ServiceValidationError("Invalid Dolphin device_name")
        target_name = raw_device_name.strip()
        match = next(
            (
                (coord, dev)
                for coord, dev in available_devices
                if dev == target_name
            ),
            None,
        )
        if match is None:
            raise ServiceValidationError(f"Dolphin device '{target_name}' not found")
        coordinator, device_name = match
    else:
        if not available_devices:
            raise ServiceValidationError("No Dolphin devices are available")
        if len(available_devices) > 1:
            raise ServiceValidationError(
                "Multiple Dolphin devices found; specify device_name"
            )
        coordinator, device_name = available_devices[0]

    if coordinator.native_api is None:
        raise ServiceValidationError(
            "Native API is not enabled for this Dolphin device"
        )

    return coordinator, coordinator.native_api, device_name


def _validate_time(raw_time: Any) -> str:
    """Validate and normalize HH:MM or HH:MM:SS time input."""
    if isinstance(raw_time, dt_time):
        return raw_time.strftime("%H:%M:%S")
    if not isinstance(raw_time, str):
        raise ServiceValidationError(
            "Invalid time format; expected HH:MM or HH:MM:SS"
        )
    cleaned = raw_time.strip()
    if not _TIME_PATTERN.fullmatch(cleaned):
        raise ServiceValidationError(
            f"Invalid time '{raw_time}'; expected HH:MM or HH:MM:SS"
        )
    hour, rest = cleaned.split(":", 1)
    return f"{hour.zfill(2)}:{rest}"


def _validate_timer_id(raw_timer_id: Any) -> str:
    """Validate non-empty timer identifier."""
    if isinstance(raw_timer_id, bool) or not isinstance(raw_timer_id, str | int):
        raise ServiceValidationError("timer_id must be a non-empty string")
    timer_id = str(raw_timer_id).strip()
    if not timer_id:
        raise ServiceValidationError("timer_id must not be empty")
    return timer_id


def _validate_timer_owned(
    coordinator: UpdateCoordinator, device_name: str, timer_id: str
) -> None:
    """Validate that timer_id exists on device_name when timers are synced."""
    if (
        device_name in coordinator.timers_synced
        and coordinator.data
        and device_name in coordinator.data
        and timer_id not in coordinator.data[device_name].timers
    ):
        raise ServiceValidationError(
            f"Timer {timer_id} not found for device {device_name}"
        )


def _validate_timer_payload(
    data: Mapping[str, Any],
) -> tuple[str, list[str], bool, int]:
    """Validate timer fields shared between set_timer and edit_timer."""
    time_str = _validate_time(data.get(ATTR_TIME))

    raw_days = data.get(ATTR_DAYS)
    if raw_days is None:
        raw_day_items: list[Any] = []
    elif isinstance(raw_days, str):
        raw_day_items = [
            part.strip() for part in raw_days.split(",") if part.strip()
        ]
    elif isinstance(raw_days, list):
        raw_day_items = raw_days
    else:
        raise ServiceValidationError(
            "days must be a list or comma-separated string of weekday abbreviations"
        )

    days: list[str] = []
    for day in raw_day_items:
        if not isinstance(day, str):
            raise ServiceValidationError(
                f"Invalid day '{day}'; expected values from {VALID_TIMER_DAYS}"
            )
        normalized_day = _VALID_DAYS_BY_LOWER.get(day.strip().lower())
        if normalized_day is None:
            raise ServiceValidationError(
                f"Invalid day '{day}'; expected values from {VALID_TIMER_DAYS}"
            )
        if normalized_day not in days:
            days.append(normalized_day)

    raw_is_once = data.get(ATTR_IS_ONCE)
    is_once = False if raw_is_once is None else raw_is_once
    if not isinstance(is_once, bool):
        raise ServiceValidationError("is_once must be a boolean")

    if not is_once and not days:
        raise ServiceValidationError(
            "Specify at least one day or set is_once to true"
        )

    raw_quantity = data.get(ATTR_QUANTITY)
    if isinstance(raw_quantity, float) and raw_quantity.is_integer():
        quantity: Any = int(raw_quantity)
    else:
        quantity = raw_quantity

    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or not 1 <= quantity <= MAX_TEMP
    ):
        raise ServiceValidationError(
            f"quantity must be an integer between 1 and {MAX_TEMP}"
        )

    return time_str, days, is_once, quantity


def _async_register_services(hass: HomeAssistant) -> None:
    """Register Dolphin domain timer services if not already registered."""

    async def _handle_set_timer(call: ServiceCall) -> None:
        coordinator, native_api, device_name = _resolve_native_device(
            hass, call.data.get(ATTR_DEVICE_NAME)
        )
        time_str, days, is_once, quantity = _validate_timer_payload(call.data)
        if not await native_api.set_timer(
            device_name, time_str, days, is_once, quantity
        ):
            raise HomeAssistantError(
                f"Failed to set timer for device '{device_name}'"
            )
        await coordinator.async_refresh()

    async def _handle_edit_timer(call: ServiceCall) -> None:
        coordinator, native_api, device_name = _resolve_native_device(
            hass, call.data.get(ATTR_DEVICE_NAME)
        )
        timer_id = _validate_timer_id(call.data.get(ATTR_TIMER_ID))
        _validate_timer_owned(coordinator, device_name, timer_id)
        time_str, days, is_once, quantity = _validate_timer_payload(call.data)
        if not await native_api.edit_timer(
            timer_id, device_name, time_str, days, is_once, quantity
        ):
            raise HomeAssistantError(
                f"Failed to edit timer '{timer_id}' for device '{device_name}'"
            )
        await coordinator.async_refresh()

    async def _handle_delete_timer(call: ServiceCall) -> None:
        coordinator, native_api, device_name = _resolve_native_device(
            hass, call.data.get(ATTR_DEVICE_NAME)
        )
        timer_id = _validate_timer_id(call.data.get(ATTR_TIMER_ID))
        _validate_timer_owned(coordinator, device_name, timer_id)
        if not await native_api.delete_timer(timer_id):
            raise HomeAssistantError(
                f"Failed to delete timer '{timer_id}' for device '{device_name}'"
            )
        await coordinator.async_refresh()

    handlers = {
        SERVICE_SET_TIMER: _handle_set_timer,
        SERVICE_EDIT_TIMER: _handle_edit_timer,
        SERVICE_DELETE_TIMER: _handle_delete_timer,
    }
    for service_name, handler in handlers.items():
        if not hass.services.has_service(DOMAIN, service_name):
            hass.services.async_register(DOMAIN, service_name, handler)


def _async_unregister_services(hass: HomeAssistant) -> None:
    """Remove Dolphin domain timer services."""
    for service_name in _TIMER_SERVICES:
        if hass.services.has_service(DOMAIN, service_name):
            hass.services.async_remove(DOMAIN, service_name)


def _is_timer_switch_unique_id(
    unique_id: str, timer_prefixes: tuple[str, ...]
) -> bool:
    """Return True if a switch entity unique_id identifies a TimerSwitch."""
    if timer_prefixes:
        return unique_id.startswith(timer_prefixes)
    return TIMER_UNIQUE_ID_MARKER in unique_id and not unique_id.endswith(
        _NON_TIMER_SWITCH_SUFFIXES
    )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload Dolphin config entry when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    if not isinstance(username, str) or not isinstance(password, str):
        return False

    session = async_get_clientsession(hass)
    dolphin = Dolphin(session)
    user = User()
    user.email = username
    user = await dolphin.getAPIKey(user, password)
    if not user.api or user.api == API_AUTH_FAILED:
        raise ConfigEntryNotReady("Failed to authenticate with Dolphin API")
    try:
        user = await dolphin.getDevices(user)
    except Exception as err:
        raise ConfigEntryNotReady(
            f"Failed to fetch devices from Dolphin API: {err}"
        ) from err

    native_api: DolphinNative | None = None
    if is_native_api_enabled(entry):
        native_api = DolphinNative(session, username, password)
        if not await native_api.login():
            raise ConfigEntryNotReady(
                "Failed to authenticate with Dolphin native API"
            )

    coordinator = UpdateCoordinator(
        hass, entry, dolphin, user, native_api=native_api
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    if native_api is None:
        ent_reg = er.async_get(hass)
        timer_prefixes = tuple(
            f"{Platform.SWITCH}.{dev.lower()}{TIMER_UNIQUE_ID_MARKER}"
            for dev in (coordinator.data or ())
        )
        for ent_entry in list(
            er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        ):
            if ent_entry.domain == Platform.SWITCH and _is_timer_switch_unique_id(
                ent_entry.unique_id, timer_prefixes
            ):
                ent_reg.async_remove(ent_entry.entity_id)

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]
        raise

    _async_register_services(hass)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload Dolphin config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]
            _async_unregister_services(hass)

    return unload_ok
