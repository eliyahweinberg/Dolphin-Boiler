"""Timer endpoint handlers for the Dolphin native mobile API (/API/*)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable
from datetime import time
from typing import Any, Protocol

from .models import (
    TIMER_DEFAULT_PASSTHROUGH_VALUE,
    BaseTimer,
    FixedTemperatureTimer,
    Timer,
)

NATIVE_API_BASE_PATH = "/API"

PARAM_EMAIL = "email"
PARAM_DEVICE_NAME = "deviceName"
PARAM_DAY = "day"
PARAM_IS_ONCE = "isOnce"
PARAM_QUANTITY = "quantity"
PARAM_TIME = "time"
PARAM_ID = "ID"
PARAM_APP_VERSION = "appVersion"
PARAM_BEGIN_TIME = "beginTime"
PARAM_END_TIME = "endTime"
PARAM_IS_TARGET_ON_START = "isTargetOnStart"
PARAM_IS_TEMPERATURE_REDUCTION = "isTemperatureReduction"
PARAM_MAX_SHOWERS = "maxShowers"
PARAM_TEMPERATURE = "temperature"
PARAM_TRIGGER_THRESHOLD = "triggerThreshold"
PARAM_LABEL = "label"

DEFAULT_APP_VERSION = "3.8"
API_BOOL_TRUE = "1"
API_BOOL_FALSE = "0"
TIME_SEPARATOR = ":"
DAY_SEPARATOR = ","

ENDPOINT_GET_TIMERS = f"{NATIVE_API_BASE_PATH}/getTimers.php"
ENDPOINT_ENABLE_TIMER = f"{NATIVE_API_BASE_PATH}/enableTimer.php"
ENDPOINT_DISABLE_TIMER = f"{NATIVE_API_BASE_PATH}/disableTimer.php"
ENDPOINT_SET_TIMER = f"{NATIVE_API_BASE_PATH}/setTimer.php"
ENDPOINT_EDIT_TIMER = f"{NATIVE_API_BASE_PATH}/editTimer.php"
ENDPOINT_DELETE_TIMER = f"{NATIVE_API_BASE_PATH}/deleteTimer.php"
ENDPOINT_GET_FIXED_TIMERS = (
    f"{NATIVE_API_BASE_PATH}/getFixedTemperatureTimers.php"
)
ENDPOINT_SET_FIXED_TIMER = f"{NATIVE_API_BASE_PATH}/setFixedTemperatureTimer.php"
ENDPOINT_EDIT_FIXED_TIMER = (
    f"{NATIVE_API_BASE_PATH}/editFixedTemperatureTimer.php"
)
ENDPOINT_DELETE_FIXED_TIMER = (
    f"{NATIVE_API_BASE_PATH}/deleteFixedTemperatureTimer.php"
)
ENDPOINT_ENABLE_FIXED_TIMER = (
    f"{NATIVE_API_BASE_PATH}/enableFixedTemperatureTimer.php"
)
ENDPOINT_DISABLE_FIXED_TIMER = (
    f"{NATIVE_API_BASE_PATH}/disableFixedTemperatureTimer.php"
)


class BaseTimerApi[TimerT: BaseTimer](ABC):
    """Shared CRUD operations for Dolphin native timer endpoints."""

    _get_endpoint: str
    _set_endpoint: str
    _edit_endpoint: str
    _enable_endpoint: str
    _disable_endpoint: str
    _delete_endpoint: str
    _enable_extra_data: dict[str, str] | None = None

    def __init__(self, client: _NativeTimerTransport) -> None:
        self._client = client

    async def get_all(self, device_name: str) -> list[TimerT] | None:
        """Fetch and parse all timers for a device, or None on failure."""
        response = await self._client._authed_request(
            self._get_endpoint,
            {PARAM_DEVICE_NAME: device_name},
        )
        if not isinstance(response, list):
            return None

        timers: list[TimerT] = []
        for item in response:
            timer = self._parse_item(item)
            if timer is not None:
                timers.append(timer)
        return timers

    async def enable(self, timer_id: str) -> bool:
        """Enable a timer by ID."""
        return await self._client._post_timer_id_command(
            self._enable_endpoint,
            timer_id,
            self._enable_extra_data,
        )

    async def disable(self, timer_id: str) -> bool:
        """Disable a timer by ID."""
        return await self._client._post_timer_id_command(
            self._disable_endpoint,
            timer_id,
        )

    async def delete(self, timer_id: str) -> bool:
        """Delete a timer by ID."""
        return await self._client._post_timer_id_command(
            self._delete_endpoint,
            timer_id,
        )

    @abstractmethod
    def _parse_item(self, data: dict[str, Any]) -> TimerT | None:
        """Parse a raw timer entry dict into a model, or None if invalid."""

    def _build_common_payload(
        self,
        device_name: str,
        days: list[str],
        is_once: bool,
        label: str = "",
    ) -> dict[str, str]:
        """Build common timer payload fields shared by regular and fixed timers."""
        payload = {
            PARAM_DEVICE_NAME: device_name,
            PARAM_EMAIL: self._client.email,
            PARAM_DAY: (
                ""
                if is_once
                else DAY_SEPARATOR.join(d.strip() for d in days if d.strip())
            ),
            PARAM_IS_ONCE: self._format_api_bool(is_once),
        }
        cleaned_label = label.strip()
        if cleaned_label:
            payload[PARAM_LABEL] = cleaned_label
        return payload

    async def _post_create(self, payload: dict[str, str]) -> bool:
        """Send a timer creation request."""
        return await self._client._post_success(self._set_endpoint, payload)

    async def _post_edit(self, timer_id: str, payload: dict[str, str]) -> bool:
        """Send a timer update request for an existing timer ID."""
        return await self._client._post_success(
            self._edit_endpoint,
            {**payload, PARAM_ID: str(timer_id)},
        )

    @staticmethod
    def _format_api_bool(value: bool) -> str:
        """Format a boolean as the Dolphin API '1'/'0' string flag."""
        return API_BOOL_TRUE if value else API_BOOL_FALSE


class RegularTimerApi(BaseTimerApi[Timer]):
    """Client handler for regular Dolphin boiler timers."""

    _get_endpoint = ENDPOINT_GET_TIMERS
    _set_endpoint = ENDPOINT_SET_TIMER
    _edit_endpoint = ENDPOINT_EDIT_TIMER
    _enable_endpoint = ENDPOINT_ENABLE_TIMER
    _disable_endpoint = ENDPOINT_DISABLE_TIMER
    _delete_endpoint = ENDPOINT_DELETE_TIMER

    async def set(
        self,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
        label: str = "",
    ) -> bool:
        """Create a new regular timer for a device."""
        payload = self._build_payload(
            device_name,
            time,
            days,
            is_once,
            quantity,
            label,
        )
        return await self._post_create(payload)

    async def edit(
        self,
        timer_id: str,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
        label: str = "",
    ) -> bool:
        """Update an existing regular timer by ID."""
        payload = self._build_payload(
            device_name,
            time,
            days,
            is_once,
            quantity,
            label,
        )
        return await self._post_edit(timer_id, payload)

    def _parse_item(self, data: dict[str, Any]) -> Timer | None:
        return Timer.from_dict(data)

    def _build_payload(
        self,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
        label: str = "",
    ) -> dict[str, str]:
        return {
            **self._build_common_payload(
                device_name,
                days,
                is_once,
                label,
            ),
            PARAM_QUANTITY: str(quantity),
            PARAM_TIME: _normalize_time(time),
        }


class FixedTimerApi(BaseTimerApi[FixedTemperatureTimer]):
    """Client handler for Dolphin fixed-temperature timers."""

    _get_endpoint = ENDPOINT_GET_FIXED_TIMERS
    _set_endpoint = ENDPOINT_SET_FIXED_TIMER
    _edit_endpoint = ENDPOINT_EDIT_FIXED_TIMER
    _enable_endpoint = ENDPOINT_ENABLE_FIXED_TIMER
    _disable_endpoint = ENDPOINT_DISABLE_FIXED_TIMER
    _delete_endpoint = ENDPOINT_DELETE_FIXED_TIMER
    _enable_extra_data = {PARAM_APP_VERSION: DEFAULT_APP_VERSION}

    async def set(
        self,
        device_name: str,
        begin_time: str,
        end_time: str,
        days: list[str],
        is_once: bool,
        temperature: int,
        trigger_threshold: int,
        is_target_on_start: bool,
        label: str = "",
    ) -> bool:
        """Create a new fixed-temperature timer for a device."""
        payload = self._build_payload(
            device_name,
            begin_time,
            end_time,
            days,
            is_once,
            temperature,
            trigger_threshold,
            is_target_on_start,
            label,
        )
        return await self._post_create(payload)

    async def edit(
        self,
        timer_id: str,
        device_name: str,
        begin_time: str,
        end_time: str,
        days: list[str],
        is_once: bool,
        temperature: int,
        trigger_threshold: int,
        is_target_on_start: bool,
        label: str = "",
        *,
        is_temperature_reduction: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
        max_showers: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
    ) -> bool:
        """Update an existing fixed-temperature timer by ID."""
        payload = self._build_payload(
            device_name,
            begin_time,
            end_time,
            days,
            is_once,
            temperature,
            trigger_threshold,
            is_target_on_start,
            label,
            is_temperature_reduction=is_temperature_reduction,
            max_showers=max_showers,
        )
        return await self._post_edit(timer_id, payload)

    def _parse_item(self, data: dict[str, Any]) -> FixedTemperatureTimer | None:
        return FixedTemperatureTimer.from_dict(data)

    def _build_payload(
        self,
        device_name: str,
        begin_time: str,
        end_time: str,
        days: list[str],
        is_once: bool,
        temperature: int,
        trigger_threshold: int,
        is_target_on_start: bool,
        label: str = "",
        *,
        is_temperature_reduction: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
        max_showers: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
    ) -> dict[str, str]:
        return {
            **self._build_common_payload(
                device_name,
                days,
                is_once,
                label,
            ),
            PARAM_APP_VERSION: DEFAULT_APP_VERSION,
            PARAM_BEGIN_TIME: _normalize_hhmm(begin_time),
            PARAM_END_TIME: _normalize_hhmm(end_time),
            PARAM_IS_TARGET_ON_START: self._format_api_bool(is_target_on_start),
            # getFixedTemperatureTimers.php returns both fields (they require a
            # paid Dolphin subscription and are not editable from Home Assistant);
            # send "0" for new schedules and preserve received values on edit.
            PARAM_IS_TEMPERATURE_REDUCTION: (
                is_temperature_reduction.strip() or TIMER_DEFAULT_PASSTHROUGH_VALUE
            ),
            PARAM_MAX_SHOWERS: (
                max_showers.strip() or TIMER_DEFAULT_PASSTHROUGH_VALUE
            ),
            PARAM_TEMPERATURE: str(temperature),
            PARAM_TRIGGER_THRESHOLD: str(trigger_threshold),
        }


# Defined locally as a Protocol to avoid circular imports with dolphin_native.py.
class _NativeTimerTransport(Protocol):
    """Transport subset of DolphinNative used by timer API handlers."""

    email: str

    def _authed_request(self, uri: str, data: dict[str, Any]) -> Awaitable[Any]: ...

    def _post_success(self, uri: str, data: dict[str, Any]) -> Awaitable[bool]: ...

    def _post_timer_id_command(
        self,
        uri: str,
        timer_id: str,
        extra_data: dict[str, str] | None = None,
    ) -> Awaitable[bool]: ...


def _parse_time(time_str: Any) -> time | None:
    """Parse H:MM[:SS], HH:MM[:SS], or datetime.time into time, else None."""
    if isinstance(time_str, time):
        return time_str
    if not isinstance(time_str, str):
        return None
    cleaned = time_str.strip()
    parts = cleaned.split(TIME_SEPARATOR)
    # time.fromisoformat rejects single-digit hours/minutes such as "7:5".
    if len(parts) not in (2, 3) or not all(
        part.isascii() and part.isdigit() for part in parts
    ):
        return None

    hour = int(parts[0])
    minute = int(parts[1])
    second = int(parts[2]) if len(parts) == 3 else 0
    try:
        return time(hour, minute, second)
    except ValueError:
        return None


def _normalize_time(time_str: Any) -> str:
    """Normalize H:MM / HH:MM / H:MM:SS time strings to HH:MM:SS."""
    parsed = _parse_time(time_str)
    if parsed is None:
        return time_str.strip() if isinstance(time_str, str) else ""
    return f"{parsed.hour:02d}:{parsed.minute:02d}:{parsed.second:02d}"


def _normalize_hhmm(time_str: Any) -> str:
    """Normalize H:MM / HH:MM / HH:MM:SS time strings to HH:MM."""
    parsed = _parse_time(time_str)
    if parsed is None:
        return time_str.strip() if isinstance(time_str, str) else ""
    return f"{parsed.hour:02d}:{parsed.minute:02d}"
