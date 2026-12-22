"""Shared fixtures and two-layer mocks for Dolphin integration tests."""

from __future__ import annotations

import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Coroutine,
    Generator,
    Iterable,
    Iterator,
)
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import frame
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.syrupy import HomeAssistantSnapshotExtension
from syrupy.assertion import SnapshotAssertion

from custom_components.dolphin_boiler.API.models import Device, User
from custom_components.dolphin_boiler.const import CONF_PASSWORD, CONF_USERNAME, DOMAIN
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    AUTH_FAILED_BODY,
    DEFAULT_ESTIMATED_TARGET_TIME,
    DEVICE_ID_PRIMARY,
    TEST_API_KEY,
    TEST_PASSWORD,
    TEST_USERNAME,
    make_command_ok_payload,
    make_devices_payload,
    make_main_screen_data,
)

ErrorRule = (
    BaseException
    | type[BaseException]
    | tuple[int, str]
    | Callable[[str, str, dict[str, Any] | None], Any]
)


@dataclass(slots=True)
class RecordedCall:
    """Single HTTP request captured by FakeDolphinCloud."""

    method: str
    path: str
    url: str
    data: dict[str, Any] | None
    timeout: Any


class FakeClientResponse:
    """Minimal aiohttp.ClientResponse double returned by FakeDolphinCloud."""

    def __init__(self, status: int = 200, body: str = "") -> None:
        self.status = status
        self._body = body
        self.closed = False

    async def text(self, encoding: str | None = None) -> str:
        """Return response body text."""
        return self._body

    def release(self) -> None:
        """Release response resources."""
        self.closed = True

    def close(self) -> None:
        """Close response."""
        self.closed = True

    async def __aenter__(self) -> FakeClientResponse:
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        self.close()


class _FakeRequestContextManager:
    """Minimal async context manager mirroring aiohttp._RequestContextManager."""

    def __init__(self, coro: Coroutine[Any, Any, FakeClientResponse]) -> None:
        self._coro = coro
        self._resp: FakeClientResponse | None = None

    async def __aenter__(self) -> FakeClientResponse:
        self._resp = await self._coro
        return self._resp

    async def __aexit__(self, *_exc_info: object) -> None:
        if self._resp is not None:
            self._resp.release()

    def __await__(self) -> Generator[Any, None, FakeClientResponse]:
        return self._coro.__await__()


class FakeDolphinCloud:
    """Layer 1 stateful HTTP transport mock for Dolphin Cloud PHP endpoints."""

    def __init__(
        self,
        *,
        username: str = TEST_USERNAME,
        password: str = TEST_PASSWORD,
        api_key: str = TEST_API_KEY,
        devices: list[dict[str, Any]] | None = None,
        device_states: dict[str, dict[str, Any]] | None = None,
        energy_meters: dict[str, str] | None = None,
    ) -> None:
        self.valid_credentials: dict[str, str] = {username: password}
        self.api_key: str = api_key
        self.devices: list[dict[str, Any]] = (
            make_devices_payload() if devices is None else deepcopy(devices)
        )
        self.device_states: dict[str, dict[str, Any]] = {}
        if device_states is not None:
            for dev_id, state in device_states.items():
                self.device_states[dev_id] = deepcopy(state)
        for device in self.devices:
            dev_name = device.get("deviceName")
            if isinstance(dev_name, str) and dev_name not in self.device_states:
                self.device_states[dev_name] = make_main_screen_data()

        if energy_meters is not None:
            self.energy_meters: dict[str, str] = dict(energy_meters)
        else:
            self.energy_meters = {
                str(device["deviceName"]): "1"
                for device in self.devices
                if isinstance(device.get("deviceName"), str)
            }

        self.calls: list[RecordedCall] = []
        self.global_error: ErrorRule | FakeClientResponse | None = None
        self.endpoint_errors: dict[str, ErrorRule | FakeClientResponse] = {}
        self.endpoint_queues: dict[str, list[ErrorRule | FakeClientResponse]] = (
            defaultdict(list)
        )

    def set_error(
        self, path: str, error: ErrorRule | FakeClientResponse
    ) -> None:
        """Persistently override responses for a given endpoint path."""
        self.endpoint_errors[path] = error

    def clear_error(self, path: str | None = None) -> None:
        """Clear persistent error override for one path or all paths."""
        if path is None:
            self.endpoint_errors.clear()
            self.global_error = None
        else:
            self.endpoint_errors.pop(path, None)

    def queue_response(
        self, path: str, *items: ErrorRule | FakeClientResponse
    ) -> None:
        """Queue one-shot responses or exceptions (FIFO) for an endpoint path."""
        self.endpoint_queues[path].extend(items)

    def set_device_state(self, device_name: str, **updates: Any) -> None:
        """Update stored cloud state for a device."""
        state = self.device_states.setdefault(device_name, make_main_screen_data())
        state.update(deepcopy(updates))

    def get_calls(self, path: str | None = None) -> list[RecordedCall]:
        """Return recorded HTTP calls, optionally filtered by URI path."""
        if path is None:
            return list(self.calls)
        return [call for call in self.calls if call.path == path]

    def clear_calls(self) -> None:
        """Clear recorded HTTP call history."""
        self.calls.clear()

    def _resolve_override(
        self,
        rule: ErrorRule | FakeClientResponse,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
    ) -> FakeClientResponse:
        if isinstance(rule, BaseException):
            raise rule
        if isinstance(rule, type) and issubclass(rule, BaseException):
            raise rule()
        if isinstance(rule, FakeClientResponse):
            return rule
        if isinstance(rule, tuple):
            status, body = rule
            return FakeClientResponse(status=status, body=body)
        result = rule(method, path, payload)
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, FakeClientResponse):
            return result
        if isinstance(result, tuple):
            status, body = result
            return FakeClientResponse(status=status, body=body)
        return FakeClientResponse(status=200, body=str(result))

    def _is_authorized(self, payload: dict[str, Any]) -> bool:
        return payload.get("API_Key") == self.api_key

    async def handle_request(
        self,
        method: str,
        url: Any,
        *,
        data: Any = None,
        timeout: Any = None,
        **_kwargs: Any,
    ) -> FakeClientResponse:
        """Drop-in replacement for aiohttp.ClientSession.request."""
        path = getattr(url, "path", str(url))
        payload = dict(data) if isinstance(data, dict) else None
        self.calls.append(
            RecordedCall(
                method=method,
                path=path,
                url=str(url),
                data=deepcopy(payload),
                timeout=timeout,
            )
        )

        if self.global_error is not None:
            return self._resolve_override(self.global_error, method, path, payload)

        if self.endpoint_queues.get(path):
            rule = self.endpoint_queues[path].pop(0)
            return self._resolve_override(rule, method, path, payload)

        if path in self.endpoint_errors:
            return self._resolve_override(
                self.endpoint_errors[path], method, path, payload
            )

        body_data = payload or {}
        return self._dispatch(path, body_data)

    def request_context(
        self,
        method: str,
        url: Any,
        *,
        data: Any = None,
        timeout: Any = None,
        **kwargs: Any,
    ) -> _FakeRequestContextManager:
        """Return an async context manager mirroring aiohttp.ClientSession.request."""
        return _FakeRequestContextManager(
            self.handle_request(method, url, data=data, timeout=timeout, **kwargs)
        )

    def _dispatch(
        self, path: str, payload: dict[str, Any]
    ) -> FakeClientResponse:
        if path == API_ENDPOINTS["get_api_key"]:
            email = payload.get("email")
            password = payload.get("password")
            if isinstance(email, str) and self.valid_credentials.get(email) == password:
                return FakeClientResponse(200, self.api_key)
            return FakeClientResponse(200, AUTH_FAILED_BODY)

        if path == API_ENDPOINTS["get_devices"]:
            if not self._is_authorized(payload):
                return FakeClientResponse(
                    200, json.dumps({"Error": "Authentication failure"})
                )
            return FakeClientResponse(200, json.dumps(self.devices))

        device_name = str(payload.get("deviceName", ""))

        if path == API_ENDPOINTS["get_main_screen_data"]:
            if not self._is_authorized(payload):
                return FakeClientResponse(
                    200, json.dumps({"Error": "Authentication failure"})
                )
            if device_name not in self.device_states:
                return FakeClientResponse(
                    200, json.dumps({"Error": "wifi_timeout"})
                )
            return FakeClientResponse(
                200, json.dumps(self.device_states[device_name])
            )

        if path == API_ENDPOINTS["is_energy_meter"]:
            if not self._is_authorized(payload):
                return FakeClientResponse(
                    200, json.dumps({"Error": "Authentication failure"})
                )
            meter_value = self.energy_meters.get(device_name, "0")
            return FakeClientResponse(
                200, json.dumps({"isEnergyMeter": meter_value})
            )

        if path in (
            API_ENDPOINTS["turn_on_manually"],
            API_ENDPOINTS["turn_off_manually"],
            API_ENDPOINTS["enable_shabbat"],
            API_ENDPOINTS["disable_shabbat"],
            API_ENDPOINTS["set_fixed_temperature"],
            API_ENDPOINTS["turn_off_fixed_temperature"],
        ) and not self._is_authorized(payload):
            return FakeClientResponse(
                200, json.dumps({"Error": "Authentication failure"})
            )

        if path == API_ENDPOINTS["turn_on_manually"]:
            if device_name in self.device_states:
                state = self.device_states[device_name]
                state["Power"] = "ON"
                if "temperature" in payload:
                    with contextlib.suppress(TypeError, ValueError):
                        state["targetTemperature"] = float(payload["temperature"])
                if not state.get("Energy"):
                    state["Energy"] = 10.5
                if not state.get("estimatedTargetTime"):
                    state["estimatedTargetTime"] = DEFAULT_ESTIMATED_TARGET_TIME
            return FakeClientResponse(200, json.dumps(make_command_ok_payload()))

        if path == API_ENDPOINTS["turn_off_manually"]:
            if device_name in self.device_states:
                state = self.device_states[device_name]
                state["Power"] = "OFF"
                state["Energy"] = 0
                state["estimatedTargetTime"] = None
            return FakeClientResponse(200, json.dumps(make_command_ok_payload()))

        if path == API_ENDPOINTS["enable_shabbat"]:
            if device_name in self.device_states:
                self.device_states[device_name]["Shabbat"] = "ON"
            return FakeClientResponse(200, json.dumps(make_command_ok_payload()))

        if path == API_ENDPOINTS["disable_shabbat"]:
            if device_name in self.device_states:
                self.device_states[device_name].pop("Shabbat", None)
            return FakeClientResponse(200, json.dumps(make_command_ok_payload()))

        if path == API_ENDPOINTS["set_fixed_temperature"]:
            if device_name in self.device_states:
                state = self.device_states[device_name]
                state["fixedTemperature"] = "ON"
                if "temperature" in payload:
                    with contextlib.suppress(TypeError, ValueError):
                        state["targetTemperature"] = float(payload["temperature"])
            return FakeClientResponse(200, json.dumps(make_command_ok_payload()))

        if path == API_ENDPOINTS["turn_off_fixed_temperature"]:
            if device_name in self.device_states:
                self.device_states[device_name]["fixedTemperature"] = "OFF"
            return FakeClientResponse(200, json.dumps(make_command_ok_payload()))

        return FakeClientResponse(404, "Not Found")


class UsageReportCollector(logging.Handler):
    """Collect Home Assistant usage reports naming this integration."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.reports: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if f"integration '{DOMAIN}'" in message:
            self.reports.append(message)


@pytest.fixture(autouse=True)
def fail_on_usage_reports() -> Iterator[None]:
    """Fail any test in which Home Assistant reports deprecated usage.

    Home Assistant reports each usage once per process, so every test starts
    with an empty record of what was already reported.
    """
    collector = UsageReportCollector()
    frame_logger = logging.getLogger(frame.__name__)
    frame_logger.addHandler(collector)
    with patch.object(frame, "_REPORTED_INTEGRATIONS", set()):
        yield
    frame_logger.removeHandler(collector)
    assert not collector.reports, "\n".join(collector.reports)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    fail_on_usage_reports: None,
    enable_custom_integrations: None,
) -> Iterator[None]:
    """Enable custom integrations for all Home Assistant tests.

    fail_on_usage_reports comes first so it also covers the teardown of hass.
    """
    yield


@pytest.fixture
def fake_dolphin_cloud() -> Iterator[FakeDolphinCloud]:
    """Provide a stateful FakeDolphinCloud patched onto aiohttp.ClientSession."""
    cloud = FakeDolphinCloud()
    with patch.object(
        aiohttp.ClientSession, "request", new=cloud.request_context
    ):
        yield cloud


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Create a canonical MockConfigEntry for Dolphin."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
        },
        entry_id="dolphin_test_entry",
    )


@pytest.fixture(scope="session")
def mock_bluetooth_adapters() -> Generator[None]:
    """Override the plugin's Bluetooth adapter patching.

    habluetooth 10 removed ``habluetooth.util.recover_adapter``, which the
    plugin's autouse fixture of the same name patches, so every test errors
    at setup. This integration does not use Bluetooth.
    """
    yield


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "custom_components.dolphin_boiler.async_setup_entry",
        return_value=True,
    ) as mock_setup:
        yield mock_setup


@contextlib.asynccontextmanager
async def setup_platform_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    platforms: list[Platform],
) -> AsyncGenerator[MockConfigEntry]:
    """Set up Dolphin with only the specified platforms loaded and unload cleanly."""
    with patch("custom_components.dolphin_boiler.PLATFORMS", platforms):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        try:
            yield config_entry
        finally:
            if config_entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(config_entry.entry_id)
                await hass.async_block_till_done()


def make_add_entities_collector() -> (
    tuple[list[Entity], AddConfigEntryEntitiesCallback]
):
    """Return a collected-entities list and a typed AddConfigEntryEntitiesCallback."""
    added: list[Entity] = []

    def _add_entities(
        new_entities: Iterable[Entity],
        update_before_add: bool = False,
        *,
        config_subentry_id: str | None = None,
    ) -> None:
        added.extend(new_entities)

    return added, _add_entities


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> AsyncIterator[MockConfigEntry]:
    """Set up the Dolphin integration in HA backed by FakeDolphinCloud."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    yield mock_config_entry
    if mock_config_entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.fixture
def mock_dolphin() -> Iterator[MagicMock]:
    """Layer 2 mock patching Dolphin directly for isolated HA tests."""
    client = MagicMock()

    async def _get_api_key(user: User, _password: str) -> User:
        user.api = TEST_API_KEY
        return user

    async def _get_devices(user: User) -> User:
        user.device = make_devices_payload()
        return user

    async def _login(email: str, password: str) -> User:
        user = User()
        user.email = email
        await _get_api_key(user, password)
        await _get_devices(user)
        return user

    async def _update(_user: User) -> dict[str, Device]:
        return {DEVICE_ID_PRIMARY: Device(make_main_screen_data())}

    client.getAPIKey = AsyncMock(side_effect=_get_api_key)
    client.getDevices = AsyncMock(side_effect=_get_devices)
    client.login = AsyncMock(side_effect=_login)
    client.update = AsyncMock(side_effect=_update)
    client.isEnergyMeter = AsyncMock(return_value="1")
    client.turnOnManually = AsyncMock(return_value=None)
    client.turnOffManually = AsyncMock(return_value=None)
    client.enableShabbat = AsyncMock(return_value=None)
    client.disableShabbat = AsyncMock(return_value=None)
    client.turnOnFixedTemperature = AsyncMock(return_value=None)
    client.turnOffFixedTemperature = AsyncMock(return_value=None)

    with (
        patch(
            "custom_components.dolphin_boiler.Dolphin",
            return_value=client
            ),
        patch(
            "custom_components.dolphin_boiler.config_flow.Dolphin",
            return_value=client
            ),
    ):
        yield client


@pytest.fixture
def snapshot(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    """Return snapshot assertion fixture with the Home Assistant extension."""
    return snapshot.use_extension(HomeAssistantSnapshotExtension)
