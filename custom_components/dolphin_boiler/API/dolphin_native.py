"""Async HTTP client for Dolphin native mobile API (/API/*)."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from http import HTTPStatus
from typing import Any

import aiohttp
from aiohttp.hdrs import METH_POST
from yarl import URL

from .dolphin import DolphinAuthError
from .models import (
    TIMER_DEFAULT_PASSTHROUGH_VALUE,
    FixedTemperatureTimer,
    Timer,
)
from .timer_api import (
    ENDPOINT_DELETE_FIXED_TIMER as ENDPOINT_DELETE_FIXED_TIMER,
)
from .timer_api import (
    ENDPOINT_DELETE_TIMER as ENDPOINT_DELETE_TIMER,
)
from .timer_api import (
    ENDPOINT_DISABLE_FIXED_TIMER as ENDPOINT_DISABLE_FIXED_TIMER,
)
from .timer_api import (
    ENDPOINT_DISABLE_TIMER as ENDPOINT_DISABLE_TIMER,
)
from .timer_api import (
    ENDPOINT_EDIT_FIXED_TIMER as ENDPOINT_EDIT_FIXED_TIMER,
)
from .timer_api import (
    ENDPOINT_EDIT_TIMER as ENDPOINT_EDIT_TIMER,
)
from .timer_api import (
    ENDPOINT_ENABLE_FIXED_TIMER as ENDPOINT_ENABLE_FIXED_TIMER,
)
from .timer_api import (
    ENDPOINT_ENABLE_TIMER as ENDPOINT_ENABLE_TIMER,
)
from .timer_api import (
    ENDPOINT_GET_FIXED_TIMERS as ENDPOINT_GET_FIXED_TIMERS,
)
from .timer_api import (
    ENDPOINT_GET_TIMERS as ENDPOINT_GET_TIMERS,
)
from .timer_api import (
    ENDPOINT_SET_FIXED_TIMER as ENDPOINT_SET_FIXED_TIMER,
)
from .timer_api import (
    ENDPOINT_SET_TIMER as ENDPOINT_SET_TIMER,
)
from .timer_api import (
    NATIVE_API_BASE_PATH,
    PARAM_DEVICE_NAME,
    PARAM_EMAIL,
    PARAM_ID,
    FixedTimerApi,
    RegularTimerApi,
)
from .timer_api import (
    _normalize_hhmm as _normalize_hhmm,
)
from .timer_api import (
    _normalize_time as _normalize_time,
)

_LOGGER = logging.getLogger(__name__)

API_SCHEME = "https"
API_HOST = "api.dolphinboiler.com"
API_ENCODING = "UTF-8"
DEFAULT_REQUEST_TIMEOUT = 10.0

PARAM_PASSWORD = "password"
PARAM_LANGUAGE = "language"
PARAM_PLATFORM = "platform"
PARAM_ACCESS_TOKEN = "accessToken"

RESPONSE_KEY_ERROR = "Error"
RESPONSE_KEY_SUCCESS = "Success"
RESPONSE_KEY_SESSION_TOKEN = "sessionToken"

DEFAULT_LANGUAGE = "english"
DEFAULT_PLATFORM = "ios"
RESPONSE_SUCCESS_DONE = "done"
AUTH_ERROR_KEYWORDS = ("auth", "token", "session", "expired")

ENDPOINT_LOGIN = f"{NATIVE_API_BASE_PATH}/login.php"
ENDPOINT_GET_SETTINGS = f"{NATIVE_API_BASE_PATH}/getSettings.php"
ENDPOINT_ENABLE_FIXED_TEMPERATURE = (
    f"{NATIVE_API_BASE_PATH}/enableFixedTemperature.php"
)
ENDPOINT_DISABLE_FIXED_TEMPERATURE = (
    f"{NATIVE_API_BASE_PATH}/disableFixedTemperature.php"
)

_HTTP_AUTH_ERROR = object()


class DolphinNativeAuthError(DolphinAuthError):
    """Dolphin native mobile API rejected the credentials."""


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
        self._auth_failed: bool = False
        self._auth_error: str | None = None
        self._auth_lock: asyncio.Lock = asyncio.Lock()
        self.timers = RegularTimerApi(self)
        self.fixed_timers = FixedTimerApi(self)

    @property
    def session_token(self) -> str | None:
        """Return the active native API session token, if authenticated."""
        return self._session_token

    async def login(self) -> bool:
        """Authenticate with /API/login.php and store the session token."""
        async with self._auth_lock:
            self._auth_failed = False
            self._auth_error = None
            return await self._login_unlocked()

    async def get_settings(self, device_name: str) -> dict[str, Any] | None:
        """Fetch device settings for a device, or None on failure."""
        response = await self._authed_request(
            ENDPOINT_GET_SETTINGS,
            {PARAM_DEVICE_NAME: device_name, PARAM_EMAIL: self.email},
        )
        if not isinstance(response, dict):
            return None
        error = _get_case_insensitive(response, RESPONSE_KEY_ERROR)
        if error and str(error).strip():
            return None
        return response

    async def enable_fixed_temperature(self, device_name: str) -> bool:
        """Enable fixed-temperature period timer mode for a device."""
        return await self._post_device_command(
            ENDPOINT_ENABLE_FIXED_TEMPERATURE,
            device_name,
        )

    async def disable_fixed_temperature(self, device_name: str) -> bool:
        """Disable fixed-temperature period timer mode for a device."""
        return await self._post_device_command(
            ENDPOINT_DISABLE_FIXED_TEMPERATURE,
            device_name,
        )

    async def get_timers(self, device_name: str) -> list[Timer] | None:
        """Fetch and parse all timers for a device, or None on failure."""
        return await self.timers.get_all(device_name)

    async def enable_timer(self, timer_id: str) -> bool:
        """Enable a timer by ID."""
        return await self.timers.enable(timer_id)

    async def disable_timer(self, timer_id: str) -> bool:
        """Disable a timer by ID."""
        return await self.timers.disable(timer_id)

    async def delete_timer(self, timer_id: str) -> bool:
        """Delete a timer by ID."""
        return await self.timers.delete(timer_id)

    async def set_timer(
        self,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
        label: str = "",
    ) -> bool:
        """Create a new timer for a device."""
        return await self.timers.set(
            device_name,
            time,
            days,
            is_once,
            quantity,
            label,
        )

    async def edit_timer(
        self,
        timer_id: str,
        device_name: str,
        time: str,
        days: list[str],
        is_once: bool,
        quantity: int,
        label: str = "",
    ) -> bool:
        """Update an existing timer by ID."""
        return await self.timers.edit(
            timer_id,
            device_name,
            time,
            days,
            is_once,
            quantity,
            label,
        )

    async def get_fixed_timers(
        self,
        device_name: str,
    ) -> list[FixedTemperatureTimer] | None:
        """Fetch and parse all fixed-temperature timers for a device, or None."""
        return await self.fixed_timers.get_all(device_name)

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
        label: str = "",
    ) -> bool:
        """Create a new fixed-temperature timer for a device."""
        return await self.fixed_timers.set(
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
        label: str = "",
        *,
        is_temperature_reduction: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
        max_showers: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
    ) -> bool:
        """Update an existing fixed-temperature timer by ID."""
        return await self.fixed_timers.edit(
            timer_id,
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

    async def enable_fixed_timer(self, timer_id: str) -> bool:
        """Enable a fixed-temperature timer by ID."""
        return await self.fixed_timers.enable(timer_id)

    async def disable_fixed_timer(self, timer_id: str) -> bool:
        """Disable a fixed-temperature timer by ID."""
        return await self.fixed_timers.disable(timer_id)

    async def delete_fixed_timer(self, timer_id: str) -> bool:
        """Delete a fixed-temperature timer by ID."""
        return await self.fixed_timers.delete(timer_id)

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
                "HTTP %s error while requesting %s",
                response.status,
                uri,
            )
            return None

        response_text = await response.text(API_ENCODING)
        parsed = json.loads(response_text)
        if isinstance(parsed, dict):
            error = _get_case_insensitive(parsed, RESPONSE_KEY_ERROR)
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
            _LOGGER.error(
                "Timeout error while requesting %s: %s",
                uri,
                exception,
            )
        except (
            aiohttp.ClientError,
            socket.gaierror,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ) as exception:
            _LOGGER.error(
                "Client error while requesting %s: %s",
                uri,
                exception,
            )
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
        if response is _HTTP_AUTH_ERROR:
            self._session_token = None
            self._auth_failed = True
            self._auth_error = "Dolphin native API rejected credentials"
            raise DolphinNativeAuthError(self._auth_error)

        if isinstance(response, dict):
            token = response.get(RESPONSE_KEY_SESSION_TOKEN)
            if isinstance(token, str) and token.strip():
                self._session_token = token.strip()
                self._auth_failed = False
                self._auth_error = None
                return True

            error = _get_case_insensitive(response, RESPONSE_KEY_ERROR)
            if error and str(error).strip():
                self._session_token = None
                self._auth_failed = True
                self._auth_error = (
                    f"Dolphin native API login rejected: {str(error).strip()}"
                )
                raise DolphinNativeAuthError(self._auth_error)

        self._session_token = None
        return False

    async def _ensure_token(self) -> str | None:
        """Return the cached session token or log in under _auth_lock."""
        async with self._auth_lock:
            if self._auth_failed:
                raise DolphinNativeAuthError(
                    self._auth_error
                    or "Dolphin native API credentials were rejected"
                )
            if self._session_token is None and not await self._login_unlocked():
                return None
            return self._session_token

    async def _refresh_token(self, failed_token: str) -> str | None:
        """Re-login under _auth_lock unless another task already refreshed."""
        async with self._auth_lock:
            if self._auth_failed:
                raise DolphinNativeAuthError(
                    self._auth_error
                    or "Dolphin native API credentials were rejected"
                )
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
                uri,
                {**data, PARAM_ACCESS_TOKEN: new_token},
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


def _get_case_insensitive(data: dict[str, Any], key: str) -> Any:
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
    error = _get_case_insensitive(response, RESPONSE_KEY_ERROR)
    if not error:
        return False
    error_lower = str(error).lower()
    return any(keyword in error_lower for keyword in AUTH_ERROR_KEYWORDS)


def _is_success(response: Any) -> bool:
    """Return True when response is a dict with Success == 'done'."""
    if not isinstance(response, dict):
        return False
    success = _get_case_insensitive(response, RESPONSE_KEY_SUCCESS)
    return (
        success is not None
        and str(success).strip().lower() == RESPONSE_SUCCESS_DONE
    )
