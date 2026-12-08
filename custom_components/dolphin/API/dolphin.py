import asyncio
import json
import logging
import socket
import ssl
from functools import partial
from typing import Any

import aiohttp
import certifi
from yarl import URL

from ..const import ENERGY_METER_DISABLED
from .models import Device, User

_LOGGER = logging.getLogger(__name__)

API_HOST = "api.dolphinboiler.com"
DEFAULT_REQUEST_TIMEOUT = 10.0
API_BASE_PATH = "/HA/V1"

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


class Dolphin:
    """Main class for handling connections with Dolphin."""

    host: str = API_HOST
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    session: aiohttp.client.ClientSession | None = None
    _client: aiohttp.ClientWebSocketResponse | None = None
    _close_session: bool = False
    _device: dict[str, Device] | None = None
    _user: User | None = None

    def __init__(self) -> None:
        self.ssl_context: ssl.SSLContext | None = None
        self._close_session = True

    async def create_ssl_context(self) -> None:
        """Create the SSL context asynchronously."""
        loop = asyncio.get_running_loop()
        self.ssl_context = await loop.run_in_executor(
            None, partial(ssl.create_default_context, cafile=certifi.where())
        )

    async def request(
        self,
        uri: str = "",
        method: str = "POST",
        data: dict[str, Any] | None = None,
    ) -> Any:
        url = URL.build(scheme="https", host=self.host, path=uri)

        if self.session is None:
            if self.ssl_context is None:
                await self.create_ssl_context()
            ssl_param: bool | ssl.SSLContext = (
                self.ssl_context if self.ssl_context is not None else True
            )
            conn = aiohttp.TCPConnector(ssl=ssl_param)
            self.session = aiohttp.ClientSession(connector=conn)

        try:
            async with self.session.request(
                method,
                url,
                data=data,
                timeout=aiohttp.ClientTimeout(total=self.request_timeout),
            ) as response:
                if response.status != 200:
                    _LOGGER.error(
                        "HTTP %s error while requesting %s", response.status, uri
                    )
                    return None

                response_text = await response.text("UTF-8")

                if url.path == ENDPOINT_GET_API_KEY:
                    return response_text
                return json.loads(response_text)


        except TimeoutError as exception:
            _LOGGER.error("Timeout error while requesting %s: %s", uri, exception)
        except (
            aiohttp.ClientError,
            socket.gaierror,
            json.JSONDecodeError,
        ) as exception:
            _LOGGER.error("Client error while requesting %s: %s", uri, exception)
        return None

    async def async_setup(self) -> None:
        """Set up the Dolphin integration."""
        await self.create_ssl_context()

    async def update(self, user: User) -> dict[str, Device]:
        if self._device is None:
            self._device = {}

        for device in user.device:
            device_name = device["deviceName"]
            payload = {
                "deviceName": device_name,
                "email": user.email,
                "API_Key": user.api,
            }
            response_data = await self.request(
                ENDPOINT_GET_MAIN_SCREEN_DATA, "POST", payload
            )
            if not isinstance(response_data, dict):
                raise aiohttp.ClientError(
                    f"Failed to fetch data for device {device_name}"
                )

            if device_name not in self._device:
                self._device[device_name] = Device(response_data)
            else:
                self._device[device_name] = self._device[device_name].update_from_dict(
                    response_data
                )

        return self._device

    async def getAPIKey(self, user: User, password: str) -> User:
        data = {
            "email": user.email,
            "password": password,
        }
        response_data = await self.request(ENDPOINT_GET_API_KEY, "POST", data)

        if self._user is None:
            self._user = user
        if response_data is not None:
            self._user.update_from_dict(response_data)

        return self._user

    async def getDevices(self, user: User) -> User:
        data = {
            "email": user.email,
            "API_Key": user.api,
        }
        response_data = await self.request(ENDPOINT_GET_DEVICES, "POST", data)
        if not isinstance(response_data, list):
            raise aiohttp.ClientError("Failed to fetch devices from Dolphin API")

        if self._user is None:
            self._user = user
        self._user.update_from_dict(response_data)

        return self._user

    async def turnOnManually(
        self, user: User, temperature: float | str, deviceName: str
    ) -> bool:
        data = {
            "deviceName": deviceName,
            "temperature": temperature,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(ENDPOINT_TURN_ON_MANUALLY, "POST", data)
        return response is not None

    async def turnOffManually(self, user: User, deviceName: str) -> bool:
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(ENDPOINT_TURN_OFF_MANUALLY, "POST", data)
        return response is not None

    async def enableShabbat(self, user: User, deviceName: str) -> bool:
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(ENDPOINT_ENABLE_SHABBAT, "POST", data)
        return response is not None

    async def disableShabbat(self, user: User, deviceName: str) -> bool:
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(ENDPOINT_DISABLE_SHABBAT, "POST", data)
        return response is not None

    async def isEnergyMeter(self, user: User, deviceName: str) -> str:
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(ENDPOINT_IS_ENERGY_METER, "POST", data)
        if not isinstance(response, dict) or "isEnergyMeter" not in response:
            return ENERGY_METER_DISABLED
        return str(response["isEnergyMeter"])

    async def turnOnFixedTemperature(
        self, user: User, deviceName: str, temperature: float | str
    ) -> bool:
        data = {
            "deviceName": deviceName,
            "temperature": temperature,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(ENDPOINT_SET_FIXED_TEMPERATURE, "POST", data)
        return response is not None

    async def turnOffFixedTemperature(self, user: User, deviceName: str) -> bool:
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        response = await self.request(
            ENDPOINT_TURN_OFF_FIXED_TEMPERATURE, "POST", data
        )
        return response is not None

    async def disconnect(self) -> None:
        """Disconnect from the WebSocket of a Dolphin device."""
        if not self._client or self._client.closed:
            return

        await self._client.close()

    async def close(self) -> None:
        """Close open client session and resources."""
        if self.session:
            await self.session.close()
        self.session = None
        _LOGGER.info("Session closed successfully")

    async def __aenter__(self):
        """Async enter."""
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Async exit."""
        await self.close()
