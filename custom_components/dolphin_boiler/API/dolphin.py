"""HA Endpoint HTTP API client for Dolphin Cloud."""

from __future__ import annotations

import json
import logging
import socket
from http import HTTPStatus
from typing import Any

import aiohttp
from aiohttp.hdrs import METH_POST
from homeassistant.exceptions import HomeAssistantError
from yarl import URL

from ..const import API_AUTH_FAILED, ENERGY_METER_DISABLED, ENERGY_METER_ENABLED
from .models import Device, User

_LOGGER = logging.getLogger(__name__)

API_SCHEME = "https"
API_HOST = "api.dolphinboiler.com"
API_ENCODING = "UTF-8"
DEFAULT_REQUEST_TIMEOUT = 10.0
API_BASE_PATH = "/HA/V1"

PARAM_DEVICE_NAME = "deviceName"
PARAM_EMAIL = "email"
PARAM_API_KEY = "API_Key"
PARAM_PASSWORD = "password"
PARAM_TEMPERATURE = "temperature"
RESPONSE_KEY_IS_ENERGY_METER = "isEnergyMeter"
API_ERROR_AUTH_FAILURE = "Authentication failure"

ENDPOINT_GET_API_KEY = f"{API_BASE_PATH}/getAPIkey.php"
ENDPOINT_GET_DEVICES = f"{API_BASE_PATH}/getDevices.php"
ENDPOINT_GET_MAIN_SCREEN_DATA = f"{API_BASE_PATH}/getMainScreenData.php"
ENDPOINT_IS_ENERGY_METER = f"{API_BASE_PATH}/isEnergyMeter.php"
ENDPOINT_TURN_ON_MANUALLY = f"{API_BASE_PATH}/turnOnManually.php"
ENDPOINT_TURN_OFF_MANUALLY = f"{API_BASE_PATH}/turnOffManually.php"
ENDPOINT_ENABLE_SHABBAT = f"{API_BASE_PATH}/enableShabbat.php"
ENDPOINT_DISABLE_SHABBAT = f"{API_BASE_PATH}/disableShabbat.php"
ENDPOINT_SET_FIXED_TEMPERATURE = f"{API_BASE_PATH}/setFixedTemperature.php"
ENDPOINT_TURN_OFF_FIXED_TEMPERATURE = f"{API_BASE_PATH}/turnOffFixedTemperature.php"


class DolphinError(HomeAssistantError):
    """Generic Dolphin API error."""


class DolphinConnectionError(DolphinError):
    """Dolphin cloud could not be reached or returned an HTTP error."""


class DolphinAuthError(DolphinError):
    """Dolphin cloud rejected the API key or login credentials."""


class DolphinLoginError(DolphinAuthError):
    """Dolphin cloud explicitly rejected the username or password."""


class DolphinResponseError(DolphinError):
    """Dolphin cloud returned an API error or unexpected/unreadable payload."""


class Dolphin:
    """Main class for handling connections with Dolphin."""

    host: str = API_HOST
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session: aiohttp.ClientSession = session
        self._device: dict[str, Device] | None = None
        self._user: User | None = None

    async def _send_request(
        self,
        method: str,
        url: URL,
        data: dict[str, Any] | None,
    ) -> str:
        """Execute an HTTP request and return the decoded response body."""
        try:
            async with self.session.request(
                method,
                url,
                data=data,
                timeout=aiohttp.ClientTimeout(total=self.request_timeout),
            ) as response:
                if response.status != HTTPStatus.OK:
                    raise DolphinConnectionError(
                        f"HTTP {response.status} error while requesting {url.path}"
                    )
                try:
                    return await response.text(API_ENCODING)
                except UnicodeDecodeError as err:
                    raise DolphinResponseError(
                        f"Could not decode response from {url.path}: {err}"
                    ) from err
        except (TimeoutError, aiohttp.ClientError, socket.gaierror) as err:
            raise DolphinConnectionError(
                f"Error while requesting {url.path}: {err}"
            ) from err

    def _parse_response(
        self,
        uri: str,
        text: str,
        *,
        expect_json: bool,
    ) -> Any:
        """Parse response body as raw text or JSON for the endpoint."""
        stripped = text.strip()
        if uri == ENDPOINT_GET_API_KEY or not expect_json:
            return stripped
        if not stripped:
            raise DolphinResponseError(
                f"Empty JSON response while requesting {uri}"
            )
        try:
            result = json.loads(stripped)
        except json.JSONDecodeError as err:
            raise DolphinResponseError(
                f"Invalid JSON response while requesting {uri}: {err}"
            ) from err
        if isinstance(result, dict) and (error := result.get("Error")):
            if error == API_ERROR_AUTH_FAILURE:
                raise DolphinAuthError(f"API key rejected by {uri}")
            raise DolphinResponseError(f"Error from {uri}: {error}")
        return result

    async def request(
        self,
        uri: str = "",
        method: str = METH_POST,
        data: dict[str, Any] | None = None,
        *,
        expect_json: bool = True,
    ) -> Any:
        """Send a request to the Dolphin API and parse the response."""
        url = URL.build(scheme=API_SCHEME, host=self.host, path=uri)
        response_text = await self._send_request(method, url, data)
        return self._parse_response(uri, response_text, expect_json=expect_json)

    async def login(self, email: str, password: str) -> User:
        """Authenticate with email and password and fetch user devices."""
        user = User()
        user.email = email
        await self.getAPIKey(user, password)
        await self.getDevices(user)
        self._user = user
        return user

    async def update(self, user: User) -> dict[str, Device]:
        """Fetch latest state for all devices belonging to the user."""
        if self._device is None:
            self._device = {}

        errors: dict[str, DolphinResponseError] = {}
        known_names = {device[PARAM_DEVICE_NAME] for device in user.device}

        for device in user.device:
            device_name = device[PARAM_DEVICE_NAME]
            payload = self._device_payload(user, device_name)
            try:
                response_data = await self.request(
                    ENDPOINT_GET_MAIN_SCREEN_DATA,
                    METH_POST,
                    payload,
                )
                if not isinstance(response_data, dict):
                    raise DolphinResponseError(
                        f"Failed to fetch data for device {device_name}"
                    )
            except DolphinResponseError as err:
                errors[device_name] = err
                continue

            errors.pop(device_name, None)

            if response_data == {}:
                _LOGGER.debug(
                    "No data received for device %s, keeping last known state",
                    device_name,
                )

            if device_name not in self._device:
                self._device[device_name] = Device(response_data)
            else:
                known = self._device[device_name]
                if not known.online:
                    _LOGGER.info("Boiler %s is online again", device_name)
                    known.online = True
                known.update_from_dict(response_data)

        if errors and len(errors) == len(known_names):
            raise next(iter(errors.values()))

        for device_name, device_err in errors.items():
            offline = self._device.setdefault(device_name, Device({}))
            if offline.online:
                _LOGGER.info("Boiler %s is offline: %s", device_name, device_err)
                offline.online = False

        for device_name, known in self._device.items():
            if device_name not in known_names:
                known.online = False

        return self._device

    async def getAPIKey(self, user: User, password: str) -> User:
        """Authenticate and store the API key on the user object."""
        data = {
            PARAM_EMAIL: user.email,
            PARAM_PASSWORD: password,
        }
        api_key = await self.request(
            ENDPOINT_GET_API_KEY,
            METH_POST,
            data,
            expect_json=False,
        )
        if not isinstance(api_key, str) or not api_key or api_key.startswith("<"):
            raise DolphinResponseError("Unexpected API key response from Dolphin API")
        if api_key == API_AUTH_FAILED:
            raise DolphinLoginError("Invalid username or password")

        user.update_from_dict(api_key)
        self._user = user
        return user

    async def getDevices(self, user: User) -> User:
        """Fetch devices for an authenticated user."""
        if user.api is None:
            raise DolphinAuthError("Not logged in")
        data = {
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }
        response_data = await self.request(ENDPOINT_GET_DEVICES, METH_POST, data)
        if not isinstance(response_data, list) or not all(
            isinstance(item, dict)
            and isinstance((name := item.get(PARAM_DEVICE_NAME)), str)
            and bool(name.strip())
            for item in response_data
        ):
            raise DolphinResponseError("Unexpected device list response")

        user.device = list(response_data)
        self._user = user
        return user

    def _device_payload(
        self,
        user: User,
        device_name: str,
        **extra: Any,
    ) -> dict[str, Any]:
        """Build standard device command payload."""
        if user.api is None:
            raise DolphinAuthError("Not logged in")
        payload: dict[str, Any] = {
            PARAM_DEVICE_NAME: device_name,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }
        payload.update(extra)
        return payload

    async def _post_command(
        self,
        endpoint: str,
        payload: dict[str, Any],
    ) -> None:
        """Send a command mutation endpoint expecting a JSON 200 OK response."""
        await self.request(endpoint, METH_POST, payload, expect_json=True)

    async def turnOnManually(
        self,
        user: User,
        temperature: float | str,
        deviceName: str,
    ) -> None:
        """Turn on manual heating to the target temperature."""
        await self._post_command(
            ENDPOINT_TURN_ON_MANUALLY,
            self._device_payload(
                user,
                deviceName,
                **{PARAM_TEMPERATURE: temperature},
            ),
        )

    async def turnOffManually(self, user: User, deviceName: str) -> None:
        """Turn off manual heating."""
        await self._post_command(
            ENDPOINT_TURN_OFF_MANUALLY,
            self._device_payload(user, deviceName),
        )

    async def enableShabbat(self, user: User, deviceName: str) -> None:
        """Enable Shabbat mode on the device."""
        await self._post_command(
            ENDPOINT_ENABLE_SHABBAT,
            self._device_payload(user, deviceName),
        )

    async def disableShabbat(self, user: User, deviceName: str) -> None:
        """Disable Shabbat mode on the device."""
        await self._post_command(
            ENDPOINT_DISABLE_SHABBAT,
            self._device_payload(user, deviceName),
        )

    async def isEnergyMeter(self, user: User, deviceName: str) -> str:
        """Check whether the device has an energy meter enabled."""
        response = await self.request(
            ENDPOINT_IS_ENERGY_METER,
            METH_POST,
            self._device_payload(user, deviceName),
        )
        if not isinstance(response, dict):
            raise DolphinResponseError("Unexpected energy meter response")
        if str(response.get(RESPONSE_KEY_IS_ENERGY_METER)) == ENERGY_METER_ENABLED:
            return ENERGY_METER_ENABLED
        return ENERGY_METER_DISABLED

    async def turnOnFixedTemperature(
        self,
        user: User,
        deviceName: str,
        temperature: float | str,
    ) -> None:
        """Enable fixed temperature mode at the given temperature."""
        await self._post_command(
            ENDPOINT_SET_FIXED_TEMPERATURE,
            self._device_payload(
                user,
                deviceName,
                **{PARAM_TEMPERATURE: temperature},
            ),
        )

    async def turnOffFixedTemperature(self, user: User, deviceName: str) -> None:
        """Disable fixed temperature mode."""
        await self._post_command(
            ENDPOINT_TURN_OFF_FIXED_TEMPERATURE,
            self._device_payload(user, deviceName),
        )
