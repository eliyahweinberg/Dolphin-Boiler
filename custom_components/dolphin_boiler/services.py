"""Home Assistant schedule services for the Dolphin integration."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import time as dt_time
from functools import partial
from typing import Any, NamedTuple

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .API.dolphin_native import DolphinNative
from .const import (
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TIME,
    DOMAIN,
    MAX_TEMP,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_SET_SCHEDULE,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator

_TIME_PATTERN = re.compile(r"^(?:\d|[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")
_VALID_DAYS_BY_LOWER = {day.lower(): day for day in VALID_TIMER_DAYS}
_SCHEDULE_SERVICES = (
    SERVICE_SET_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
)


class SchedulePayload(NamedTuple):
    """Validated schedule fields shared between set_schedule and edit_schedule."""

    time: str
    days: list[str]
    is_once: bool
    quantity: int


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


def _validate_is_once(raw_is_once: Any) -> bool:
    """Validate optional is_once boolean flag."""
    is_once = False if raw_is_once is None else raw_is_once
    if not isinstance(is_once, bool):
        raise ServiceValidationError("is_once must be a boolean")
    return is_once


def _validate_quantity(raw_quantity: Any) -> int:
    """Validate integer target temperature quantity within allowed bounds."""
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
    return quantity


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


def _validate_schedule_owned(
    coordinator: UpdateCoordinator, device_name: str, schedule_id: str
) -> None:
    """Validate that schedule_id exists on device_name when timers are synced."""
    if (
        device_name in coordinator.timers_synced
        and coordinator.data
        and device_name in coordinator.data
        and schedule_id not in coordinator.data[device_name].timers
    ):
        raise ServiceValidationError(
            f"Schedule {schedule_id} not found for device {device_name}"
        )


def _validate_schedule_payload(data: Mapping[str, Any]) -> SchedulePayload:
    """Validate schedule fields shared between set_schedule and edit_schedule."""
    time_str = _validate_time(data.get(ATTR_TIME))
    days = _validate_days(data.get(ATTR_DAYS))
    is_once = _validate_is_once(data.get(ATTR_IS_ONCE))
    if not is_once and not days:
        raise ServiceValidationError(
            "Specify at least one day or set is_once to true"
        )
    quantity = _validate_quantity(data.get(ATTR_QUANTITY))
    return SchedulePayload(
        time=time_str, days=days, is_once=is_once, quantity=quantity
    )


async def _async_handle_set_schedule(
    hass: HomeAssistant, call: ServiceCall
) -> None:
    """Handle the set_schedule service call."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass, call.data.get(ATTR_DEVICE_NAME)
    )
    payload = _validate_schedule_payload(call.data)
    if not await native_api.set_timer(
        device_name, payload.time, payload.days, payload.is_once, payload.quantity
    ):
        raise HomeAssistantError(
            f"Failed to set schedule for device '{device_name}'"
        )
    await coordinator.async_refresh()


async def _async_handle_edit_schedule(
    hass: HomeAssistant, call: ServiceCall
) -> None:
    """Handle the edit_schedule service call."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass, call.data.get(ATTR_DEVICE_NAME)
    )
    schedule_id = _validate_schedule_id(call.data.get(ATTR_SCHEDULE_ID))
    _validate_schedule_owned(coordinator, device_name, schedule_id)
    payload = _validate_schedule_payload(call.data)
    if not await native_api.edit_timer(
        schedule_id,
        device_name,
        payload.time,
        payload.days,
        payload.is_once,
        payload.quantity,
    ):
        raise HomeAssistantError(
            f"Failed to edit schedule '{schedule_id}' for device '{device_name}'"
        )
    await coordinator.async_refresh()


async def _async_handle_delete_schedule(
    hass: HomeAssistant, call: ServiceCall
) -> None:
    """Handle the delete_schedule service call."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass, call.data.get(ATTR_DEVICE_NAME)
    )
    schedule_id = _validate_schedule_id(call.data.get(ATTR_SCHEDULE_ID))
    _validate_schedule_owned(coordinator, device_name, schedule_id)
    if not await native_api.delete_timer(schedule_id):
        raise HomeAssistantError(
            f"Failed to delete schedule '{schedule_id}' for device '{device_name}'"
        )
    await coordinator.async_refresh()


def async_register_services(hass: HomeAssistant) -> None:
    """Register Dolphin domain schedule services if not already registered."""
    handlers = {
        SERVICE_SET_SCHEDULE: _async_handle_set_schedule,
        SERVICE_EDIT_SCHEDULE: _async_handle_edit_schedule,
        SERVICE_DELETE_SCHEDULE: _async_handle_delete_schedule,
    }
    for service_name, handler in handlers.items():
        if not hass.services.has_service(DOMAIN, service_name):
            hass.services.async_register(
                DOMAIN, service_name, partial(handler, hass)
            )


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove Dolphin domain schedule services."""
    for service_name in _SCHEDULE_SERVICES:
        if hass.services.has_service(DOMAIN, service_name):
            hass.services.async_remove(DOMAIN, service_name)
