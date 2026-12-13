"""Async HTTP client for Dolphin native mobile API (/API/*)."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

import aiohttp
from aiohttp.hdrs import METH_POST
from yarl import URL

from .models import FixedTemperatureTimer, Timer

_LOGGER = logging.getLogger(__name__)

API_SCHEME = "https"
API_HOST = "api.dolphinboiler.com"
API_ENCODING = "UTF-8"
DEFAULT_REQUEST_TIMEOUT = 10.0
NATIVE_API_BASE_PATH = "/API"

PARAM_EMAIL = "email"
PARAM_PASSWORD = "password"
PARAM_LANGUAGE = "language"
PARAM_PLATFORM = "platform"
PARAM_ACCESS_TOKEN = "accessToken"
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

RESPONSE_KEY_ERROR = "Error"
RESPONSE_KEY_SUCCESS = "Success"
RESPONSE_KEY_SESSION_TOKEN = "sessionToken"

DEFAULT_APP_VERSION = "3.6"
DEFAULT_LANGUAGE = "english"
DEFAULT_PLATFORM = "ios"
RESPONSE_SUCCESS_DONE = "done"
AUTH_ERROR_KEYWORDS = ("auth", "token", "session", "expired")
API_BOOL_TRUE = "1"
API_BOOL_FALSE = "0"
TIME_SEPARATOR = ":"
TIME_SECONDS_SUFFIX = ":00"
DAY_SEPARATOR = ","

ENDPOINT_LOGIN = f"{NATIVE_API_BASE_PATH}/login.php"
ENDPOINT_GET_SETTINGS = f"{NATIVE_API_BASE_PATH}/getSettings.php"
ENDPOINT_ENABLE_FIXED_TEMPERATURE = (
    f"{NATIVE_API_BASE_PATH}/enableFixedTemperature.php"
)
ENDPOINT_DISABLE_FIXED_TEMPERATURE = (
    f"{NATIVE_API_BASE_PATH}/disableFixedTemperature.php"
)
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

_HTTP_AUTH_ERROR = object()


def _split_time_parts(time_str: str) -> tuple[str, list[str]]:
    """Strip time_str, split on ':', and zero-pad numeric hour/minute parts."""
    cleaned = time_str.strip()
    parts = cleaned.split(TIME_SEPARATOR)
    if len(parts) in (2, 3):
        if parts[0].isdigit():
            parts[0] = parts[0].zfill(2)
        if parts[1].isdigit():
            parts[1] = parts[1].zfill(2)
    return cleaned, parts


def _normalize_time(time_str: str) -> str:
    """Normalize H:MM / HH:MM / H:MM:SS time strings to HH:MM:SS."""
    cleaned, parts = _split_time_parts(time_str)
    if len(parts) == 2:
        return f"{TIME_SEPARATOR.join(parts)}{TIME_SECONDS_SUFFIX}"
    if len(parts) == 3:
        return TIME_SEPARATOR.join(parts)
    return cleaned


def _normalize_hhmm(time_str: str) -> str:
    """Normalize H:MM / HH:MM / HH:MM:SS time strings to HH:MM."""
    cleaned, parts = _split_time_parts(time_str)
    if len(parts) in (2, 3):
        return f"{parts[0]}{TIME_SEPARATOR}{parts[1]}"
    return cleaned


def _get_ci(data: dict[str, Any], key: str) -> Any:
    """Look up a dictionary value by case-insensitive key match."""
    if key in data:
        return data[key]
    lowered = key.lower()
    for existing_key, value in data.items():
        if isinstance(existing_key, str) and existing_key.lower() == lowered:
            return value
    return None


def _is_auth_error(response: Any) -> bool:
    """Return True on HTTP auth sentinel or auth-related Error payload."""
    if response is _HTTP_AUTH_ERROR:
        return True
    if not isinstance(response, dict):
        return False
    error = _get_ci(response, RESPONSE_KEY_ERROR)
    if not error:
        return False
    error_lower = str(error).lower()
    return any(keyword in error_lower for keyword in AUTH_ERROR_KEYWORDS)


def _is_success(response: Any) -> bool:
    """Return True when response is a dict with Success == 'done'."""
    if not isinstance(response, dict):
        return False
    success = _get_ci(response, RESPONSE_KEY_SUCCESS)
    return (
        success is not None
        and str(success).strip().lower() == RESPONSE_SUCCESS_DONE
    )


class DolphinNative:
    """Client for Dolphin native mobile JSON API endpoints."""

    host: str = API_HOST
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
    ) -> None:
        self.session: aiohttp.ClientSession = session
        self.email: str = email
        self._password: str = password
        self._session_token: str | None = None
        self._auth_lock: asyncio.Lock = asyncio.Lock()

    @property
    def session_token(self) -> str | None:
        """Return the active native API session token, if authenticated."""
        return self._session_token

    async def _parse_response(
        self,
        uri: str,
        response: aiohttp.ClientResponse,
    ) -> Any:
        """Validate HTTP status, decode JSON, and log any API-level error."""
        if response.status in (
            HTTPStatus.UNAUTHORIZED,
            HTTPStatus.FORBIDDEN,
        ):
            _LOGGER.warning(
                "HTTP %s auth error while requesting %s",
                response.status,
                uri,
            )
            return _HTTP_AUTH_ERROR

        if response.status != HTTPStatus.OK:
            _LOGGER.error(
                "HTTP %s error while requesting %s", response.status, uri
            )
            return None

        response_text = await response.text(API_ENCODING)
        parsed = json.loads(response_text)
        if isinstance(parsed, dict):
            error = _get_ci(parsed, RESPONSE_KEY_ERROR)
            if error and str(error).strip():
                _LOGGER.warning("API error on %s: %s", uri, error)
        return parsed

    async def _request(
        self,
        uri: str,
        data: dict[str, Any] | None = None,
    ) -> Any:
        url = URL.build(scheme=API_SCHEME, host=self.host, path=uri)

        try:
            async with self.session.request(
                METH_POST,
                url,
                data=data,
                timeout=aiohttp.ClientTimeout(total=self.request_timeout),
            ) as response:
                return await self._parse_response(uri, response)
        except TimeoutError as exception:
            _LOGGER.error("Timeout error while requesting %s: %s", uri, exception)
        except (
            aiohttp.ClientError,
            socket.gaierror,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ) as exception:
            _LOGGER.error("Client error while requesting %s: %s", uri, exception)
        return None

    async def _login_unlocked(self) -> bool:
        """Authenticate with /API/login.php while caller holds _auth_lock."""
        payload = {
            PARAM_EMAIL: self.email,
            PARAM_PASSWORD: self._password,
            PARAM_LANGUAGE: DEFAULT_LANGUAGE,
            PARAM_PLATFORM: DEFAULT_PLATFORM,
        }
        response = await self._request(ENDPOINT_LOGIN, payload)
        if isinstance(response, dict):
            token = response.get(RESPONSE_KEY_SESSION_TOKEN)
            if isinstance(token, str) and token.strip():
                self._session_token = token.strip()
                return True

        self._session_token = None
        return False

    async def login(self) -> bool:
        """Authenticate with /API/login.php and store the session token."""
        async with self._auth_lock:
            return await self._login_unlocked()

    async def _ensure_token(self) -> str | None:
        """Return the cached session token or log in under _auth_lock."""
        async with self._auth_lock:
            if self._session_token is None and not await self._login_unlocked():
                return None
            return self._session_token

    async def _refresh_token(self, failed_token: str) -> str | None:
        """Re-login under _auth_lock unless another task already refreshed."""
        async with self._auth_lock:
            if self._session_token in (None, failed_token) and not (
                await self._login_unlocked()
            ):
                return None
            return self._session_token

    async def _clear_token_if_unchanged(self, failed_token: str) -> None:
        """Clear the cached session token if no other task replaced it."""
        async with self._auth_lock:
            if self._session_token == failed_token:
                self._session_token = None

    async def _authed_request(
        self,
        uri: str,
        data: dict[str, Any],
    ) -> Any:
        """Send an authenticated POST request, logging in and retrying on auth error."""
        token = await self._ensure_token()
        if token is None:
            return None

        response = await self._request(uri, {**data, PARAM_ACCESS_TOKEN: token})
        if _is_auth_error(response):
            new_token = await self._refresh_token(token)
            if new_token is None:
                return None
            response = await self._request(
                uri, {**data, PARAM_ACCESS_TOKEN: new_token}
            )
            if _is_auth_error(response):
                await self._clear_token_if_unchanged(new_token)

        return None if response is _HTTP_AUTH_ERROR else response

    async def _post_success(self, uri: str, data: dict[str, Any]) -> bool:
        """Execute an authenticated request and return True on Success == 'done'."""
        response = await self._authed_request(uri, data)
        return _is_success(response)

    async def _post_device_command(self, uri: str, device_name: str) -> bool:
        """Send a device-scoped command expecting Success == 'done'."""
        return await self._post_success(uri, {PARAM_DEVICE_NAME: device_name})

    async def _post_timer_id_command(
        self,
        uri: str,
        timer_id: str,
        extra_data: dict[str, str] | None = None,
    ) -> bool:
        """Send a timer-ID command expecting Success == 'done'."""
        payload: dict[str, str] = {PARAM_ID: str(timer_id)}
        if extra_data:
            payload.update(extra_data)
        return await self._post_success(uri, payload)

    @staticmethod
    def _format_api_bool(value: bool) -> str:
        """Format a boolean as the Dolphin API '1'/'0' string flag."""
        return API_BOOL_TRUE if value else API_BOOL_FALSE

    def _build_common_timer_payload(
        self,
        device_name: str,
        days: list[str],
        is_once: bool,
    ) -> dict[str, str]:
        """Build common timer payload fields shared by regular and fixed timers."""
        return {
            PARAM_DEVICE_NAME: device_name,
            PARAM_EMAIL: self.email,
            PARAM_DAY: (
                ""
                if is_once
                else DAY_SEPARATOR.join(d.strip() for d in days if d.strip())
            ),
            PARAM_IS_ONCE: self._format_api_bool(is_once),
        }

    def _build_timer_payload(
        self,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
    ) -> dict[str, str]:
        return {
            **self._build_common_timer_payload(device_name, days, is_once),
            PARAM_QUANTITY: str(quantity),
            PARAM_TIME: _normalize_time(time),
        }

    def _build_fixed_timer_payload(
        self,
        device_name: str,
        begin_time: str,
        end_time: str,
        days: list[str],
        is_once: bool,
        temperature: int,
        trigger_threshold: int,
        is_target_on_start: bool,
    ) -> dict[str, str]:
        return {
            **self._build_common_timer_payload(device_name, days, is_once),
            PARAM_APP_VERSION: DEFAULT_APP_VERSION,
            PARAM_BEGIN_TIME: _normalize_hhmm(begin_time),
            PARAM_END_TIME: _normalize_hhmm(end_time),
            PARAM_IS_TARGET_ON_START: self._format_api_bool(is_target_on_start),
            PARAM_IS_TEMPERATURE_REDUCTION: API_BOOL_FALSE,
            PARAM_MAX_SHOWERS: API_BOOL_FALSE,
            PARAM_TEMPERATURE: str(temperature),
            PARAM_TRIGGER_THRESHOLD: str(trigger_threshold),
        }

    async def _fetch_timers[T](
        self,
        uri: str,
        device_name: str,
        parser: Callable[[dict[str, Any]], T | None],
    ) -> list[T] | None:
        """Fetch and parse a timer list for a device, or None on failure."""
        response = await self._authed_request(
            uri, {PARAM_DEVICE_NAME: device_name}
        )
        if not isinstance(response, list):
            return None

        timers: list[T] = []
        for item in response:
            timer = parser(item)
            if timer is not None:
                timers.append(timer)
        return timers

    async def get_settings(self, device_name: str) -> dict[str, Any] | None:
        """Fetch device settings for a device, or None on failure."""
        response = await self._authed_request(
            ENDPOINT_GET_SETTINGS,
            {PARAM_DEVICE_NAME: device_name, PARAM_EMAIL: self.email},
        )
        if not isinstance(response, dict):
            return None
        error = _get_ci(response, RESPONSE_KEY_ERROR)
        if error and str(error).strip():
            return None
        return response

    async def enable_fixed_temperature(self, device_name: str) -> bool:
        """Enable fixed-temperature period timer mode for a device."""
        return await self._post_device_command(
            ENDPOINT_ENABLE_FIXED_TEMPERATURE, device_name
        )

    async def disable_fixed_temperature(self, device_name: str) -> bool:
        """Disable fixed-temperature period timer mode for a device."""
        return await self._post_device_command(
            ENDPOINT_DISABLE_FIXED_TEMPERATURE, device_name
        )

    async def get_timers(self, device_name: str) -> list[Timer] | None:
        """Fetch and parse all timers for a device, or None on failure."""
        return await self._fetch_timers(
            ENDPOINT_GET_TIMERS, device_name, Timer.from_dict
        )

    async def enable_timer(self, timer_id: str) -> bool:
        """Enable a timer by ID."""
        return await self._post_timer_id_command(ENDPOINT_ENABLE_TIMER, timer_id)

    async def disable_timer(self, timer_id: str) -> bool:
        """Disable a timer by ID."""
        return await self._post_timer_id_command(ENDPOINT_DISABLE_TIMER, timer_id)

    async def delete_timer(self, timer_id: str) -> bool:
        """Delete a timer by ID."""
        return await self._post_timer_id_command(ENDPOINT_DELETE_TIMER, timer_id)

    async def set_timer(
        self,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
    ) -> bool:
        """Create a new timer for a device."""
        payload = self._build_timer_payload(
            device_name, time, days, is_once, quantity
        )
        return await self._post_success(ENDPOINT_SET_TIMER, payload)

    async def edit_timer(
        self,
        timer_id: str,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
    ) -> bool:
        """Update an existing timer by ID."""
        payload = self._build_timer_payload(
            device_name, time, days, is_once, quantity
        )
        payload[PARAM_ID] = str(timer_id)
        return await self._post_success(ENDPOINT_EDIT_TIMER, payload)

    async def get_fixed_timers(
        self, device_name: str
    ) -> list[FixedTemperatureTimer] | None:
        """Fetch and parse all fixed-temperature timers for a device, or None."""
        return await self._fetch_timers(
            ENDPOINT_GET_FIXED_TIMERS,
            device_name,
            FixedTemperatureTimer.from_dict,
        )

    async def set_fixed_timer(
        self,
        device_name: str,
        begin_time: str,
        end_time: str,
        days: list[str],
        is_once: bool,
        temperature: int,
        trigger_threshold: int,
        is_target_on_start: bool,
    ) -> bool:
        """Create a new fixed-temperature timer for a device."""
        payload = self._build_fixed_timer_payload(
            device_name,
            begin_time,
            end_time,
            days,
            is_once,
            temperature,
            trigger_threshold,
            is_target_on_start,
        )
        return await self._post_success(ENDPOINT_SET_FIXED_TIMER, payload)

    async def edit_fixed_timer(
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
    ) -> bool:
        """Update an existing fixed-temperature timer by ID."""
        payload = self._build_fixed_timer_payload(
            device_name,
            begin_time,
            end_time,
            days,
            is_once,
            temperature,
            trigger_threshold,
            is_target_on_start,
        )
        payload[PARAM_ID] = str(timer_id)
        return await self._post_success(ENDPOINT_EDIT_FIXED_TIMER, payload)

    async def enable_fixed_timer(self, timer_id: str) -> bool:
        """Enable a fixed-temperature timer by ID."""
        return await self._post_timer_id_command(
            ENDPOINT_ENABLE_FIXED_TIMER,
            timer_id,
            {PARAM_APP_VERSION: DEFAULT_APP_VERSION},
        )

    async def disable_fixed_timer(self, timer_id: str) -> bool:
        """Disable a fixed-temperature timer by ID."""
        return await self._post_timer_id_command(
            ENDPOINT_DISABLE_FIXED_TIMER, timer_id
        )

    async def delete_fixed_timer(self, timer_id: str) -> bool:
        """Delete a fixed-temperature timer by ID."""
        return await self._post_timer_id_command(
            ENDPOINT_DELETE_FIXED_TIMER, timer_id
        )
