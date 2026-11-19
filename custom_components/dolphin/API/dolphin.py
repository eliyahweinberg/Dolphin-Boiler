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

from .models import Device, User

_LOGGER = logging.getLogger(__name__)


class Dolphin:
    """Main class for handling connections with Dolphin."""

    host: str = "api.dolphinboiler.com"
    request_timeout: float = 10.0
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
            ssl_param: bool | ssl.SSLContext = (
                self.ssl_context if self.ssl_context is not None else True
            )
            conn = aiohttp.TCPConnector(ssl=ssl_param)
            self.session = aiohttp.ClientSession(connector=conn)

        try:
            response = await self.session.request(method, url, data=data)
            response_text = await response.text("UTF-8")

            if "getAPIkey" not in url.path:
                return json.loads(response_text)
            return response_text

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
                "/HA/V1/getMainScreenData.php", "POST", payload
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
        response_data = await self.request("/HA/V1/getAPIkey.php", "POST", data)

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
        response_data = await self.request("/HA/V1//getDevices.php", "POST", data)

        if self._user is None:
            self._user = user
        if response_data is not None:
            self._user.update_from_dict(response_data)

        return self._user

    async def turnOnManually(self, user: User, temperature: float | str, deviceName: str):
        data = {
            "deviceName": deviceName,
            "temperature": temperature,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/turnOnManually.php", "POST", data)):
            pass

    async def turnOffManually(self, user: User, deviceName: str):
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/turnOffManually.php", "POST", data)):
            pass

    async def enableShabbat(self, user: User, deviceName: str):
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/enableShabbat.php", "POST", data)):
            pass

    async def disableShabbat(self, user: User, deviceName: str):
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/disableShabbat.php", "POST", data)):
            pass

    async def isEnergyMeter(self, user: User, deviceName: str):
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/isEnergyMeter.php", "POST", data)):
            return 0
        return data['isEnergyMeter']

    async def turnOnFixedTemperature(self, user: User, deviceName: str, temperature: float | str):
        data = {
            "deviceName": deviceName,
            "temperature": temperature,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/setFixedTemperature.php", "POST", data)):
            pass

    async def turnOffFixedTemperature(self, user: User, deviceName: str):
        data = {
            "deviceName": deviceName,
            "email": user.email,
            "API_Key": user.api,
        }

        if not (data := await self.request("/HA/V1/turnOffFixedTemperature.php", "POST", data)):
            pass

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
