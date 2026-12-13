"""Home Assistant schedule services for the Dolphin integration."""

from __future__ import annotations

import re
from collections.abc import Callable, Coroutine, Mapping
from datetime import time as dt_time
from functools import partial
from typing import Any, NamedTuple

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .API.dolphin_native import DolphinNative
from .const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TARGET_TIME_ONLY,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    DOMAIN,
    MAX_TEMP,
    MAX_TRIGGER_THRESHOLD,
    MIN_TEMP,
    MIN_TRIGGER_THRESHOLD,
    SERVICE_DELETE_FIXED_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_EDIT_FIXED_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_SET_FIXED_SCHEDULE,
    SERVICE_SET_SCHEDULE,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator
from .timer_form import add_one_minute, format_timer_time

_TIME_PATTERN = re.compile(
    r"^(?:[0-9]|[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$"
)
_VALID_DAYS_BY_LOWER = {day.lower(): day for day in VALID_TIMER_DAYS}


class SchedulePayload(NamedTuple):
    """Validated schedule fields shared between set_schedule and edit_schedule."""

    time: str
    days: list[str]
    is_once: bool
    quantity: int


class FixedSchedulePayload(NamedTuple):
    """Validated fixed-temperature schedule fields for set/edit_fixed_schedule."""

    begin_time: str
    end_time: str
    days: list[str]
    is_once: bool
    temperature: int
    trigger_threshold: int
    preheat_for_start_time: bool


def _get_available_devices(hass: HomeAssistant) -> list[tuple[UpdateCoordinator, str]]:
    """Return all (coordinator, device_name) pairs currently available."""
    return [
        (coordinator, dev_name)
        for coordinator in hass.data.get(DOMAIN, {}).values()
        if isinstance(coordinator, UpdateCoordinator) and coordinator.data
        for dev_name in coordinator.data
    ]


def _select_device_by_name(
    available_devices: list[tuple[UpdateCoordinator, str]],
    raw_device_name: Any,
) -> tuple[UpdateCoordinator, str]:
    """Select an available device matching an explicit device_name."""
    if not isinstance(raw_device_name, str) or not raw_device_name.strip():
        raise ServiceValidationError("Invalid Dolphin device_name")
    target_name = raw_device_name.strip()
    match = next(
        ((coord, dev) for coord, dev in available_devices if dev == target_name),
        None,
    )
    if match is None:
        raise ServiceValidationError(f"Dolphin device '{target_name}' not found")
    return match


def _select_default_device(
    available_devices: list[tuple[UpdateCoordinator, str]],
) -> tuple[UpdateCoordinator, str]:
    """Select the sole available device when device_name is omitted."""
    if not available_devices:
        raise ServiceValidationError("No Dolphin devices are available")
    if len(available_devices) > 1:
        raise ServiceValidationError(
            "Multiple Dolphin devices found; specify device_name"
        )
    return available_devices[0]


def _resolve_native_device(
    hass: HomeAssistant, raw_device_name: Any
) -> tuple[UpdateCoordinator, DolphinNative, str]:
    """Resolve target coordinator, native API client, and device_name."""
    available_devices = _get_available_devices(hass)
    if raw_device_name is not None:
        coordinator, device_name = _select_device_by_name(
            available_devices, raw_device_name
        )
    else:
        coordinator, device_name = _select_default_device(available_devices)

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


def _validate_days(raw_days: Any) -> list[str]:
    """Validate and normalize weekday abbreviations."""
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
    return days


def _validate_bool(
    raw_value: Any, *, field_name: str, default: bool = False
) -> bool:
    """Validate an optional boolean flag."""
    value = default if raw_value is None else raw_value
    if not isinstance(value, bool):
        raise ServiceValidationError(f"{field_name} must be a boolean")
    return value


def _validate_int_in_range(
    raw_value: Any, *, field_name: str, min_val: int, max_val: int
) -> int:
    """Validate an integer (excluding bools) within [min_val, max_val]."""
    if isinstance(raw_value, float) and raw_value.is_integer():
        value: Any = int(raw_value)
    else:
        value = raw_value

    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not min_val <= value <= max_val
    ):
        raise ServiceValidationError(
            f"{field_name} must be an integer between {min_val} and {max_val}"
        )
    return value


def _validate_schedule_id(raw_schedule_id: Any) -> str:
    """Validate non-empty schedule identifier."""
    if isinstance(raw_schedule_id, bool) or not isinstance(
        raw_schedule_id, str | int
    ):
        raise ServiceValidationError("schedule_id must be a non-empty string")
    schedule_id = str(raw_schedule_id).strip()
    if not schedule_id:
        raise ServiceValidationError("schedule_id must not be empty")
    return schedule_id


def _validate_schedule_mode(
    coordinator: UpdateCoordinator,
    device_name: str,
    *,
    is_fixed: bool,
) -> None:
    """Ensure the device's synced schedule mode matches the called service."""
    if (
        device_name not in coordinator.settings_synced
        or not coordinator.data
        or device_name not in coordinator.data
    ):
        return
    fixed_enabled = coordinator.data[device_name].is_fixed_temperature_enabled
    if is_fixed and not fixed_enabled:
        raise ServiceValidationError(
            "Fixed-temperature schedule mode is not enabled for device "
            f"'{device_name}'"
        )
    if not is_fixed and fixed_enabled:
        raise ServiceValidationError(
            f"Device '{device_name}' is in fixed-temperature schedule mode; "
            "use fixed schedule services"
        )


def _validate_schedule_owned(
    coordinator: UpdateCoordinator,
    device_name: str,
    schedule_id: str,
    *,
    is_fixed: bool = False,
) -> None:
    """Validate that schedule_id exists on device_name when timers are synced."""
    if (
        device_name in coordinator.timers_synced
        and coordinator.data
        and device_name in coordinator.data
    ):
        device = coordinator.data[device_name]
        timers: Mapping[str, Any] = (
            device.fixed_timers if is_fixed else device.timers
        )
        if schedule_id not in timers:
            raise ServiceValidationError(
                f"Schedule {schedule_id} not found for device {device_name}"
            )


def _validate_days_and_once(data: Mapping[str, Any]) -> tuple[list[str], bool]:
    """Validate days and is_once fields shared across schedule services."""
    days = _validate_days(data.get(ATTR_DAYS))
    is_once = _validate_bool(data.get(ATTR_IS_ONCE), field_name=ATTR_IS_ONCE)
    if not is_once and not days:
        raise ServiceValidationError(
            "Specify at least one day or set is_once to true"
        )
    return days, is_once


def _validate_schedule_payload(data: Mapping[str, Any]) -> SchedulePayload:
    """Validate schedule fields shared between set_schedule and edit_schedule."""
    time_str = _validate_time(data.get(ATTR_TIME))
    days, is_once = _validate_days_and_once(data)
    quantity = _validate_int_in_range(
        data.get(ATTR_QUANTITY),
        field_name=ATTR_QUANTITY,
        min_val=1,
        max_val=MAX_TEMP,
    )
    return SchedulePayload(
        time=time_str, days=days, is_once=is_once, quantity=quantity
    )


def _validate_fixed_schedule_window(
    data: Mapping[str, Any], begin_time: str
) -> tuple[str, bool]:
    """Validate target_time_only, end_time, and preheat_for_start_time."""
    target_time_only = _validate_bool(
        data.get(ATTR_TARGET_TIME_ONLY), field_name=ATTR_TARGET_TIME_ONLY
    )
    preheat_for_start_time = _validate_bool(
        data.get(ATTR_PREHEAT_FOR_START_TIME),
        field_name=ATTR_PREHEAT_FOR_START_TIME,
        default=True,
    )
    if target_time_only:
        return add_one_minute(begin_time), True

    raw_end_time = data.get(ATTR_END_TIME)
    if raw_end_time is None or (
        isinstance(raw_end_time, str) and not raw_end_time.strip()
    ):
        raise ServiceValidationError(
            "end_time is required when target_time_only is false"
        )
    end_time = _validate_time(raw_end_time)
    if format_timer_time(begin_time) == format_timer_time(end_time):
        raise ServiceValidationError(
            "begin_time and end_time must not be the same minute"
        )
    return end_time, preheat_for_start_time


def _validate_fixed_schedule_payload(
    data: Mapping[str, Any],
) -> FixedSchedulePayload:
    """Validate fixed-temperature schedule fields for set/edit_fixed_schedule."""
    begin_time = _validate_time(data.get(ATTR_BEGIN_TIME))
    end_time, preheat_for_start_time = _validate_fixed_schedule_window(data, begin_time)

    days, is_once = _validate_days_and_once(data)
    temperature = _validate_int_in_range(
        data.get(ATTR_TEMPERATURE),
        field_name=ATTR_TEMPERATURE,
        min_val=MIN_TEMP,
        max_val=MAX_TEMP,
    )
    trigger_threshold = _validate_int_in_range(
        data.get(ATTR_TRIGGER_THRESHOLD),
        field_name=ATTR_TRIGGER_THRESHOLD,
        min_val=MIN_TRIGGER_THRESHOLD,
        max_val=MAX_TRIGGER_THRESHOLD,
    )
    return FixedSchedulePayload(
        begin_time=begin_time,
        end_time=end_time,
        days=days,
        is_once=is_once,
        temperature=temperature,
        trigger_threshold=trigger_threshold,
        preheat_for_start_time=preheat_for_start_time,
    )


def _resolve_owned_schedule(
    hass: HomeAssistant, call: ServiceCall, *, is_fixed: bool
) -> tuple[UpdateCoordinator, DolphinNative, str, str]:
    """Resolve native device, validate mode, and validate owned schedule_id."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass, call.data.get(ATTR_DEVICE_NAME)
    )
    _validate_schedule_mode(coordinator, device_name, is_fixed=is_fixed)
    schedule_id = _validate_schedule_id(call.data.get(ATTR_SCHEDULE_ID))
    _validate_schedule_owned(
        coordinator, device_name, schedule_id, is_fixed=is_fixed
    )
    return coordinator, native_api, device_name, schedule_id


async def _async_handle_set(
    hass: HomeAssistant, call: ServiceCall, *, is_fixed: bool
) -> None:
    """Handle set_schedule and set_fixed_schedule service calls."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass, call.data.get(ATTR_DEVICE_NAME)
    )
    _validate_schedule_mode(coordinator, device_name, is_fixed=is_fixed)
    if is_fixed:
        fixed_payload = _validate_fixed_schedule_payload(call.data)
        succeeded = await native_api.set_fixed_timer(device_name, *fixed_payload)
    else:
        regular_payload = _validate_schedule_payload(call.data)
        succeeded = await native_api.set_timer(device_name, *regular_payload)
    if not succeeded:
        raise HomeAssistantError(
            f"Failed to set schedule for device '{device_name}'"
        )
    await coordinator.async_refresh()


async def _async_handle_edit(
    hass: HomeAssistant, call: ServiceCall, *, is_fixed: bool
) -> None:
    """Handle edit_schedule and edit_fixed_schedule service calls."""
    coordinator, native_api, device_name, schedule_id = _resolve_owned_schedule(
        hass, call, is_fixed=is_fixed
    )
    if is_fixed:
        fixed_payload = _validate_fixed_schedule_payload(call.data)
        succeeded = await native_api.edit_fixed_timer(
            schedule_id, device_name, *fixed_payload
        )
    else:
        regular_payload = _validate_schedule_payload(call.data)
        succeeded = await native_api.edit_timer(
            schedule_id, device_name, *regular_payload
        )
    if not succeeded:
        raise HomeAssistantError(
            f"Failed to edit schedule '{schedule_id}' for device '{device_name}'"
        )
    await coordinator.async_refresh()


async def _async_handle_delete(
    hass: HomeAssistant, call: ServiceCall, *, is_fixed: bool
) -> None:
    """Handle delete_schedule and delete_fixed_schedule service calls."""
    coordinator, native_api, device_name, schedule_id = _resolve_owned_schedule(
        hass, call, is_fixed=is_fixed
    )
    action = (
        native_api.delete_fixed_timer if is_fixed else native_api.delete_timer
    )
    if not await action(schedule_id):
        raise HomeAssistantError(
            f"Failed to delete schedule '{schedule_id}' for device '{device_name}'"
        )
    await coordinator.async_refresh()


_SERVICE_HANDLERS: dict[
    str, tuple[Callable[..., Coroutine[Any, Any, None]], bool]
] = {
    SERVICE_SET_SCHEDULE: (_async_handle_set, False),
    SERVICE_EDIT_SCHEDULE: (_async_handle_edit, False),
    SERVICE_DELETE_SCHEDULE: (_async_handle_delete, False),
    SERVICE_SET_FIXED_SCHEDULE: (_async_handle_set, True),
    SERVICE_EDIT_FIXED_SCHEDULE: (_async_handle_edit, True),
    SERVICE_DELETE_FIXED_SCHEDULE: (_async_handle_delete, True),
}


def async_register_services(hass: HomeAssistant) -> None:
    """Register Dolphin domain schedule services if not already registered."""
    for service_name, (handler, is_fixed) in _SERVICE_HANDLERS.items():
        if not hass.services.has_service(DOMAIN, service_name):
            hass.services.async_register(
                DOMAIN, service_name, partial(handler, hass, is_fixed=is_fixed)
            )


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove Dolphin domain schedule services."""
    for service_name in _SERVICE_HANDLERS:
        if hass.services.has_service(DOMAIN, service_name):
            hass.services.async_remove(DOMAIN, service_name)
