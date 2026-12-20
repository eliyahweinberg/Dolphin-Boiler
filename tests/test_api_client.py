"""Unit tests for the Dolphin async HTTP API client."""

from __future__ import annotations

import json
import socket
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import aiohttp
import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.dolphin_boiler.API.dolphin import (
    Dolphin,
    DolphinAuthError,
    DolphinConnectionError,
    DolphinError,
    DolphinLoginError,
    DolphinResponseError,
)
from custom_components.dolphin_boiler.API.models import Device, User
from tests.conftest import FakeClientResponse, FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    AUTH_FAILED_BODY,
    DEFAULT_ESTIMATED_TARGET_TIME,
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


@pytest.fixture
async def client_session() -> AsyncIterator[aiohttp.ClientSession]:
    """Provide a real aiohttp ClientSession for Dolphin client tests."""
    async with aiohttp.ClientSession() as session:
        yield session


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


class TestClientSessionAndRequest:
    """Tests for injected aiohttp.ClientSession usage and request construction."""

    def test_init_stores_injected_session(
        self, client_session: aiohttp.ClientSession
    ) -> None:
        client = Dolphin(client_session)
        assert client.session is client_session

    def test_exception_hierarchy(self) -> None:
        assert issubclass(DolphinError, HomeAssistantError)
        assert issubclass(DolphinConnectionError, DolphinError)
        assert issubclass(DolphinAuthError, DolphinError)
        assert issubclass(DolphinLoginError, DolphinAuthError)
        assert issubclass(DolphinResponseError, DolphinError)
        assert not issubclass(DolphinResponseError, DolphinAuthError)

    async def test_request_reuses_injected_session(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        client = Dolphin(client_session)

        first = await client.request(
            API_ENDPOINTS["get_api_key"],
            "POST",
            {"email": TEST_USERNAME, "password": TEST_PASSWORD},
        )
        assert first == TEST_API_KEY
        assert client.session is client_session

        second = await client.request(
            API_ENDPOINTS["get_devices"],
            "POST",
            {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
        )
        assert isinstance(second, list)
        assert client.session is client_session
        assert not client_session.closed

    async def test_request_builds_https_url_and_applies_timeout(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        client = Dolphin(client_session)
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


class TestRequestErrorHandling:
    """Tests for HTTP status errors, network exceptions, and malformed JSON."""

    @pytest.mark.parametrize("status_code", [400, 404, 500, 502, 503])
    async def test_non_200_status_raises_connection_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        status_code: int,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (status_code, HTML_ERROR_BODY),
        )
        client = Dolphin(client_session)
        with pytest.raises(DolphinConnectionError, match=f"HTTP {status_code}"):
            await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )

    @pytest.mark.parametrize(
        "exc",
        [
            TimeoutError("request timed out"),
            aiohttp.ClientConnectionError("connection refused"),
            socket.gaierror("DNS lookup failed"),
        ],
    )
    async def test_transport_exceptions_raise_connection_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        exc: BaseException,
    ) -> None:
        fake_dolphin_cloud.global_error = exc
        client = Dolphin(client_session)
        with pytest.raises(DolphinConnectionError):
            await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )

    async def test_malformed_json_raises_dolphin_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (200, MALFORMED_JSON_BODY),
        )
        client = Dolphin(client_session)
        with pytest.raises(DolphinResponseError, match="Invalid JSON response"):
            await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )

    async def test_empty_json_body_raises_response_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            (200, "   "),
        )
        client = Dolphin(client_session)
        with pytest.raises(DolphinResponseError, match="Empty JSON response"):
            await client.request(
                API_ENDPOINTS["get_main_screen_data"],
                "POST",
                {"deviceName": DEVICE_ID_PRIMARY},
            )

    async def test_unicode_decode_error_raises_response_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        class _BadEncodingResponse(FakeClientResponse):
            async def text(self, encoding: str | None = None) -> str:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            _BadEncodingResponse(200, ""),
        )
        client = Dolphin(client_session)
        with pytest.raises(DolphinResponseError, match="Could not decode response"):
            await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )

    async def test_json_error_payloads_raise_typed_errors(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        client = Dolphin(client_session)

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (200, json.dumps({"Error": "Authentication failure"})),
        )
        with pytest.raises(DolphinAuthError) as auth_exc:
            await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )
        assert not isinstance(auth_exc.value, DolphinLoginError)

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            (200, json.dumps({"Error": "wifi_timeout"})),
        )
        with pytest.raises(DolphinResponseError, match="wifi_timeout"):
            await client.request(
                API_ENDPOINTS["get_main_screen_data"],
                "POST",
                {"deviceName": DEVICE_ID_PRIMARY},
            )

    async def test_get_api_key_returns_raw_text_without_json_parsing(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            FakeClientResponse(200, "  plain-raw-token\n"),
        )
        client = Dolphin(client_session)
        result = await client.request(
            API_ENDPOINTS["get_api_key"],
            "POST",
            {"email": TEST_USERNAME, "password": TEST_PASSWORD},
        )
        assert result == "plain-raw-token"

    @pytest.mark.parametrize(
        ("status_code", "body", "expected_result", "expected_exc"),
        [
            (
                200,
                json.dumps([{"deviceName": DEVICE_ID_PRIMARY}]),
                [{"deviceName": DEVICE_ID_PRIMARY}],
                None,
            ),
            (500, HTML_ERROR_BODY, None, DolphinConnectionError),
            (200, MALFORMED_JSON_BODY, None, DolphinResponseError),
        ],
    )
    async def test_request_closes_response_on_200_and_non_200(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        status_code: int,
        body: str,
        expected_result: object,
        expected_exc: type[Exception] | None,
    ) -> None:
        response = FakeClientResponse(status_code, body)
        fake_dolphin_cloud.set_error(API_ENDPOINTS["get_devices"], response)

        client = Dolphin(client_session)
        if expected_exc is not None:
            with pytest.raises(expected_exc):
                await client.request(
                    API_ENDPOINTS["get_devices"],
                    "POST",
                    {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
                )
        else:
            result = await client.request(
                API_ENDPOINTS["get_devices"],
                "POST",
                {"email": TEST_USERNAME, "API_Key": TEST_API_KEY},
            )
            assert result == expected_result

        assert response.closed is True


class TestAuthAndDeviceDiscovery:
    """Tests for login, getAPIKey, getDevices, and update endpoints."""

    async def test_login_success(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        client = Dolphin(client_session)

        user = await client.login(TEST_USERNAME, TEST_PASSWORD)

        assert user.email == TEST_USERNAME
        assert user.api == TEST_API_KEY
        assert len(user.device) == 2
        assert client._user is user

    async def test_login_auth_failure_raises_auth_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        client = Dolphin(client_session)

        with pytest.raises(DolphinLoginError, match="Invalid username or password"):
            await client.login(TEST_USERNAME, "wrong-password")

    async def test_login_html_error_raises_dolphin_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"], (200, HTML_ERROR_BODY)
        )
        client = Dolphin(client_session)

        with pytest.raises(DolphinResponseError) as exc_info:
            await client.login(TEST_USERNAME, TEST_PASSWORD)
        assert not isinstance(exc_info.value, DolphinAuthError)

    async def test_login_device_list_failure_raises_dolphin_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (200, json.dumps({"error": "unexpected"})),
        )
        client = Dolphin(client_session)

        with pytest.raises(
            DolphinResponseError, match="Unexpected device list response"
        ):
            await client.login(TEST_USERNAME, TEST_PASSWORD)

    async def test_get_api_key_success_and_auth_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = User()
        user.email = TEST_USERNAME

        client = Dolphin(client_session)
        returned = await client.getAPIKey(user, TEST_PASSWORD)
        assert returned is user
        assert user.api == TEST_API_KEY
        assert client._user is user

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"], (200, AUTH_FAILED_BODY)
        )
        with pytest.raises(DolphinLoginError, match="Invalid username or password"):
            await client.getAPIKey(User(), "wrong")

    async def test_get_api_key_network_failure_raises_connection_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"], TimeoutError("timeout")
        )
        user = User()
        user.email = TEST_USERNAME

        client = Dolphin(client_session)
        with pytest.raises(DolphinConnectionError):
            await client.getAPIKey(user, TEST_PASSWORD)

        assert user.api is None

    @pytest.mark.parametrize("body", [HTML_ERROR_BODY, "", "   "])
    async def test_get_api_key_empty_or_html_body_raises_dolphin_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        body: str,
    ) -> None:
        fake_dolphin_cloud.set_error(API_ENDPOINTS["get_api_key"], (200, body))
        user = User()
        user.email = TEST_USERNAME

        client = Dolphin(client_session)
        with pytest.raises(DolphinResponseError) as exc_info:
            await client.getAPIKey(user, TEST_PASSWORD)

        assert not isinstance(exc_info.value, DolphinAuthError)
        assert user.api is None

    async def test_get_devices_success_and_user_reuse(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        user = _authenticated_user(devices=[])

        client = Dolphin(client_session)
        returned = await client.getDevices(user)
        assert returned is user
        assert len(user.device) == 2
        assert user.device[0]["deviceName"] == DEVICE_ID_PRIMARY
        assert user.device[1]["deviceName"] == DEVICE_ID_SECONDARY

        returned_again = await client.getDevices(user)
        assert returned_again is user

        calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_devices"])
        assert len(calls) == 2
        assert calls[0].path == "/HA/V1/getDevices.php"
        assert calls[0].data == {"email": TEST_USERNAME, "API_Key": TEST_API_KEY}

    @pytest.mark.parametrize(
        ("override", "expected_exc"),
        [
            ((500, "Server Error"), DolphinConnectionError),
            ((200, json.dumps({"Error": "Authentication failure"})), DolphinAuthError),
            ((200, json.dumps({"error": "unexpected"})), DolphinResponseError),
            ((200, json.dumps(["not-a-dict"])), DolphinResponseError),
            ((200, json.dumps([{"nickname": "Missing Name"}])), DolphinResponseError),
            ((200, json.dumps([{"deviceName": ""}])), DolphinResponseError),
            ((200, json.dumps([{"deviceName": "   "}])), DolphinResponseError),
            ((200, json.dumps([{"deviceName": 123}])), DolphinResponseError),
            (aiohttp.ClientConnectionError("offline"), DolphinConnectionError),
        ],
    )
    async def test_get_devices_errors_raise_dolphin_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        override: object,
        expected_exc: type[Exception],
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user(devices=[])

        client = Dolphin(client_session)
        with pytest.raises(expected_exc):
            await client.getDevices(user)

    async def test_unauthenticated_user_raises_auth_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = User()
        user.email = TEST_USERNAME
        user.device = [{"deviceName": DEVICE_ID_PRIMARY}]
        client = Dolphin(client_session)

        with pytest.raises(DolphinAuthError, match="Not logged in"):
            await client.getDevices(user)
        with pytest.raises(DolphinAuthError, match="Not logged in"):
            await client.update(user)
        with pytest.raises(DolphinAuthError, match="Not logged in"):
            await client.isEnergyMeter(user, DEVICE_ID_PRIMARY)
        with pytest.raises(DolphinAuthError, match="Not logged in"):
            await client.turnOffManually(user, DEVICE_ID_PRIMARY)
        assert fake_dolphin_cloud.calls == []

    async def test_update_creates_and_updates_devices_in_place(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, Power="OFF", Temperature=40, targetTemperature=50
        )
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, Power="ON", Temperature=55, targetTemperature=65
        )
        user = _authenticated_user(devices=make_multi_devices_payload())

        client = Dolphin(client_session)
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

    async def test_update_empty_dict_raises_and_marks_offline_without_recovery(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY,
            Power="ON",
            Energy=11.4,
            Temperature=48,
            targetTemperature=60,
            Shabbat="ON",
            fixedTemperature="OFF",
            estimatedTargetTime=DEFAULT_ESTIMATED_TARGET_TIME,
        )
        user = _authenticated_user()
        client = Dolphin(client_session)

        first_map = await client.update(user)
        device = first_map[DEVICE_ID_PRIMARY]

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"], (200, "{}")
        )
        with pytest.raises(DolphinResponseError, match="Empty or unexpected"):
            await client.update(user)

        # Last known fields remain intact on the cached Device.
        assert device.power is True
        assert device.energy == 11.4
        assert device.temperature == 48.0
        assert device.targetTemperature == 60.0
        assert device.shabbat is True
        assert device.fixedTemperature is False
        assert device.estimatedTargetTime == DEFAULT_ESTIMATED_TARGET_TIME

        # Multi-boiler: {} keeps the failing boiler offline instead of flipping online.
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, **make_main_screen_data()
        )
        fake_dolphin_cloud.clear_error(API_ENDPOINTS["get_main_screen_data"])
        multi_user = _authenticated_user(devices=make_multi_devices_payload())
        devices = await client.update(multi_user)
        assert devices[DEVICE_ID_SECONDARY].online is True

        def _empty_for_secondary(
            _method: str, _path: str, payload: dict[str, Any] | None
        ) -> tuple[int, str]:
            if payload and payload.get("deviceName") == DEVICE_ID_SECONDARY:
                return (200, "{}")
            return (
                200,
                json.dumps(fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]),
            )

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"], _empty_for_secondary
        )
        await client.update(multi_user)
        assert devices[DEVICE_ID_PRIMARY].online is True
        assert devices[DEVICE_ID_SECONDARY].online is False
        # Repeated {} keeps it offline.
        await client.update(multi_user)
        assert devices[DEVICE_ID_SECONDARY].online is False

    async def test_update_empty_body_single_device_raises_response_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        client = Dolphin(client_session)
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"], (200, "")
        )
        with pytest.raises(DolphinResponseError, match="Empty JSON response"):
            await client.update(user)

    async def test_update_marks_single_offline_boiler_and_recovers(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        # DEVICE_ID_SECONDARY has no device_states entry -> returns wifi_timeout.
        user = _authenticated_user(devices=make_multi_devices_payload())
        client = Dolphin(client_session)

        with caplog.at_level("INFO"):
            devices = await client.update(user)

        assert devices[DEVICE_ID_PRIMARY].online is True
        assert devices[DEVICE_ID_SECONDARY].online is False
        assert f"Boiler {DEVICE_ID_SECONDARY} is offline" in caplog.text

        # Second poll while still offline does not log duplicate offline message.
        caplog.clear()
        with caplog.at_level("INFO"):
            await client.update(user)
        assert f"Boiler {DEVICE_ID_SECONDARY} is offline" not in caplog.text
        assert devices[DEVICE_ID_SECONDARY].online is False

        # Boiler comes back online -> logs online again and updates state.
        fake_dolphin_cloud.set_device_state(DEVICE_ID_SECONDARY, Power="ON")
        caplog.clear()
        with caplog.at_level("INFO"):
            await client.update(user)
        assert devices[DEVICE_ID_SECONDARY].online is True
        assert devices[DEVICE_ID_SECONDARY].power is True
        assert f"Boiler {DEVICE_ID_SECONDARY} is online again" in caplog.text

    async def test_update_all_boilers_errored_raises_response_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            (200, json.dumps({"Error": "wifi_timeout"})),
        )
        user = _authenticated_user(devices=make_multi_devices_payload())
        client = Dolphin(client_session)

        with pytest.raises(DolphinResponseError, match="wifi_timeout"):
            await client.update(user)

    async def test_update_marks_removed_boiler_offline(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, **make_main_screen_data()
        )
        user = _authenticated_user(devices=make_multi_devices_payload())
        client = Dolphin(client_session)

        devices = await client.update(user)
        assert devices[DEVICE_ID_PRIMARY].online is True
        assert devices[DEVICE_ID_SECONDARY].online is True

        user.device = [{"deviceName": DEVICE_ID_PRIMARY, "nickname": "Master Boiler"}]
        await client.update(user)
        assert devices[DEVICE_ID_PRIMARY].online is True
        assert devices[DEVICE_ID_SECONDARY].online is False

    async def test_update_auth_error_propagates_immediately_on_multi_boiler(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.api_key = "rotated-key"
        user = _authenticated_user(devices=make_multi_devices_payload())
        client = Dolphin(client_session)

        with pytest.raises(DolphinAuthError):
            await client.update(user)
        calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_main_screen_data"])
        assert len(calls) == 1

    async def test_update_with_empty_device_list_marks_prior_device_offline(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        client = Dolphin(client_session)
        devices = await client.update(user)
        assert devices[DEVICE_ID_PRIMARY].online is True

        user.device = []
        result = await client.update(user)
        assert result[DEVICE_ID_PRIMARY].online is False

    async def test_get_devices_empty_list_clears_stale_devices(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"], (200, json.dumps([]))
        )
        client = Dolphin(client_session)
        await client.getDevices(user)
        assert user.device == []

    async def test_update_with_empty_device_list_returns_empty_dict(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user(devices=[])
        client = Dolphin(client_session)
        result = await client.update(user)
        assert result == {}
        assert fake_dolphin_cloud.calls == []

    @pytest.mark.parametrize(
        ("override", "expected_exc"),
        [
            ((500, "Internal Server Error"), DolphinConnectionError),
            ((200, json.dumps(["unexpected-list"])), DolphinResponseError),
            ((200, json.dumps({"Error": "wifi_timeout"})), DolphinResponseError),
            ((200, json.dumps({"Error": "Authentication failure"})), DolphinAuthError),
            (TimeoutError("timed out"), DolphinConnectionError),
        ],
    )
    async def test_update_error_responses_raise_dolphin_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        override: object,
        expected_exc: type[Exception],
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user()

        client = Dolphin(client_session)
        with pytest.raises(expected_exc):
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
            ((200, json.dumps({"isEnergyMeter": "yes"})), "0"),
        ],
    )
    async def test_is_energy_meter_normalizes_200_responses(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        override: object,
        expected: str,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["is_energy_meter"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user()

        client = Dolphin(client_session)
        result = await client.isEnergyMeter(user, DEVICE_ID_PRIMARY)

        assert result == expected
        assert isinstance(result, str)

    @pytest.mark.parametrize(
        ("override", "expected_exc"),
        [
            ((200, json.dumps(["not-a-dict"])), DolphinResponseError),
            ((200, ""), DolphinResponseError),
            ((200, json.dumps({"Error": "wifi_timeout"})), DolphinResponseError),
            ((200, json.dumps({"Error": "Authentication failure"})), DolphinAuthError),
            ((500, "error"), DolphinConnectionError),
            (TimeoutError("timeout"), DolphinConnectionError),
        ],
    )
    async def test_is_energy_meter_raises_on_invalid_or_failed_response(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        override: object,
        expected_exc: type[Exception],
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["is_energy_meter"],
            override,  # type: ignore[arg-type]
        )
        user = _authenticated_user()

        client = Dolphin(client_session)
        with pytest.raises(expected_exc):
            await client.isEnergyMeter(user, DEVICE_ID_PRIMARY)

    async def test_turn_on_manually_success_and_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        client = Dolphin(client_session)
        await client.turnOnManually(user, 58, DEVICE_ID_PRIMARY)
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
        with pytest.raises(DolphinConnectionError):
            await client.turnOnManually(user, 58, DEVICE_ID_PRIMARY)

    async def test_turn_off_manually_success_and_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        client = Dolphin(client_session)
        await client.turnOffManually(user, DEVICE_ID_PRIMARY)
        call = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])[-1]
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "API_Key": TEST_API_KEY,
        }

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["turn_off_manually"], TimeoutError("timeout")
        )
        with pytest.raises(DolphinConnectionError):
            await client.turnOffManually(user, DEVICE_ID_PRIMARY)

    async def test_enable_and_disable_shabbat_success_and_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        client = Dolphin(client_session)
        await client.enableShabbat(user, DEVICE_ID_PRIMARY)
        assert (
            fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]["Shabbat"] == "ON"
        )
        await client.disableShabbat(user, DEVICE_ID_PRIMARY)
        assert "Shabbat" not in fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]

        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["enable_shabbat"], (500, "err")
        )
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["disable_shabbat"],
            aiohttp.ClientConnectionError("down"),
        )
        with pytest.raises(DolphinConnectionError):
            await client.enableShabbat(user, DEVICE_ID_PRIMARY)
        with pytest.raises(DolphinConnectionError):
            await client.disableShabbat(user, DEVICE_ID_PRIMARY)

    async def test_turn_on_and_off_fixed_temperature_success_and_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        user = _authenticated_user()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, **make_main_screen_data()
        )
        client = Dolphin(client_session)
        await client.turnOnFixedTemperature(user, DEVICE_ID_PRIMARY, 52)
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

        await client.turnOffFixedTemperature(user, DEVICE_ID_PRIMARY)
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
        with pytest.raises(DolphinConnectionError):
            await client.turnOnFixedTemperature(user, DEVICE_ID_PRIMARY, 52)
        with pytest.raises(DolphinConnectionError):
            await client.turnOffFixedTemperature(user, DEVICE_ID_PRIMARY)

    @pytest.mark.parametrize(
        ("body", "expected_exc"),
        [
            ("", DolphinResponseError),
            ("ok", DolphinResponseError),
            (json.dumps({"Error": "wifi_timeout"}), DolphinResponseError),
            (json.dumps({"Error": "Authentication failure"}), DolphinAuthError),
        ],
    )
    @pytest.mark.parametrize(
        ("endpoint_key", "invoke"),
        [
            (
                "turn_on_manually",
                lambda c, u: c.turnOnManually(u, 55, DEVICE_ID_PRIMARY),
            ),
            (
                "turn_off_manually",
                lambda c, u: c.turnOffManually(u, DEVICE_ID_PRIMARY),
            ),
            (
                "enable_shabbat",
                lambda c, u: c.enableShabbat(u, DEVICE_ID_PRIMARY),
            ),
            (
                "disable_shabbat",
                lambda c, u: c.disableShabbat(u, DEVICE_ID_PRIMARY),
            ),
            (
                "set_fixed_temperature",
                lambda c, u: c.turnOnFixedTemperature(u, DEVICE_ID_PRIMARY, 55),
            ),
            (
                "turn_off_fixed_temperature",
                lambda c, u: c.turnOffFixedTemperature(u, DEVICE_ID_PRIMARY),
            ),
        ],
    )
    async def test_command_endpoints_raise_on_invalid_or_error_json_200(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        body: str,
        expected_exc: type[Exception],
        endpoint_key: str,
        invoke: Callable[[Dolphin, User], Coroutine[Any, Any, None]],
    ) -> None:
        fake_dolphin_cloud.set_error(API_ENDPOINTS[endpoint_key], (200, body))
        user = _authenticated_user()
        client = Dolphin(client_session)

        with pytest.raises(expected_exc):
            await invoke(client, user)
