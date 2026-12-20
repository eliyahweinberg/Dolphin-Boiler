"""Home Assistant schedule services for the Dolphin integration."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any, cast

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .API.dolphin_native import DolphinNative, DolphinNativeAuthError
from .const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TARGET_TIME_ONLY,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    DOMAIN,
    SERVICE_DELETE_FIXED_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_EDIT_FIXED_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_SET_FIXED_SCHEDULE,
    SERVICE_SET_SCHEDULE,
)
from .coordinator import UpdateCoordinator
from .schedules import FIXED_SCHEDULE, REGULAR_SCHEDULE, BaseScheduleHandler


def _build_strict_schema(*allowed_attrs: str) -> vol.Schema:
    """Build a service schema accepting documented fields and rejecting extras."""
    return vol.Schema(
        {vol.Optional(attr): object for attr in allowed_attrs},
        extra=vol.PREVENT_EXTRA,
    )


_REGULAR_FIELDS = (
    ATTR_DEVICE_NAME,
    ATTR_TIME,
    ATTR_DAYS,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_LABEL,
)
_FIXED_FIELDS = (
    ATTR_DEVICE_NAME,
    ATTR_BEGIN_TIME,
    ATTR_END_TIME,
    ATTR_TARGET_TIME_ONLY,
    ATTR_DAYS,
    ATTR_IS_ONCE,
    ATTR_TEMPERATURE,
    ATTR_TRIGGER_THRESHOLD,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_LABEL,
)
_DELETE_FIELDS = (ATTR_SCHEDULE_ID, ATTR_DEVICE_NAME)


def async_register_services(hass: HomeAssistant) -> None:
    """Register Dolphin domain schedule services if not already registered."""
    for service_name, (handler, schedule, schema) in _SERVICE_HANDLERS.items():
        if not hass.services.has_service(DOMAIN, service_name):
            hass.services.async_register(
                DOMAIN,
                service_name,
                partial(handler, hass, schedule=schedule),
                schema=cast(Any, schema),
            )


async def _async_handle_set(
    hass: HomeAssistant,
    call: ServiceCall,
    *,
    schedule: BaseScheduleHandler[Any, Any, Any],
) -> None:
    """Handle set_schedule and set_fixed_schedule service calls."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass,
        call.data.get(ATTR_DEVICE_NAME),
    )
    schedule.validate_device_mode(coordinator, device_name)
    payload = schedule.validate_service_input(call.data)
    try:
        succeeded = await schedule.async_create(native_api, device_name, payload)
    except DolphinNativeAuthError as err:
        coordinator.handle_native_auth_error(err)
        raise
    if not succeeded:
        raise HomeAssistantError(
            f"Failed to set schedule for device '{device_name}'"
        )
    await coordinator.async_refresh_device_schedules(device_name)


async def _async_handle_edit(
    hass: HomeAssistant,
    call: ServiceCall,
    *,
    schedule: BaseScheduleHandler[Any, Any, Any],
) -> None:
    """Handle edit_schedule and edit_fixed_schedule service calls."""
    coordinator, native_api, device_name, schedule_id = _resolve_owned_schedule(
        hass,
        call,
        schedule=schedule,
    )
    payload = schedule.validate_service_input(call.data)
    existing = (
        schedule.get_timers(coordinator.data[device_name]).get(schedule_id)
        if coordinator.data and device_name in coordinator.data
        else None
    )
    try:
        succeeded = await schedule.async_update(
            native_api,
            schedule_id,
            device_name,
            payload,
            existing=existing,
        )
    except DolphinNativeAuthError as err:
        coordinator.handle_native_auth_error(err)
        raise
    if not succeeded:
        raise HomeAssistantError(
            f"Failed to edit schedule '{schedule_id}' for device '{device_name}'"
        )
    await coordinator.async_refresh_device_schedules(device_name)


async def _async_handle_delete(
    hass: HomeAssistant,
    call: ServiceCall,
    *,
    schedule: BaseScheduleHandler[Any, Any, Any],
) -> None:
    """Handle delete_schedule and delete_fixed_schedule service calls."""
    coordinator, native_api, device_name, schedule_id = _resolve_owned_schedule(
        hass,
        call,
        schedule=schedule,
    )
    try:
        succeeded = await schedule.async_delete(native_api, schedule_id)
    except DolphinNativeAuthError as err:
        coordinator.handle_native_auth_error(err)
        raise
    if not succeeded:
        raise HomeAssistantError(
            f"Failed to delete schedule '{schedule_id}' for device '{device_name}'"
        )
    await coordinator.async_refresh_device_schedules(device_name)


def _resolve_native_device(
    hass: HomeAssistant,
    raw_device_name: Any,
) -> tuple[UpdateCoordinator, DolphinNative, str]:
    """Resolve target coordinator, native API client, and device_name."""
    available_devices = _get_available_devices(hass)
    native_devices = [
        (coord, dev) for coord, dev in available_devices if coord.native_api is not None
    ]
    if raw_device_name is not None:
        coordinator, device_name = _select_device_by_name(
            available_devices,
            native_devices,
            raw_device_name,
        )
    else:
        coordinator, device_name = _select_default_device(
            available_devices,
            native_devices,
        )

    if coordinator.native_api is None:
        raise ServiceValidationError(
            "Native API is not enabled for this Dolphin device"
        )

    return coordinator, coordinator.native_api, device_name


def _resolve_owned_schedule(
    hass: HomeAssistant,
    call: ServiceCall,
    *,
    schedule: BaseScheduleHandler[Any, Any, Any],
) -> tuple[UpdateCoordinator, DolphinNative, str, str]:
    """Resolve native device, validate mode, and validate owned schedule_id."""
    coordinator, native_api, device_name = _resolve_native_device(
        hass,
        call.data.get(ATTR_DEVICE_NAME),
    )
    schedule.validate_device_mode(coordinator, device_name)
    schedule_id = _validate_schedule_id(call.data.get(ATTR_SCHEDULE_ID))
    schedule.validate_schedule_owned(coordinator, device_name, schedule_id)
    return coordinator, native_api, device_name, schedule_id


def _validate_schedule_id(raw_schedule_id: Any) -> str:
    """Validate non-empty schedule identifier."""
    if isinstance(raw_schedule_id, bool) or not isinstance(
        raw_schedule_id,
        str | int,
    ):
        raise ServiceValidationError("schedule_id must be a non-empty string")
    schedule_id = str(raw_schedule_id).strip()
    if not schedule_id:
        raise ServiceValidationError("schedule_id must not be empty")
    return schedule_id


def _get_available_devices(hass: HomeAssistant) -> list[tuple[UpdateCoordinator, str]]:
    """Return all (coordinator, device_name) pairs currently available."""
    return [
        (entry.runtime_data, dev_name)
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if isinstance(getattr(entry, "runtime_data", None), UpdateCoordinator)
        and entry.runtime_data.data
        for dev_name in entry.runtime_data.data
    ]


def _select_device_by_name(
    available_devices: list[tuple[UpdateCoordinator, str]],
    native_devices: list[tuple[UpdateCoordinator, str]],
    raw_device_name: Any,
) -> tuple[UpdateCoordinator, str]:
    """Select a native-enabled device matching device_name, or explain why not."""
    if not isinstance(raw_device_name, str) or not raw_device_name.strip():
        raise ServiceValidationError("Invalid Dolphin device_name")
    target_name = raw_device_name.strip()
    match = next(
        ((coord, dev) for coord, dev in native_devices if dev == target_name),
        None,
    )
    if match is not None:
        return match
    if any(dev == target_name for _coord, dev in available_devices):
        raise ServiceValidationError(
            "Native API is not enabled for this Dolphin device"
        )
    raise ServiceValidationError(f"Dolphin device '{target_name}' not found")


def _select_default_device(
    available_devices: list[tuple[UpdateCoordinator, str]],
    native_devices: list[tuple[UpdateCoordinator, str]],
) -> tuple[UpdateCoordinator, str]:
    """Select the sole native-enabled device when device_name is omitted."""
    if native_devices:
        if len(native_devices) > 1:
            raise ServiceValidationError(
                "Multiple Dolphin devices found; specify device_name"
            )
        return native_devices[0]
    if available_devices:
        raise ServiceValidationError(
            "Native API is not enabled for this Dolphin device"
        )
    raise ServiceValidationError("No Dolphin devices are available")


_SERVICE_HANDLERS: dict[
    str,
    tuple[
        Callable[..., Coroutine[Any, Any, None]],
        BaseScheduleHandler[Any, Any, Any],
        vol.Schema,
    ],
] = {
    SERVICE_SET_SCHEDULE: (
        _async_handle_set,
        REGULAR_SCHEDULE,
        _build_strict_schema(*_REGULAR_FIELDS),
    ),
    SERVICE_EDIT_SCHEDULE: (
        _async_handle_edit,
        REGULAR_SCHEDULE,
        _build_strict_schema(ATTR_SCHEDULE_ID, *_REGULAR_FIELDS),
    ),
    SERVICE_DELETE_SCHEDULE: (
        _async_handle_delete,
        REGULAR_SCHEDULE,
        _build_strict_schema(*_DELETE_FIELDS),
    ),
    SERVICE_SET_FIXED_SCHEDULE: (
        _async_handle_set,
        FIXED_SCHEDULE,
        _build_strict_schema(*_FIXED_FIELDS),
    ),
    SERVICE_EDIT_FIXED_SCHEDULE: (
        _async_handle_edit,
        FIXED_SCHEDULE,
        _build_strict_schema(ATTR_SCHEDULE_ID, *_FIXED_FIELDS),
    ),
    SERVICE_DELETE_FIXED_SCHEDULE: (
        _async_handle_delete,
        FIXED_SCHEDULE,
        _build_strict_schema(*_DELETE_FIELDS),
    ),
}
