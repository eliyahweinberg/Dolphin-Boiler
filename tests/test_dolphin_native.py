"""Unit tests for the DolphinNative async HTTP API client (/API/*)."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import time
from http import HTTPStatus
from typing import Any

import aiohttp
import pytest

from custom_components.dolphin_boiler.API.dolphin_native import (
    DEFAULT_REQUEST_TIMEOUT,
    ENDPOINT_DELETE_FIXED_TIMER,
    ENDPOINT_DELETE_TIMER,
    ENDPOINT_DISABLE_FIXED_TEMPERATURE,
    ENDPOINT_DISABLE_FIXED_TIMER,
    ENDPOINT_DISABLE_TIMER,
    ENDPOINT_EDIT_FIXED_TIMER,
    ENDPOINT_EDIT_TIMER,
    ENDPOINT_ENABLE_FIXED_TEMPERATURE,
    ENDPOINT_ENABLE_FIXED_TIMER,
    ENDPOINT_ENABLE_TIMER,
    ENDPOINT_GET_FIXED_TIMERS,
    ENDPOINT_GET_SETTINGS,
    ENDPOINT_GET_TIMERS,
    ENDPOINT_LOGIN,
    ENDPOINT_SET_FIXED_TIMER,
    ENDPOINT_SET_TIMER,
    DolphinNative,
    DolphinNativeAuthError,
    _get_case_insensitive,
    _is_auth_error,
    _is_success,
    _normalize_hhmm,
    _normalize_time,
)
from custom_components.dolphin_boiler.API.models import FixedTemperatureTimer, Timer
from tests.conftest import FakeClientResponse, FakeDolphinCloud
from tests.fixtures.api_responses import (
    DEVICE_ID_PRIMARY,
    HTML_ERROR_BODY,
    MALFORMED_JSON_BODY,
    TEST_PASSWORD,
    TEST_USERNAME,
)

TEST_SESSION_TOKEN = "native-session-token-abc"
TEST_REFRESHED_TOKEN = "native-session-token-xyz"


class _YieldingClientResponse(FakeClientResponse):
    """FakeClientResponse whose text() runs an async hook before returning."""

    def __init__(
        self,
        status: int = 200,
        body: str = "",
        on_text: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(status, body)
        self._on_text = on_text

    async def text(self, encoding: str | None = None) -> str:
        if self._on_text is not None:
            await self._on_text()
        else:
            await asyncio.sleep(0)
        return self._body


class _BadEncodingResponse(FakeClientResponse):
    """FakeClientResponse raising UnicodeDecodeError on text()."""

    async def text(self, encoding: str | None = None) -> str:
        raise UnicodeDecodeError("utf-8", b"\xff\xfe", 0, 1, "invalid start byte")


@pytest.fixture
async def client_session() -> AsyncIterator[aiohttp.ClientSession]:
    """Provide a real aiohttp ClientSession for DolphinNative tests."""
    async with aiohttp.ClientSession() as session:
        yield session


def _login_ok(token: str = TEST_SESSION_TOKEN) -> tuple[int, str]:
    return (200, json.dumps({"sessionToken": token}))


def _done_ok() -> tuple[int, str]:
    return (200, json.dumps({"Success": "done"}))


def _sample_timer_dict(
    timer_id: str = "101",
    *,
    is_active: str = "1",
    time: str = "07:30:00",
    day: str = "1,3,5",
    quantity: str = "45",
    label: str = "Morning",
) -> dict[str, Any]:
    return {
        "ID": timer_id,
        "isActive": is_active,
        "time": time,
        "day": day,
        "quantity": quantity,
        "label": label,
    }


def _sample_fixed_timer_dict(
    timer_id: str = "201",
    *,
    is_active: str = "1",
    begin_time: str = "07:00",
    end_time: str = "08:30",
    day: str = "Sun,Tue,Thu",
    is_once: str = "0",
    is_target_on_start: str = "1",
    trigger_threshold: str = "5",
    temperature: str = "52",
    label: str = "Morning",
    is_temperature_reduction: str = "0",
    max_showers: str = "0",
) -> dict[str, Any]:
    return {
        "ID": timer_id,
        "isActive": is_active,
        "beginTime": begin_time,
        "endTime": end_time,
        "day": day,
        "isOnce": is_once,
        "isTargetOnStart": is_target_on_start,
        "triggerThreshold": trigger_threshold,
        "temperature": temperature,
        "label": label,
        "isTemperatureReduction": is_temperature_reduction,
        "maxShowers": max_showers,
    }


class TestInitAndLogin:
    """Tests for DolphinNative initialization and login()."""

    def test_init_and_readonly_session_token(
        self, client_session: aiohttp.ClientSession
    ) -> None:
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert client.session is client_session
        assert client.email == TEST_USERNAME
        assert client.session_token is None

        with pytest.raises(AttributeError):
            client.session_token = "override"  # type: ignore[misc]

    async def test_login_success_stores_token_and_sends_expected_payload(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN, _login_ok(f"  {TEST_SESSION_TOKEN}  ")
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        result = await client.login()

        assert result is True
        assert client.session_token == TEST_SESSION_TOKEN

        calls = fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)
        assert len(calls) == 1
        call = calls[0]
        assert call.method == "POST"
        assert call.url == "https://api.dolphinboiler.com/API/login.php"
        assert call.data == {
            "email": TEST_USERNAME,
            "password": TEST_PASSWORD,
            "language": "english",
            "platform": "ios",
        }
        assert isinstance(call.timeout, aiohttp.ClientTimeout)
        assert call.timeout.total == DEFAULT_REQUEST_TIMEOUT

    @pytest.mark.parametrize(
        ("response_override", "expected_match"),
        [
            (
                (200, json.dumps({"Error": "wrong password"})),
                "Dolphin native API login rejected: wrong password",
            ),
            (
                (200, json.dumps({"error": "  invalid email  "})),
                "Dolphin native API login rejected: invalid email",
            ),
            (
                (200, json.dumps({"ERROR": "account locked"})),
                "Dolphin native API login rejected: account locked",
            ),
            (
                (HTTPStatus.UNAUTHORIZED, HTML_ERROR_BODY),
                "Dolphin native API rejected credentials",
            ),
            (
                (HTTPStatus.FORBIDDEN, HTML_ERROR_BODY),
                "Dolphin native API rejected credentials",
            ),
        ],
    )
    async def test_login_auth_refusal_clears_token_and_raises_auth_error(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        response_override: tuple[int | HTTPStatus, str],
        expected_match: str,
    ) -> None:
        fake_dolphin_cloud.queue_response(ENDPOINT_LOGIN, _login_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True
        assert client.session_token == TEST_SESSION_TOKEN

        status_code, body = response_override
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, (int(status_code), body))
        with pytest.raises(DolphinNativeAuthError, match=expected_match):
            await client.login()
        assert client.session_token is None

    @pytest.mark.parametrize(
        "response_override",
        [
            (200, json.dumps({"sessionToken": ""})),
            (200, json.dumps({"sessionToken": "   "})),
            (200, json.dumps({"sessionToken": None})),
            (200, json.dumps({"sessionToken": 12345})),
            (200, json.dumps({"Error": "   "})),
            (200, json.dumps(["unexpected-list"])),
            (500, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            TimeoutError("timed out"),
            aiohttp.ClientConnectionError("offline"),
            socket.gaierror("dns error"),
        ],
    )
    async def test_login_transient_failure_clears_existing_token_and_returns_false(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        response_override: object,
    ) -> None:
        fake_dolphin_cloud.queue_response(ENDPOINT_LOGIN, _login_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True
        assert client.session_token == TEST_SESSION_TOKEN

        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN,
            response_override,  # type: ignore[arg-type]
        )
        assert await client.login() is False
        assert client.session_token is None

    async def test_explicit_login_resets_auth_failed_and_succeeds(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            (200, json.dumps({"Error": "wrong password"})),
            _login_ok(),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        with pytest.raises(DolphinNativeAuthError):
            await client.login()
        assert client.session_token is None

        assert await client.login() is True
        assert client.session_token == TEST_SESSION_TOKEN


class TestAuthedRequestAndRetry:
    """Tests for automatic login, accessToken injection, and auth retry."""

    async def test_logs_in_automatically_when_token_is_none(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS, (200, json.dumps([_sample_timer_dict()]))
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        timers = await client.get_timers(DEVICE_ID_PRIMARY)

        assert timers is not None
        assert len(timers) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert len(timer_calls) == 1
        assert timer_calls[0].data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_SESSION_TOKEN,
        }

    async def test_returns_none_or_false_on_transient_login_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, (500, HTML_ERROR_BODY))
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.get_timers(DEVICE_ID_PRIMARY) is None
        assert await client.enable_timer("101") is False
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER) == []

    async def test_auth_refusal_blocks_subsequent_authed_requests_without_relogin(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN, (200, json.dumps({"Error": "bad login"}))
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        with pytest.raises(DolphinNativeAuthError, match="bad login"):
            await client.get_settings(DEVICE_ID_PRIMARY)
        with pytest.raises(DolphinNativeAuthError, match="bad login"):
            await client.get_timers(DEVICE_ID_PRIMARY)
        with pytest.raises(DolphinNativeAuthError, match="bad login"):
            await client._authed_request(ENDPOINT_GET_TIMERS, {"deviceName": "D1"})

        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_SETTINGS) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []

    async def test_reuses_existing_token_without_relogging_in(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_ENABLE_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.login() is True
        assert await client.enable_timer("101") is True
        assert await client.enable_timer("102") is True

        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER)) == 2

    @pytest.mark.parametrize(
        ("error_key", "error_message"),
        [
            ("Error", "authentication failed"),
            ("Error", "Authentication Failed"),
            ("Error", "Invalid AUTH token"),
            ("Error", "Invalid token"),
            ("Error", "Session expired"),
            ("error", "Invalid token"),
            ("error", "Session expired"),
            ("ERROR", "authentication failed"),
        ],
    )
    async def test_auth_error_triggers_single_relogin_and_retry(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        error_key: str,
        error_message: str,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        fake_dolphin_cloud.queue_response(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps({error_key: error_message})),
            (200, json.dumps([_sample_timer_dict("202")])),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        timers = await client.get_timers(DEVICE_ID_PRIMARY)

        assert timers is not None
        assert [t.id for t in timers] == ["202"]
        assert client.session_token == TEST_REFRESHED_TOKEN
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert len(timer_calls) == 2
        assert timer_calls[0].data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_SESSION_TOKEN,
        }
        assert timer_calls[1].data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_REFRESHED_TOKEN,
        }

    async def test_auth_error_when_relogin_refused_raises_and_blocks_subsequent_calls(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            (200, json.dumps({"Error": "credentials revoked"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_TIMER,
            (200, json.dumps({"Error": "authentication failed"})),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        with pytest.raises(DolphinNativeAuthError, match="credentials revoked"):
            await client.enable_timer("101")
        assert client.session_token is None
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER)) == 1

        with pytest.raises(DolphinNativeAuthError, match="credentials revoked"):
            await client.get_settings(DEVICE_ID_PRIMARY)
        with pytest.raises(DolphinNativeAuthError, match="credentials revoked"):
            await client.get_timers(DEVICE_ID_PRIMARY)
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_SETTINGS) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []

    async def test_auth_error_when_relogin_transient_failure_returns_false(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            (500, HTML_ERROR_BODY),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_TIMER,
            (200, json.dumps({"Error": "authentication failed"})),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        assert await client.enable_timer("101") is False
        assert client.session_token is None
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER)) == 1

    async def test_auth_error_on_retry_clears_matching_token_and_stops(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps({"Error": "authentication failed"})),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        assert await client.get_timers(DEVICE_ID_PRIMARY) is None
        assert client.session_token is None
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)) == 2

    async def test_auth_error_on_retry_preserves_newer_token_if_changed(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
            _login_ok("newer-token-999"),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        async def _concurrent_login() -> None:
            await client.login()

        fake_dolphin_cloud.queue_response(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps({"Error": "authentication failed"})),
            _YieldingClientResponse(
                200,
                json.dumps({"Error": "authentication failed"}),
                on_text=_concurrent_login,
            ),
        )

        assert await client.get_timers(DEVICE_ID_PRIMARY) is None
        assert client.session_token == "newer-token-999"

    async def test_concurrent_cold_start_requests_login_once(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN,
            _YieldingClientResponse(
                200, json.dumps({"sessionToken": TEST_SESSION_TOKEN})
            ),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            lambda _m, _p, data: (
                200,
                json.dumps([_sample_timer_dict(str((data or {})["deviceName"]))]),
            ),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        res_a, res_b, res_c = await asyncio.gather(
            client.get_timers("DEV_A"),
            client.get_timers("DEV_B"),
            client.get_timers("DEV_C"),
        )

        assert res_a is not None and [t.id for t in res_a] == ["DEV_A"]
        assert res_b is not None and [t.id for t in res_b] == ["DEV_B"]
        assert res_c is not None and [t.id for t in res_c] == ["DEV_C"]
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert len(timer_calls) == 3
        assert all(
            call.data is not None
            and call.data.get("accessToken") == TEST_SESSION_TOKEN
            for call in timer_calls
        )

    async def test_concurrent_expired_token_retries_relogin_once(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _YieldingClientResponse(
                200, json.dumps({"sessionToken": TEST_REFRESHED_TOKEN})
            ),
        )
        expired_barrier = asyncio.Barrier(2)

        async def _wait_both_expired() -> None:
            await asyncio.wait_for(expired_barrier.wait(), timeout=1.0)

        def _timers_handler(
            _method: str, _path: str, data: dict[str, Any] | None
        ) -> FakeClientResponse:
            token = (data or {}).get("accessToken")
            if token == TEST_SESSION_TOKEN:
                return _YieldingClientResponse(
                    200,
                    json.dumps({"Error": "authentication failed"}),
                    on_text=_wait_both_expired,
                )
            if token == TEST_REFRESHED_TOKEN:
                device = str((data or {}).get("deviceName", ""))
                return FakeClientResponse(
                    200, json.dumps([_sample_timer_dict(device)])
                )
            return FakeClientResponse(
                200, json.dumps({"Error": "unexpected token"})
            )

        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, _timers_handler)

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        res_a, res_b = await asyncio.gather(
            client.get_timers("DEV_A"),
            client.get_timers("DEV_B"),
        )

        assert res_a is not None and [t.id for t in res_a] == ["DEV_A"]
        assert res_b is not None and [t.id for t in res_b] == ["DEV_B"]
        assert client.session_token == TEST_REFRESHED_TOKEN
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert len(timer_calls) == 4
        expired_calls = [
            c
            for c in timer_calls
            if c.data and c.data.get("accessToken") == TEST_SESSION_TOKEN
        ]
        refreshed_calls = [
            c
            for c in timer_calls
            if c.data and c.data.get("accessToken") == TEST_REFRESHED_TOKEN
        ]
        assert len(expired_calls) == 2
        assert len(refreshed_calls) == 2

    @pytest.mark.parametrize("error_key", ["Error", "error"])
    async def test_non_auth_error_dict_does_not_relogin_or_retry(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        error_key: str,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_DELETE_TIMER,
            (200, json.dumps({error_key: "timer not found"})),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        assert await client.delete_timer("999") is False
        assert client.session_token == TEST_SESSION_TOKEN
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_TIMER)) == 1

    @pytest.mark.parametrize(
        "status_code", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN]
    )
    async def test_http_auth_status_triggers_single_relogin_and_retry_success(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        status_code: HTTPStatus,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        first_resp = FakeClientResponse(int(status_code), HTML_ERROR_BODY)
        second_resp = FakeClientResponse(
            200, json.dumps([_sample_timer_dict("303")])
        )
        fake_dolphin_cloud.queue_response(
            ENDPOINT_GET_TIMERS, first_resp, second_resp
        )
        fake_dolphin_cloud.queue_response(
            ENDPOINT_ENABLE_TIMER,
            (int(status_code), HTML_ERROR_BODY),
            _done_ok(),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        timers = await client.get_timers(DEVICE_ID_PRIMARY)
        assert timers is not None
        assert [t.id for t in timers] == ["303"]
        assert client.session_token == TEST_REFRESHED_TOKEN
        assert first_resp.closed is True
        assert second_resp.closed is True
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert len(timer_calls) == 2
        assert timer_calls[0].data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_SESSION_TOKEN,
        }
        assert timer_calls[1].data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_REFRESHED_TOKEN,
        }

        # Next call reuses refreshed token; if it also hits 401/403, re-logs in once
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN, _login_ok("native-session-token-3rd")
        )
        assert await client.enable_timer("303") is True
        assert client.session_token == "native-session-token-3rd"
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER)) == 2

    @pytest.mark.parametrize(
        "status_code", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN]
    )
    async def test_http_auth_status_on_retry_returns_failure_and_clears_token(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        status_code: HTTPStatus,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (int(status_code), HTML_ERROR_BODY),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True
        assert await client.get_timers(DEVICE_ID_PRIMARY) is None
        assert client.session_token is None
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)) == 2

        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_TIMER,
            (int(status_code), HTML_ERROR_BODY),
        )
        assert await client.enable_timer("101") is False
        assert client.session_token is None
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 4
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER)) == 2

    @pytest.mark.parametrize(
        "status_code", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN]
    )
    async def test_http_auth_status_when_relogin_fails_raises_and_blocks(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        status_code: HTTPStatus,
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            (int(status_code), HTML_ERROR_BODY),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (int(status_code), HTML_ERROR_BODY),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True
        with pytest.raises(DolphinNativeAuthError, match="rejected credentials"):
            await client.get_timers(DEVICE_ID_PRIMARY)
        assert client.session_token is None
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)) == 1

        with pytest.raises(DolphinNativeAuthError, match="rejected credentials"):
            await client._authed_request(
                ENDPOINT_GET_SETTINGS, {"deviceName": DEVICE_ID_PRIMARY}
            )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2


class TestGetTimers:
    """Tests for get_timers()."""

    async def test_get_timers_parses_list_and_skips_invalid_entries(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _sample_timer_dict("101"),
                        {"ID": "", "time": "08:00:00"},
                        "unexpected-string",
                        None,
                        _sample_timer_dict(
                            "102",
                            is_active="0",
                            time="20:15:00",
                            day="",
                            quantity="30",
                            label="",
                        ),
                    ]
                ),
            ),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        timers = await client.get_timers(DEVICE_ID_PRIMARY)

        assert timers == [
            Timer(
                id="101",
                is_active=True,
                time="07:30:00",
                days=["1", "3", "5"],
                quantity=45,
                label="Morning",
            ),
            Timer(
                id="102",
                is_active=False,
                time="20:15:00",
                days=[],
                quantity=30,
                label="",
            ),
        ]

    async def test_get_timers_empty_list_returns_empty_list(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.get_timers(DEVICE_ID_PRIMARY) == []

    @pytest.mark.parametrize(
        "response_override",
        [
            (200, json.dumps({"Error": "device missing"})),
            (200, json.dumps("not-a-list")),
            (404, "Not Found"),
            (500, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            _BadEncodingResponse(200),
            TimeoutError("timed out"),
            aiohttp.ClientConnectionError("down"),
            socket.gaierror("dns error"),
        ],
    )
    async def test_get_timers_non_list_or_error_returns_none(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        response_override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            response_override,  # type: ignore[arg-type]
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.get_timers(DEVICE_ID_PRIMARY) is None


class TestTimerMutations:
    """Tests for enable_timer, disable_timer, delete_timer, set_timer, edit_timer."""

    @pytest.mark.parametrize(
        ("method_name", "endpoint"),
        [
            ("enable_timer", ENDPOINT_ENABLE_TIMER),
            ("disable_timer", ENDPOINT_DISABLE_TIMER),
            ("delete_timer", ENDPOINT_DELETE_TIMER),
        ],
    )
    @pytest.mark.parametrize("success_key", ["Success", "success", "SUCCESS"])
    @pytest.mark.parametrize("success_value", ["done", "Done", "DONE"])
    async def test_id_mutations_success(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        method_name: str,
        endpoint: str,
        success_key: str,
        success_value: str,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            endpoint, (200, json.dumps({success_key: success_value}))
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        method = getattr(client, method_name)
        assert await method("555") is True

        call = fake_dolphin_cloud.get_calls(endpoint)[-1]
        assert call.data == {
            "ID": "555",
            "accessToken": TEST_SESSION_TOKEN,
        }

    @pytest.mark.parametrize(
        ("method_name", "endpoint"),
        [
            ("enable_timer", ENDPOINT_ENABLE_TIMER),
            ("disable_timer", ENDPOINT_DISABLE_TIMER),
            ("delete_timer", ENDPOINT_DELETE_TIMER),
        ],
    )
    @pytest.mark.parametrize(
        "failure_override",
        [
            (200, json.dumps({"Error": "failed"})),
            (200, json.dumps({"Success": "error"})),
            (200, json.dumps({})),
            (200, json.dumps(["done"])),
            (400, HTML_ERROR_BODY),
            (502, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            TimeoutError("timeout"),
            aiohttp.ClientConnectionError("refused"),
        ],
    )
    async def test_id_mutations_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        method_name: str,
        endpoint: str,
        failure_override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            endpoint,
            failure_override,  # type: ignore[arg-type]
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        method = getattr(client, method_name)
        assert await method("555") is False

    @pytest.mark.parametrize(
        ("input_time", "expected_time"),
        [
            ("7:30", "07:30:00"),
            (" 7:30 ", "07:30:00"),
            ("7:30:05", "07:30:05"),
            ("0:00", "00:00:00"),
            ("07:30", "07:30:00"),
            (" 07:30 ", "07:30:00"),
            ("07:30:00", "07:30:00"),
            ("07:30:45", "07:30:45"),
        ],
    )
    async def test_set_timer_recurring_and_time_normalization(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        input_time: str,
        expected_time: str,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        result = await client.set_timer(
            DEVICE_ID_PRIMARY,
            input_time,
            [" 1 ", "", "   ", "3", " 5 "],
            False,
            45,
        )

        assert result is True
        call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)[-1]
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "1,3,5",
            "isOnce": "0",
            "quantity": "45",
            "time": expected_time,
            "accessToken": TEST_SESSION_TOKEN,
        }

    async def test_set_timer_once_clears_days_and_sets_is_once_flag(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        result = await client.set_timer(
            DEVICE_ID_PRIMARY,
            "18:15",
            ["1", "2"],
            True,
            30,
        )

        assert result is True
        call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)[-1]
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "",
            "isOnce": "1",
            "quantity": "30",
            "time": "18:15:00",
            "accessToken": TEST_SESSION_TOKEN,
        }

    async def test_edit_timer_recurring_and_once(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert (
            await client.edit_timer(
                "777",
                DEVICE_ID_PRIMARY,
                "06:45",
                ["Sun", "Tue"],
                False,
                60,
            )
            is True
        )
        recurring_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)[-1]
        assert recurring_call.data == {
            "ID": "777",
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "Sun,Tue",
            "isOnce": "0",
            "quantity": "60",
            "time": "06:45:00",
            "accessToken": TEST_SESSION_TOKEN,
        }

        assert (
            await client.edit_timer(
                "777",
                DEVICE_ID_PRIMARY,
                "21:00:15",
                ["Sun"],
                True,
                25,
            )
            is True
        )
        once_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)[-1]
        assert once_call.data == {
            "ID": "777",
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "",
            "isOnce": "1",
            "quantity": "25",
            "time": "21:00:15",
            "accessToken": TEST_SESSION_TOKEN,
        }

    @pytest.mark.parametrize(
        "failure_override",
        [
            (200, json.dumps({"Error": "bad request"})),
            (500, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            TimeoutError("timeout"),
        ],
    )
    async def test_set_and_edit_timer_failures_return_false(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        failure_override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_SET_TIMER,
            failure_override,  # type: ignore[arg-type]
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_EDIT_TIMER,
            failure_override,  # type: ignore[arg-type]
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert (
            await client.set_timer(DEVICE_ID_PRIMARY, "07:00", [], True, 30)
            is False
        )
        assert (
            await client.edit_timer("777", DEVICE_ID_PRIMARY, "07:00", [], True, 30)
            is False
        )

    async def test_regular_timer_api_optional_label_payload(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert (
            await client.timers.set(
                DEVICE_ID_PRIMARY,
                "07:30",
                ["Sun"],
                False,
                45,
                label="  Morning  ",
            )
            is True
        )
        set_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)[-1]
        assert set_call.data is not None
        assert set_call.data["label"] == "Morning"

        assert (
            await client.timers.set(
                DEVICE_ID_PRIMARY,
                "08:00",
                ["Mon"],
                False,
                50,
                label="   ",
            )
            is True
        )
        set_blank_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)[-1]
        assert set_blank_call.data is not None
        assert "label" not in set_blank_call.data

        assert (
            await client.timers.edit(
                "101",
                DEVICE_ID_PRIMARY,
                "09:00",
                ["Tue"],
                False,
                55,
                label="  Evening ",
            )
            is True
        )
        edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)[-1]
        assert edit_call.data is not None
        assert edit_call.data["label"] == "Evening"

        assert (
            await client.timers.edit(
                "101",
                DEVICE_ID_PRIMARY,
                "09:00",
                ["Tue"],
                False,
                55,
                label="",
            )
            is True
        )
        edit_empty_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)[-1]
        assert edit_empty_call.data is not None
        assert "label" not in edit_empty_call.data

        # DolphinNative wrapper methods forward label properly as well.
        assert (
            await client.set_timer(
                DEVICE_ID_PRIMARY,
                "07:30",
                ["Sun"],
                False,
                45,
                label="  NativeSet ",
            )
            is True
        )
        native_set_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)[-1]
        assert native_set_call.data is not None
        assert native_set_call.data["label"] == "NativeSet"

        assert (
            await client.edit_timer(
                "101",
                DEVICE_ID_PRIMARY,
                "09:00",
                ["Tue"],
                False,
                55,
                label="  NativeEdit ",
            )
            is True
        )
        native_edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)[-1]
        assert native_edit_call.data is not None
        assert native_edit_call.data["label"] == "NativeEdit"


class TestResponseLifecycle:
    """Verify HTTP response objects are properly closed on 200 and error statuses."""

    @pytest.mark.parametrize(
        ("status_code", "body", "expected"),
        [
            (200, json.dumps([_sample_timer_dict()]), 1),
            (500, HTML_ERROR_BODY, None),
            (200, MALFORMED_JSON_BODY, None),
        ],
    )
    async def test_responses_are_closed(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        status_code: int,
        body: str,
        expected: int | None,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        response = FakeClientResponse(status_code, body)
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, response)

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        result = await client.get_timers(DEVICE_ID_PRIMARY)

        if expected is None:
            assert result is None
        else:
            assert result is not None
            assert len(result) == expected
        assert response.closed is True

    async def test_errors_do_not_log_password_or_session_token(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            (500, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            TimeoutError("login timed out"),
            _login_ok(),
        )
        assert await client.login() is False
        assert await client.login() is False
        assert await client.login() is False
        assert await client.login() is True

        fake_dolphin_cloud.queue_response(
            ENDPOINT_GET_TIMERS,
            (500, HTML_ERROR_BODY),
            _BadEncodingResponse(200),
            TimeoutError("timers timed out"),
            aiohttp.ClientConnectionError("refused"),
        )
        for _ in range(4):
            assert await client.get_timers(DEVICE_ID_PRIMARY) is None

        assert caplog.records
        assert TEST_PASSWORD not in caplog.text
        assert TEST_SESSION_TOKEN not in caplog.text


class TestHelpers:
    """Direct unit tests for normalization and response inspection helpers."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("7:30", "07:30:00"),
            (" 7:30 ", "07:30:00"),
            ("7:30:05", "07:30:05"),
            ("0:00", "00:00:00"),
            ("07:30", "07:30:00"),
            ("07:30:00", "07:30:00"),
            ("21:00:15", "21:00:15"),
            ("", ""),
            ("invalid", "invalid"),
            (time(7, 5, 30), "07:05:30"),
            (None, ""),
            (123, ""),
            (["07:00"], ""),
        ],
    )
    def test_normalize_time(self, raw: Any, expected: str) -> None:
        assert _normalize_time(raw) == expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("7:5", "07:05"),
            ("7:30:00", "07:30"),
            ("07:30", "07:30"),
            ("23:59:00", "23:59"),
            (" 7:05 ", "07:05"),
            ("0:00:59", "00:00"),
            ("", ""),
            ("invalid", "invalid"),
            (time(7, 5, 30), "07:05"),
            (None, ""),
            (123, ""),
            (["07:00"], ""),
        ],
    )
    def test_normalize_hhmm(self, raw: Any, expected: str) -> None:
        assert _normalize_hhmm(raw) == expected

    def test_get_case_insensitive_lookup(self) -> None:
        data: dict[Any, Any] = {123: "num", "error": "boom", "Success": "done"}
        assert _get_case_insensitive(data, "Error") == "boom"
        assert _get_case_insensitive(data, "ERROR") == "boom"
        assert _get_case_insensitive(data, "success") == "done"
        assert _get_case_insensitive(data, "Success") == "done"
        assert _get_case_insensitive(data, "missing") is None

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"Error": "Invalid token"}, True),
            ({"error": "Session expired"}, True),
            ({"ERROR": "Auth failure"}, True),
            ({"Error": "wrong password"}, False),
            ({"Error": ""}, False),
            ({"Error": None}, False),
            ({"Error": False}, False),
            ({"Success": "done"}, False),
            (None, False),
            (["list"], False),
        ],
    )
    def test_is_auth_error(self, payload: Any, expected: bool) -> None:
        assert _is_auth_error(payload) is expected

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"Success": "done"}, True),
            ({"success": " DONE "}, True),
            ({"Success": "error"}, False),
            ({"Success": None}, False),
            ({}, False),
            (None, False),
            (["done"], False),
        ],
    )
    def test_is_success(self, payload: Any, expected: bool) -> None:
        assert _is_success(payload) is expected


class TestDiagnosticLogging:
    """Verify diagnostic warning logs on API errors without leaking secrets."""

    async def test_api_error_dict_logs_warning_with_uri_without_secrets(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.WARNING)
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            (200, json.dumps({"Error": "wrong password"})),
            _login_ok(),
        )
        with pytest.raises(DolphinNativeAuthError, match="wrong password"):
            await client.login()
        assert any(
            record.levelno == logging.WARNING
            and ENDPOINT_LOGIN in record.message
            and "wrong password" in record.message
            for record in caplog.records
        )

        caplog.clear()
        assert await client.login() is True

        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps({"Error": "device missing"})),
        )
        assert await client.get_timers(DEVICE_ID_PRIMARY) is None
        assert any(
            record.levelno == logging.WARNING
            and ENDPOINT_GET_TIMERS in record.message
            and "device missing" in record.message
            for record in caplog.records
        )

        caplog.clear()
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_TIMER,
            (200, json.dumps({"error": "timer locked"})),
        )
        assert await client.enable_timer("101") is False
        assert any(
            record.levelno == logging.WARNING
            and ENDPOINT_ENABLE_TIMER in record.message
            and "timer locked" in record.message
            for record in caplog.records
        )
        assert TEST_PASSWORD not in caplog.text
        assert TEST_SESSION_TOKEN not in caplog.text

    async def test_http_auth_error_logs_warning_without_secrets(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.WARNING)
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        fake_dolphin_cloud.queue_response(
            ENDPOINT_GET_TIMERS,
            (401, HTML_ERROR_BODY),
            (200, json.dumps([_sample_timer_dict("101")])),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True
        assert await client.get_timers(DEVICE_ID_PRIMARY) is not None

        assert any(
            record.levelno == logging.WARNING
            and "401" in record.message
            and ENDPOINT_GET_TIMERS in record.message
            for record in caplog.records
        )
        assert TEST_PASSWORD not in caplog.text
        assert TEST_SESSION_TOKEN not in caplog.text
        assert TEST_REFRESHED_TOKEN not in caplog.text

    async def test_success_and_empty_error_do_not_log_warnings(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.WARNING)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_TIMER,
            (200, json.dumps({"Success": "done", "Error": ""})),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.login() is True
        assert await client.get_timers(DEVICE_ID_PRIMARY) == []
        assert await client.enable_timer("101") is True
        assert caplog.records == []


class TestFixedTemperatureNativeApi:
    """Tests for settings, mode toggles, and fixed-temperature timer endpoints."""

    def test_fixed_endpoints_exact_paths(self) -> None:
        assert ENDPOINT_GET_SETTINGS == "/API/getSettings.php"
        assert ENDPOINT_ENABLE_FIXED_TEMPERATURE == "/API/enableFixedTemperature.php"
        assert (
            ENDPOINT_DISABLE_FIXED_TEMPERATURE
            == "/API/disableFixedTemperature.php"
        )
        assert ENDPOINT_GET_FIXED_TIMERS == "/API/getFixedTemperatureTimers.php"
        assert ENDPOINT_SET_FIXED_TIMER == "/API/setFixedTemperatureTimer.php"
        assert ENDPOINT_EDIT_FIXED_TIMER == "/API/editFixedTemperatureTimer.php"
        assert (
            ENDPOINT_DELETE_FIXED_TIMER
            == "/API/deleteFixedTemperatureTimer.php"
        )
        assert (
            ENDPOINT_ENABLE_FIXED_TIMER
            == "/API/enableFixedTemperatureTimer.php"
        )
        assert (
            ENDPOINT_DISABLE_FIXED_TIMER
            == "/API/disableFixedTemperatureTimer.php"
        )

    async def test_get_settings_success_and_payload(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        expected = {"isFixedTemperatureEnabled": "1", "language": "english"}
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS, (200, json.dumps(expected))
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        result = await client.get_settings(DEVICE_ID_PRIMARY)

        assert result == expected
        call = fake_dolphin_cloud.get_calls(ENDPOINT_GET_SETTINGS)[-1]
        assert call.url == "https://api.dolphinboiler.com/API/getSettings.php"
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "accessToken": TEST_SESSION_TOKEN,
        }

    @pytest.mark.parametrize(
        "failure_override",
        [
            (200, json.dumps({"Error": "device not found"})),
            (200, json.dumps({"error": "missing settings"})),
            (200, json.dumps(["not-a-dict"])),
            (500, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            TimeoutError("timeout"),
        ],
    )
    async def test_get_settings_failures_return_none(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        failure_override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            failure_override,  # type: ignore[arg-type]
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.get_settings(DEVICE_ID_PRIMARY) is None

    @pytest.mark.parametrize(
        ("method_name", "endpoint"),
        [
            ("enable_fixed_temperature", ENDPOINT_ENABLE_FIXED_TEMPERATURE),
            ("disable_fixed_temperature", ENDPOINT_DISABLE_FIXED_TEMPERATURE),
        ],
    )
    async def test_fixed_temperature_mode_toggles_success_and_failure(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        method_name: str,
        endpoint: str,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(endpoint, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        method = getattr(client, method_name)
        assert await method(DEVICE_ID_PRIMARY) is True
        call = fake_dolphin_cloud.get_calls(endpoint)[-1]
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_SESSION_TOKEN,
        }

        fake_dolphin_cloud.set_error(
            endpoint, (200, json.dumps({"Success": "error"}))
        )
        assert await method(DEVICE_ID_PRIMARY) is False

    async def test_get_fixed_timers_parses_and_handles_failures(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _sample_fixed_timer_dict("201"),
                        {"ID": "", "beginTime": "08:00"},
                        "bad-entry",
                        _sample_fixed_timer_dict(
                            "202",
                            is_active="0",
                            begin_time="22:00",
                            end_time="06:00",
                            day="Sun,Mon,Tue,Wed,Thu,Fri,Sat",
                            is_once="1",
                            is_target_on_start="0",
                            trigger_threshold="0",
                            temperature="48",
                            label="",
                            is_temperature_reduction="1",
                            max_showers="3",
                        ),
                    ]
                ),
            ),
        )
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        timers = await client.get_fixed_timers(DEVICE_ID_PRIMARY)

        assert timers == [
            FixedTemperatureTimer(
                id="201",
                is_active=True,
                begin_time="07:00",
                end_time="08:30",
                days=["Sun", "Tue", "Thu"],
                is_once=False,
                is_target_on_start=True,
                trigger_threshold=5,
                temperature=52,
                label="Morning",
                is_temperature_reduction="0",
                max_showers="0",
            ),
            FixedTemperatureTimer(
                id="202",
                is_active=False,
                begin_time="22:00",
                end_time="06:00",
                days=["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
                is_once=True,
                is_target_on_start=False,
                trigger_threshold=0,
                temperature=48,
                label="",
                is_temperature_reduction="1",
                max_showers="3",
            ),
        ]
        call = fake_dolphin_cloud.get_calls(ENDPOINT_GET_FIXED_TIMERS)[-1]
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "accessToken": TEST_SESSION_TOKEN,
        }

        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS, (500, HTML_ERROR_BODY)
        )
        assert await client.get_fixed_timers(DEVICE_ID_PRIMARY) is None

    @pytest.mark.parametrize(
        ("begin_in", "end_in", "expected_begin", "expected_end"),
        [
            ("7:5", "8:9", "07:05", "08:09"),
            ("7:30:00", "23:59:00", "07:30", "23:59"),
            ("07:30", "08:00", "07:30", "08:00"),
        ],
    )
    async def test_set_fixed_timer_recurring_payload_and_hhmm(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        begin_in: str,
        end_in: str,
        expected_begin: str,
        expected_end: str,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        result = await client.set_fixed_timer(
            DEVICE_ID_PRIMARY,
            begin_in,
            end_in,
            [" Sun ", "", "Wed"],
            False,
            55,
            4,
            False,
        )

        assert result is True
        call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)[-1]
        assert call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "Sun,Wed",
            "isOnce": "0",
            "appVersion": "3.8",
            "beginTime": expected_begin,
            "endTime": expected_end,
            "isTargetOnStart": "0",
            "isTemperatureReduction": "0",
            "maxShowers": "0",
            "temperature": "55",
            "triggerThreshold": "4",
            "accessToken": TEST_SESSION_TOKEN,
        }

    async def test_set_fixed_timer_once_clears_days_and_edit_fixed_timer(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert (
            await client.set_fixed_timer(
                DEVICE_ID_PRIMARY,
                "23:59:00",
                "00:00:00",
                ["Sun", "Mon"],
                True,
                60,
                0,
                True,
            )
            is True
        )
        set_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)[-1]
        assert set_call.data == {
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "",
            "isOnce": "1",
            "appVersion": "3.8",
            "beginTime": "23:59",
            "endTime": "00:00",
            "isTargetOnStart": "1",
            "isTemperatureReduction": "0",
            "maxShowers": "0",
            "temperature": "60",
            "triggerThreshold": "0",
            "accessToken": TEST_SESSION_TOKEN,
        }

        assert (
            await client.edit_fixed_timer(
                "901",
                DEVICE_ID_PRIMARY,
                "7:5",
                "9:30:00",
                ["Fri", "Sat"],
                False,
                48,
                10,
                True,
            )
            is True
        )
        edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert edit_call.data == {
            "ID": "901",
            "deviceName": DEVICE_ID_PRIMARY,
            "email": TEST_USERNAME,
            "day": "Fri,Sat",
            "isOnce": "0",
            "appVersion": "3.8",
            "beginTime": "07:05",
            "endTime": "09:30",
            "isTargetOnStart": "1",
            "isTemperatureReduction": "0",
            "maxShowers": "0",
            "temperature": "48",
            "triggerThreshold": "10",
            "accessToken": TEST_SESSION_TOKEN,
        }

    async def test_fixed_timer_id_mutations_payloads_and_failures(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        for endpoint in (
            ENDPOINT_ENABLE_FIXED_TIMER,
            ENDPOINT_DISABLE_FIXED_TIMER,
            ENDPOINT_DELETE_FIXED_TIMER,
        ):
            fake_dolphin_cloud.set_error(endpoint, _done_ok())

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert await client.enable_fixed_timer("88") is True
        assert fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_FIXED_TIMER)[-1].data == {
            "ID": "88",
            "appVersion": "3.8",
            "accessToken": TEST_SESSION_TOKEN,
        }

        assert await client.disable_fixed_timer("88") is True
        assert fake_dolphin_cloud.get_calls(ENDPOINT_DISABLE_FIXED_TIMER)[-1].data == {
            "ID": "88",
            "accessToken": TEST_SESSION_TOKEN,
        }

        assert await client.delete_fixed_timer("88") is True
        assert fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_FIXED_TIMER)[-1].data == {
            "ID": "88",
            "accessToken": TEST_SESSION_TOKEN,
        }

        for endpoint in (
            ENDPOINT_ENABLE_FIXED_TIMER,
            ENDPOINT_DISABLE_FIXED_TIMER,
            ENDPOINT_DELETE_FIXED_TIMER,
        ):
            fake_dolphin_cloud.set_error(
                endpoint, (200, json.dumps({"Success": "error"}))
            )

        assert await client.enable_fixed_timer("88") is False
        assert await client.disable_fixed_timer("88") is False
        assert await client.delete_fixed_timer("88") is False

    @pytest.mark.parametrize(
        "first_failure",
        [
            (HTTPStatus.UNAUTHORIZED, HTML_ERROR_BODY),
            (HTTPStatus.FORBIDDEN, HTML_ERROR_BODY),
            (200, json.dumps({"Error": "Session expired"})),
        ],
    )
    async def test_fixed_methods_reauth_retry_and_failure_handling(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
        first_failure: tuple[int, str],
    ) -> None:
        fake_dolphin_cloud.queue_response(
            ENDPOINT_LOGIN,
            _login_ok(TEST_SESSION_TOKEN),
            _login_ok(TEST_REFRESHED_TOKEN),
        )
        fake_dolphin_cloud.queue_response(
            ENDPOINT_GET_SETTINGS,
            first_failure,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        fake_dolphin_cloud.queue_response(
            ENDPOINT_SET_FIXED_TIMER,
            _done_ok(),
        )

        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)
        assert await client.login() is True

        settings = await client.get_settings(DEVICE_ID_PRIMARY)
        assert settings == {"isFixedTemperatureEnabled": "1"}
        assert client.session_token == TEST_REFRESHED_TOKEN
        assert (
            await client.set_fixed_timer(
                DEVICE_ID_PRIMARY, "07:00", "08:00", ["Sun"], False, 50, 2, True
            )
            is True
        )

        for failure in (
            (500, HTML_ERROR_BODY),
            (200, MALFORMED_JSON_BODY),
            TimeoutError("timed out"),
            (200, json.dumps({"Success": "nope"})),
        ):
            fake_dolphin_cloud.set_error(
                ENDPOINT_SET_FIXED_TIMER,
                failure,  # type: ignore[arg-type]
            )
            fake_dolphin_cloud.set_error(
                ENDPOINT_EDIT_FIXED_TIMER,
                failure,  # type: ignore[arg-type]
            )
            assert (
                await client.set_fixed_timer(
                    DEVICE_ID_PRIMARY,
                    "07:00",
                    "08:00",
                    ["Sun"],
                    False,
                    50,
                    2,
                    True,
                )
                is False
            )
            assert (
                await client.edit_fixed_timer(
                    "901",
                    DEVICE_ID_PRIMARY,
                    "07:00",
                    "08:00",
                    ["Sun"],
                    False,
                    50,
                    2,
                    True,
                )
                is False
            )

    async def test_fixed_timer_api_optional_label_payload(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        assert (
            await client.fixed_timers.set(
                DEVICE_ID_PRIMARY,
                "07:00",
                "08:00",
                ["Sun"],
                False,
                50,
                4,
                True,
                label="  Morning  ",
            )
            is True
        )
        set_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)[-1]
        assert set_call.data is not None
        assert set_call.data["label"] == "Morning"

        assert (
            await client.fixed_timers.set(
                DEVICE_ID_PRIMARY,
                "07:00",
                "08:00",
                ["Sun"],
                False,
                50,
                4,
                True,
                label="   ",
            )
            is True
        )
        set_blank_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)[-1]
        assert set_blank_call.data is not None
        assert "label" not in set_blank_call.data

        assert (
            await client.fixed_timers.edit(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
                label=" Evening ",
            )
            is True
        )
        edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert edit_call.data is not None
        assert edit_call.data["label"] == "Evening"

        assert (
            await client.fixed_timers.edit(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
            )
            is True
        )
        edit_omitted_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert edit_omitted_call.data is not None
        assert "label" not in edit_omitted_call.data

        # DolphinNative wrapper methods forward label properly as well.
        assert (
            await client.set_fixed_timer(
                DEVICE_ID_PRIMARY,
                "07:00",
                "08:00",
                ["Sun"],
                False,
                50,
                4,
                True,
                label="  NativeFixedSet ",
            )
            is True
        )
        native_set_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)[-1]
        assert native_set_call.data is not None
        assert native_set_call.data["label"] == "NativeFixedSet"

        assert (
            await client.edit_fixed_timer(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
                label="  NativeFixedEdit ",
            )
            is True
        )
        native_edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert native_edit_call.data is not None
        assert native_edit_call.data["label"] == "NativeFixedEdit"

    async def test_fixed_timer_edit_preserves_passthrough_fields(
        self,
        fake_dolphin_cloud: FakeDolphinCloud,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
        client = DolphinNative(client_session, TEST_USERNAME, TEST_PASSWORD)

        # Creating a new fixed timer always sends "0" for both fields.
        assert (
            await client.fixed_timers.set(
                DEVICE_ID_PRIMARY,
                "07:00",
                "08:00",
                ["Sun"],
                False,
                50,
                4,
                True,
            )
            is True
        )
        set_call = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)[-1]
        assert set_call.data is not None
        assert set_call.data["isTemperatureReduction"] == "0"
        assert set_call.data["maxShowers"] == "0"

        # fixed_timers.edit forwards non-zero stripped values verbatim.
        assert (
            await client.fixed_timers.edit(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
                is_temperature_reduction=" 1 ",
                max_showers=" 3 ",
            )
            is True
        )
        edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert edit_call.data is not None
        assert edit_call.data["isTemperatureReduction"] == "1"
        assert edit_call.data["maxShowers"] == "3"

        # fixed_timers.edit falls back to "0" for blank/whitespace values.
        assert (
            await client.fixed_timers.edit(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
                is_temperature_reduction="",
                max_showers="   ",
            )
            is True
        )
        edit_blank_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert edit_blank_call.data is not None
        assert edit_blank_call.data["isTemperatureReduction"] == "0"
        assert edit_blank_call.data["maxShowers"] == "0"

        # DolphinNative.edit_fixed_timer forwards passthrough values verbatim.
        assert (
            await client.edit_fixed_timer(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
                is_temperature_reduction=" 2 ",
                max_showers=" 4 ",
            )
            is True
        )
        native_edit_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert native_edit_call.data is not None
        assert native_edit_call.data["isTemperatureReduction"] == "2"
        assert native_edit_call.data["maxShowers"] == "4"

        # DolphinNative.edit_fixed_timer defaults to "0" when omitted.
        assert (
            await client.edit_fixed_timer(
                "901",
                DEVICE_ID_PRIMARY,
                "07:30",
                "09:00",
                ["Mon"],
                False,
                52,
                3,
                False,
            )
            is True
        )
        default_call = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)[-1]
        assert default_call.data is not None
        assert default_call.data["isTemperatureReduction"] == "0"
        assert default_call.data["maxShowers"] == "0"
