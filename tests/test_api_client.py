"""Unit tests for the Dolphin async HTTP API client."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from custom_components.dolphin.API.dolphin import Dolphin
from custom_components.dolphin.API.models import Device, User
from tests.conftest import FakeClientResponse, FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    AUTH_FAILED_BODY,
    DEVICE_ID_PRIMARY,
    DEVICE_ID_SECONDARY,
    HTML_ERROR_BODY,
    MALFORMED_JSON_BODY,
    TEST_API_KEY,
    TEST_PASSWORD,
    TEST_USERNAME,
    make_energy_meter_payload,
    make_main_screen_data,
    make_multi_devices_payload,
)


def _authenticated_user(
    devices: list[dict[str, str]] | None = None,
) -> User:
    user = User(TEST_API_KEY)
    user.email = TEST_USERNAME
    if devices is not None:
        user.device = devices
    else:
        user.device = [{"deviceName": DEVICE_ID_PRIMARY, "nickname": "Master Boiler"}]
    return user


class TestSSLAndSessionLifecycle:
    """Tests for SSL context creation, session reuse, and lifecycle."""

    async def test_async_setup_creates_ssl_context_via_executor(self) -> None:
        client = Dolphin()
        loop = asyncio.get_running_loop()

        with patch.object(
            loop, "run_in_executor", wraps=loop.run_in_executor
        ) as spy_executor:
            await client.async_setup()

        assert spy_executor.call_count == 1
        assert isinstance(client.ssl_context, ssl.SSLContext)
        await client.close()

    async def test_request_lazily_creates_ssl_context_and_reuses_session(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        async with Dolphin() as client:
            assert client.ssl_context is None
            assert client.session is None

            first = await client.request(
                API_ENDPOINTS["get_api_key"],
                "POST",
                {"email": TEST_USERNAME, "password": TEST_PASSWORD},
            )
            assert first == TEST_API_KEY
            assert isinstance(client.ssl_context, ssl.SSLContext)
            first_session = client.session
            assert first_session is not None

            with patch.object(
                client, "create_ssl_context", new_callable=AsyncMock
            ) as mock_ssl:
                second = await client.request(
                    API_ENDPOINTS["get_devices"],
                    "POST",
                    {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
                )
            assert isinstance(second, list)
            mock_ssl.assert_not_awaited()
            assert client.session is first_session

        assert client.session is None

    async def test_request_skips_lazy_ssl_creation_when_setup_called(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        async with Dolphin() as client:
            await client.async_setup()
            with patch.object(
                client, "create_ssl_context", new_callable=AsyncMock
            ) as mock_ssl:
                result = await client.request(
                    API_ENDPOINTS["get_api_key"],
                    "POST",
                    {"email": TEST_USERNAME, "password": TEST_PASSWORD},
                )
            assert result == TEST_API_KEY
            mock_ssl.assert_not_awaited()

    async def test_request_falls_back_to_ssl_true_if_context_remains_none(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        async with Dolphin() as client:
            with (
                patch.object(client, "create_ssl_context", new_callable=AsyncMock),
                patch(
                    "custom_components.dolphin.API.dolphin.aiohttp.TCPConnector",
                    wraps=aiohttp.TCPConnector,
                ) as spy_connector,
            ):
                result = await client.request(
                    API_ENDPOINTS["get_api_key"],
                    "POST",
                    {"email": TEST_USERNAME, "password": TEST_PASSWORD},
                )
            assert result == TEST_API_KEY
            spy_connector.assert_called_once_with(ssl=True)

    async def test_request_builds_https_url_and_applies_timeout(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        async with Dolphin() as client:
            client.request_timeout = 15.0
            await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )

        assert len(fake_dolphin_cloud.calls) == 1
        call = fake_dolphin_cloud.calls[0]
        assert call.method == "POST"
        assert call.url == "https://api.dolphinboiler.com/HA/V1/getDevices.php"
        assert isinstance(call.timeout, aiohttp.ClientTimeout)
        assert call.timeout.total == 15.0

    async def test_close_is_idempotent_when_no_session(self) -> None:
        client = Dolphin()
        assert client.session is None
        await client.close()
        assert client.session is None

    async def test_disconnect_handles_none_closed_and_open_websocket(self) -> None:
        client = Dolphin()

        # No websocket client
        await client.disconnect()

        # Already closed websocket client
        closed_ws = MagicMock(spec=aiohttp.ClientWebSocketResponse)
        closed_ws.closed = True
        closed_ws.close = AsyncMock()
        client._client = closed_ws
        await client.disconnect()
        closed_ws.close.assert_not_awaited()

        # Open websocket client
        open_ws = MagicMock(spec=aiohttp.ClientWebSocketResponse)
        open_ws.closed = False
        open_ws.close = AsyncMock()
        client._client = open_ws
        await client.disconnect()
        open_ws.close.assert_awaited_once()

    async def test_context_manager_closes_session_on_exception(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        client = Dolphin()
        with pytest.raises(RuntimeError, match="boom"):
            async with client:
                await client.request(
                    API_ENDPOINTS["get_api_key"],
                    "POST",
                    {"email": TEST_USERNAME, "password": TEST_PASSWORD},
                )
                assert client.session is not None
                raise RuntimeError("boom")
        assert client.session is None


class TestRequestErrorHandling:
    """Tests for HTTP status errors, network exceptions, and malformed JSON."""

    @pytest.mark.parametrize("status_code", [400, 404, 500, 502, 503])
    async def test_non_200_status_returns_none(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        status_code: int,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (status_code, HTML_ERROR_BODY),
        )
        async with Dolphin() as client:
            result = await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )
        assert result is None

    @pytest.mark.parametrize(
        "exc",
        [
            TimeoutError("request timed out"),
            aiohttp.ClientConnectionError("connection refused"),
            socket.gaierror("DNS lookup failed"),
        ],
    )
    async def test_transport_exceptions_return_none(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        exc: BaseException,
    ) -> None:
        fake_dolphin_cloud.global_error = exc
        async with Dolphin() as client:
            result = await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )
        assert result is None

    async def test_malformed_json_returns_none(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (200, MALFORMED_JSON_BODY),
        )
        async with Dolphin() as client:
            result = await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )
        assert result is None

    async def test_get_api_key_returns_raw_text_without_json_parsing(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            FakeClientResponse(200, "plain-raw-token"),
        )
        async with Dolphin() as client:
            result = await client.request(
                API_ENDPOINTS["get_api_key"],
                "POST",
                {"email": TEST_USERNAME, "password": TEST_PASSWORD},
            )
        assert result == "plain-raw-token"

    @pytest.mark.parametrize(
        ("status_code", "body", "expected_result"),
        [
            (
                200,
                json.dumps([{"deviceName": DEVICE_ID_PRIMARY}]),
                [{"deviceName": DEVICE_ID_PRIMARY}],
            ),
            (500, HTML_ERROR_BODY, None),
            (200, MALFORMED_JSON_BODY, None),
        ],
    )
    async def test_request_closes_response_on_200_and_non_200(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        status_code: int,
        body: str,
        expected_result: object,
    ) -> None:
        response = FakeClientResponse(status_code, body)
        fake_dolphin_cloud.set_error(API_ENDPOINTS["get_devices"], response)

        async with Dolphin() as client:
            result = await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )

        assert result == expected_result
        assert response.closed is True


class TestAuthAndDeviceDiscovery:
    """Tests for getAPIKey, getDevices, and update endpoints."""

    async def test_get_api_key_success_and_subsequent_user_reuse(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        user = User()
        user.email = TEST_USERNAME

        async with Dolphin() as client:
            returned = await client.getAPIKey(user, TEST_PASSWORD)
            assert returned is user
            assert user.api == TEST_API_KEY

            # Second call hits the `self._user is not None` branch
            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["get_api_key"], (200, AUTH_FAILED_BODY)
            )
            returned_again = await client.getAPIKey(User(), "wrong")
            assert returned_again is user
            assert user.api == "failed"

    async def test_get_api_key_network_failure_leaves_api_none(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"], TimeoutError("timeout")
        )
        user = User()
        user.email = TEST_USERNAME

        async with Dolphin() as client:
            returned = await client.getAPIKey(user, TEST_PASSWORD)

        assert returned is user
        assert user.api is None

    async def test_get_api_key_html_body_marks_user_failed(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"], (200, HTML_ERROR_BODY)
        )
        user = User()
        user.email = TEST_USERNAME

        async with Dolphin() as client:
            await client.getAPIKey(user, TEST_PASSWORD)

        assert user.api == "failed"

    async def test_get_devices_success_and_user_reuse(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        user = _authenticated_user(devices=[])

        async with Dolphin() as client:
            returned = await client.getDevices(user)
            assert returned is user
            assert len(user.device) == 2
            assert user.device[0]["deviceName"] == DEVICE_ID_PRIMARY
            assert user.device[1]["deviceName"] == DEVICE_ID_SECONDARY

            # Second call exercises `self._user is not None`
            returned_again = await client.getDevices(user)
            assert returned_again is user

        calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_devices"])
        assert len(calls) == 2
        assert calls[0].path == "/HA/V1/getDevices.php"
        assert calls[0].data == {"email": TEST_USERNAME, "API_Key": TEST_API_KEY}

    @pytest.mark.parametrize(
        "override",
        [
            (500, "Server Error"),
            (200, json.dumps({"error": "unauthorized"})),
            aiohttp.ClientConnectionError("offline"),
        ],
    )
    async def test_get_devices_non_list_raises_client_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user(devices=[])

        async with Dolphin() as client:
            with pytest.raises(aiohttp.ClientError, match="Failed to fetch devices"):
                await client.getDevices(user)

    async def test_update_creates_and_updates_devices_in_place(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, Power="OFF", Temperature=40, targetTemperature=50
        )
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, Power="ON", Temperature=55, targetTemperature=65
        )
        user = _authenticated_user(devices=make_multi_devices_payload())

        async with Dolphin() as client:
            first_map = await client.update(user)
            assert set(first_map.keys()) == {DEVICE_ID_PRIMARY, DEVICE_ID_SECONDARY}
            primary_device = first_map[DEVICE_ID_PRIMARY]
            assert isinstance(primary_device, Device)
            assert primary_device.power is False
            assert primary_device.temperature == 40.0
            assert first_map[DEVICE_ID_SECONDARY].power is True

            # Mutate cloud state and verify second update updates the same Device object
            fake_dolphin_cloud.set_device_state(
                DEVICE_ID_PRIMARY, Power="ON", Temperature=49, Energy=11.0
            )
            second_map = await client.update(user)
            assert second_map is first_map
            assert second_map[DEVICE_ID_PRIMARY] is primary_device
            assert primary_device.power is True
            assert primary_device.temperature == 49.0
            assert primary_device.energy == 11.0

    async def test_update_with_empty_device_list_returns_empty_dict(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        user = _authenticated_user(devices=[])
        async with Dolphin() as client:
            result = await client.update(user)
        assert result == {}
        assert fake_dolphin_cloud.calls == []

    @pytest.mark.parametrize(
        "override",
        [
            (500, "Internal Server Error"),
            (200, json.dumps(["unexpected-list"])),
            TimeoutError("timed out"),
        ],
    )
    async def test_update_non_dict_response_raises_client_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user()

        async with Dolphin() as client:
            with pytest.raises(
                aiohttp.ClientError,
                match=f"Failed to fetch data for device {DEVICE_ID_PRIMARY}",
            ):
                await client.update(user)


class TestEnergyMeterAndMutations:
    """Tests for isEnergyMeter and all 6 command mutation endpoints."""

    @pytest.mark.parametrize(
        ("override", "expected"),
        [
            ((200, json.dumps(make_energy_meter_payload("1"))), "1"),
            ((200, json.dumps(make_energy_meter_payload("0"))), "0"),
            ((200, json.dumps(make_energy_meter_payload(1))), "1"),
            ((200, json.dumps(make_energy_meter_payload(0))), "0"),
            ((200, json.dumps({})), "0"),
            ((200, json.dumps(["not-a-dict"])), "0"),
            ((500, "error"), "0"),
            (TimeoutError("timeout"), "0"),
        ],
    )
    async def test_is_energy_meter_normalizes_all_responses(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
        expected: str,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["is_energy_meter"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user()

        async with Dolphin() as client:
            result = await client.isEnergyMeter(user, DEVICE_ID_PRIMARY)

        assert result == expected
        assert isinstance(result, str)

    async def test_turn_on_manually_success_and_failure(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        user = _authenticated_user()
        async with Dolphin() as client:
            assert await client.turnOnManually(user, 58, DEVICE_ID_PRIMARY) is True
            call = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])[-1]
            assert call.data == {
                "deviceName": DEVICE_ID_PRIMARY,
                "temperature": 58,
                "email": TEST_USERNAME,
                "API_Key": TEST_API_KEY,
            }

            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["turn_on_manually"], (502, HTML_ERROR_BODY)
            )
            assert await client.turnOnManually(user, 58, DEVICE_ID_PRIMARY) is False

    async def test_turn_off_manually_success_and_failure(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        user = _authenticated_user()
        async with Dolphin() as client:
            assert await client.turnOffManually(user, DEVICE_ID_PRIMARY) is True
            call = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])[-1]
            assert call.data == {
                "deviceName": DEVICE_ID_PRIMARY,
                "email": TEST_USERNAME,
                "API_Key": TEST_API_KEY,
            }

            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["turn_off_manually"], TimeoutError("timeout")
            )
            assert await client.turnOffManually(user, DEVICE_ID_PRIMARY) is False

    async def test_enable_and_disable_shabbat_success_and_failure(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        user = _authenticated_user()
        async with Dolphin() as client:
            assert await client.enableShabbat(user, DEVICE_ID_PRIMARY) is True
            assert (
                fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]["Shabbat"] == "ON"
            )
            assert await client.disableShabbat(user, DEVICE_ID_PRIMARY) is True
            assert (
                fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]["Shabbat"] == "OFF"
            )

            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["enable_shabbat"], (500, "err")
            )
            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["disable_shabbat"],
                aiohttp.ClientConnectionError("down"),
            )
            assert await client.enableShabbat(user, DEVICE_ID_PRIMARY) is False
            assert await client.disableShabbat(user, DEVICE_ID_PRIMARY) is False

    async def test_turn_on_and_off_fixed_temperature_success_and_failure(
        self, fake_dolphin_cloud: FakeDolphinCloud
    ) -> None:
        user = _authenticated_user()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, **make_main_screen_data()
        )
        async with Dolphin() as client:
            assert (
                await client.turnOnFixedTemperature(user, DEVICE_ID_PRIMARY, 52) is True
            )
            call = fake_dolphin_cloud.get_calls(
                API_ENDPOINTS["set_fixed_temperature"]
            )[-1]
            assert call.data == {
                "deviceName": DEVICE_ID_PRIMARY,
                "temperature": 52,
                "email": TEST_USERNAME,
                "API_Key": TEST_API_KEY,
            }
            assert (
                fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]["fixedTemperature"]
                == "ON"
            )

            assert (
                await client.turnOffFixedTemperature(user, DEVICE_ID_PRIMARY) is True
            )
            assert (
                fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]["fixedTemperature"]
                == "OFF"
            )

            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["set_fixed_temperature"], (500, "err")
            )
            fake_dolphin_cloud.set_error(
                API_ENDPOINTS["turn_off_fixed_temperature"], TimeoutError("timeout")
            )
            assert (
                await client.turnOnFixedTemperature(user, DEVICE_ID_PRIMARY, 52)
                is False
            )
            assert (
                await client.turnOffFixedTemperature(user, DEVICE_ID_PRIMARY) is False
            )
