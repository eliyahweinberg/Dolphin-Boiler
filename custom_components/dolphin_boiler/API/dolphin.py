import json
import logging
import socket
from http import HTTPStatus
from typing import Any

import aiohttp
from aiohttp.hdrs import METH_POST
from yarl import URL

from ..const import ENERGY_METER_DISABLED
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

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session: aiohttp.ClientSession = session
        self._device: dict[str, Device] | None = None
        self._user: User | None = None

    async def request(
        self,
        uri: str = "",
        method: str = METH_POST,
        data: dict[str, Any] | None = None,
    ) -> Any:
        url = URL.build(scheme=API_SCHEME, host=self.host, path=uri)

        try:
            async with self.session.request(
                method,
                url,
                data=data,
                timeout=aiohttp.ClientTimeout(total=self.request_timeout),
            ) as response:
                if response.status != HTTPStatus.OK:
                    _LOGGER.error(
                        "HTTP %s error while requesting %s",
                        response.status,
                        uri,
                    )
                    return None

                response_text = await response.text(API_ENCODING)

                if url.path == ENDPOINT_GET_API_KEY:
                    return response_text
                return json.loads(response_text)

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
        ) as exception:
            _LOGGER.error(
                "Client error while requesting %s: %s",
                uri,
                exception,
            )
        return None

    async def update(self, user: User) -> dict[str, Device]:
        if self._device is None:
            self._device = {}

        for device in user.device:
            device_name = device[PARAM_DEVICE_NAME]
            payload = {
                PARAM_DEVICE_NAME: device_name,
                PARAM_EMAIL: user.email,
                PARAM_API_KEY: user.api,
            }
            response_data = await self.request(
                ENDPOINT_GET_MAIN_SCREEN_DATA,
                METH_POST,
                payload,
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
            PARAM_EMAIL: user.email,
            PARAM_PASSWORD: password,
        }
        response_data = await self.request(ENDPOINT_GET_API_KEY, METH_POST, data)

        if self._user is None:
            self._user = user
        if response_data is not None:
            self._user.update_from_dict(response_data)

        return self._user

    async def getDevices(self, user: User) -> User:
        data = {
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }
        response_data = await self.request(ENDPOINT_GET_DEVICES, METH_POST, data)
        if not isinstance(response_data, list):
            raise aiohttp.ClientError("Failed to fetch devices from Dolphin API")

        if self._user is None:
            self._user = user
        self._user.update_from_dict(response_data)

        return self._user

    async def turnOnManually(
        self,
        user: User,
        temperature: float | str,
        deviceName: str,
    ) -> bool:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_TEMPERATURE: temperature,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(ENDPOINT_TURN_ON_MANUALLY, METH_POST, data)
        return response is not None

    async def turnOffManually(self, user: User, deviceName: str) -> bool:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(ENDPOINT_TURN_OFF_MANUALLY, METH_POST, data)
        return response is not None

    async def enableShabbat(self, user: User, deviceName: str) -> bool:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(ENDPOINT_ENABLE_SHABBAT, METH_POST, data)
        return response is not None

    async def disableShabbat(self, user: User, deviceName: str) -> bool:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(ENDPOINT_DISABLE_SHABBAT, METH_POST, data)
        return response is not None

    async def isEnergyMeter(self, user: User, deviceName: str) -> str:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(ENDPOINT_IS_ENERGY_METER, METH_POST, data)
        if (
            not isinstance(response, dict)
            or RESPONSE_KEY_IS_ENERGY_METER not in response
        ):
            return ENERGY_METER_DISABLED
        return str(response[RESPONSE_KEY_IS_ENERGY_METER])

    async def turnOnFixedTemperature(
        self,
        user: User,
        deviceName: str,
        temperature: float | str,
    ) -> bool:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_TEMPERATURE: temperature,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(
            ENDPOINT_SET_FIXED_TEMPERATURE,
            METH_POST,
            data,
        )
        return response is not None

    async def turnOffFixedTemperature(self, user: User, deviceName: str) -> bool:
        data = {
            PARAM_DEVICE_NAME: deviceName,
            PARAM_EMAIL: user.email,
            PARAM_API_KEY: user.api,
        }

        response = await self.request(
            ENDPOINT_TURN_OFF_FIXED_TEMPERATURE,
            METH_POST,
            data,
        )
        return response is not None
