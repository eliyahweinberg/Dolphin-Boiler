"""Tests for Dolphin integration setup, unload lifecycle, and UpdateCoordinator."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components import persistent_notification
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.dolphin_boiler import (
    async_migrate_entry,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.dolphin_boiler.API.dolphin import Dolphin
from custom_components.dolphin_boiler.API.dolphin_native import (
    ENDPOINT_GET_FIXED_TIMERS,
    ENDPOINT_GET_SETTINGS,
    ENDPOINT_GET_TIMERS,
    ENDPOINT_LOGIN,
    DolphinNative,
    DolphinNativeAuthError,
)
from custom_components.dolphin_boiler.API.models import (
    Device,
    FixedTemperatureTimer,
    Timer,
    User,
)
from custom_components.dolphin_boiler.API.timer_api import (
    FixedTimerApi,
    RegularTimerApi,
)
from custom_components.dolphin_boiler.const import (
    ATTR_DAYS,
    ATTR_QUANTITY,
    ATTR_TIME,
    CONF_ENABLE_NATIVE_API,
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    LEGACY_TIMER_UNIQUE_ID_MARKER,
    OFFLINE_NOTIFY_AFTER,
    SCHEDULE_UNIQUE_ID_MARKER,
    SERVICE_DELETE_FIXED_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_EDIT_FIXED_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_SET_FIXED_SCHEDULE,
    SERVICE_SET_SCHEDULE,
    UPDATE_INTERVAL,
)
from custom_components.dolphin_boiler.coordinator import (
    UpdateCoordinator,
    extract_entry_credentials,
)
from custom_components.dolphin_boiler.outage import get_outage_tracker
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    AUTH_FAILED_BODY,
    DEVICE_ID_NO_NICKNAME,
    DEVICE_ID_PRIMARY,
    DEVICE_ID_SECONDARY,
    DEVICE_NICKNAME_PRIMARY,
    HTML_ERROR_BODY,
    TEST_API_KEY,
    TEST_PASSWORD,
    TEST_USERNAME,
    make_main_screen_data,
    make_multi_devices_payload,
)


def _native_login_ok(token: str = "native-session-token") -> tuple[int, str]:
    """Return a successful /API/login.php response tuple."""
    return (200, json.dumps({"sessionToken": token}))


def _native_login_failed() -> tuple[int, str]:
    """Return a failed /API/login.php response tuple."""
    return (200, json.dumps({"Error": "Invalid authentication"}))


def _track_persistent_notifications(
    hass: HomeAssistant,
) -> dict[str, persistent_notification.Notification]:
    """Track active persistent notifications via HA's public callback API."""
    active: dict[str, persistent_notification.Notification] = {}

    @callback
    def _on_update(
        update_type: persistent_notification.UpdateType,
        notifications: dict[str, persistent_notification.Notification],
    ) -> None:
        if update_type is persistent_notification.UpdateType.REMOVED:
            for notification_id in notifications:
                active.pop(notification_id, None)
        else:
            active.update(notifications)

    persistent_notification.async_register_callback(hass, _on_update)
    return active


def _sample_timer_dict(
    timer_id: str = "101",
    *,
    is_active: str = "1",
    time: str = "07:30:00",
    day: str = "1,3,5",
    quantity: str = "45",
    label: str = "Morning",
) -> dict[str, Any]:
    """Build a canonical /API/getTimers.php item dict."""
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
    day: str = "Sun,Tue",
    is_once: str = "0",
    is_target_on_start: str = "1",
    trigger_threshold: str = "4",
    temperature: str = "52",
    label: str = "Fixed",
) -> dict[str, Any]:
    """Build a canonical /API/getFixedTemperatureTimers.php item dict."""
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
    }


_ALL_SCHEDULE_SERVICES = (
    SERVICE_SET_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_SET_FIXED_SCHEDULE,
    SERVICE_EDIT_FIXED_SCHEDULE,
    SERVICE_DELETE_FIXED_SCHEDULE,
)


class TestSetupAndUnloadLifecycle:
    """Tests for async_setup_entry and async_unload_entry."""

    @pytest.mark.parametrize(
        "bad_data",
        [
            {},
            {CONF_USERNAME: TEST_USERNAME},
            {CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: "", CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: "   ", CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: ""},
            {CONF_USERNAME: None, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: 12345, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: None},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: 999},
        ],
    )
    async def test_setup_entry_raises_config_entry_error_on_invalid_entry_data(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        bad_data: dict[str, Any],
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="bad-entry",
            data=bad_data,
            entry_id="dolphin_bad_entry",
        )
        entry.add_to_hass(hass)

        with pytest.raises(ConfigEntryError, match="no credentials"):
            await async_setup_entry(hass, entry)

        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert fake_dolphin_cloud.calls == []
        assert not hasattr(entry, "runtime_data")

    async def test_setup_and_unload_entry_lifecycle(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mock_config_entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.LOADED
        coordinator: UpdateCoordinator = mock_config_entry.runtime_data
        assert isinstance(coordinator, UpdateCoordinator)
        shared_session = async_get_clientsession(hass)
        assert coordinator.dolphin.session is shared_session
        assert not shared_session.closed
        assert DEVICE_ID_PRIMARY in coordinator.data
        assert isinstance(coordinator.data[DEVICE_ID_PRIMARY], Device)
        assert coordinator.update_interval == UPDATE_INTERVAL

        # Verify all expected setup API endpoints were invoked
        paths = [call.path for call in fake_dolphin_cloud.calls]
        assert API_ENDPOINTS["get_api_key"] in paths
        assert API_ENDPOINTS["get_devices"] in paths
        assert API_ENDPOINTS["get_main_screen_data"] in paths
        assert API_ENDPOINTS["is_energy_meter"] in paths
        for svc in _ALL_SCHEDULE_SERVICES:
            assert hass.services.has_service(DOMAIN, svc)

        # Unload clears runtime_data without closing HA's shared ClientSession;
        # domain services remain registered and validate loaded entries.
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
        assert not shared_session.closed
        assert not hasattr(mock_config_entry, "runtime_data")
        for svc in _ALL_SCHEDULE_SERVICES:
            assert hass.services.has_service(DOMAIN, svc)
        with pytest.raises(ServiceValidationError, match="No Dolphin devices"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_SCHEDULE,
                {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
                blocking=True,
            )

    async def test_setup_entry_bad_credentials_fails_with_setup_error(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            (200, AUTH_FAILED_BODY),
        )
        mock_config_entry.add_to_hass(hass)
        shared_session = async_get_clientsession(hass)

        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
        assert not shared_session.closed
        assert not hasattr(mock_config_entry, "runtime_data")
        assert (
            len(
                list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
            )
            == 1
        )

    @pytest.mark.parametrize(
        "override",
        [
            (200, HTML_ERROR_BODY),
            (500, "Server Error"),
            TimeoutError("timeout"),
        ],
    )
    async def test_setup_entry_transient_login_failure_retries_and_keeps_session_open(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            override,  # type: ignore[arg-type]
        )
        mock_config_entry.add_to_hass(hass)
        shared_session = async_get_clientsession(hass)

        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not shared_session.closed
        assert not hasattr(mock_config_entry, "runtime_data")

    @pytest.mark.parametrize(
        "override",
        [
            (500, "Server Error"),
            (200, json.dumps({"error": "unauthorized"})),
            aiohttp.ClientConnectionError("connection dropped"),
        ],
    )
    async def test_setup_entry_get_devices_failure_retries_and_keeps_session_open(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            override,  # type: ignore[arg-type]
        )
        mock_config_entry.add_to_hass(hass)
        shared_session = async_get_clientsession(hass)

        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not shared_session.closed
        assert not hasattr(mock_config_entry, "runtime_data")

    async def test_setup_entry_first_refresh_failure_retries_and_keeps_session_open(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            (502, HTML_ERROR_BODY),
        )
        mock_config_entry.add_to_hass(hass)
        shared_session = async_get_clientsession(hass)

        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not shared_session.closed
        assert not hasattr(mock_config_entry, "runtime_data")

    async def test_setup_entry_forward_failure_cleans_data_keeps_session_open(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mock_config_entry.add_to_hass(hass)
        shared_session = async_get_clientsession(hass)

        with patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new=AsyncMock(side_effect=RuntimeError("platform setup failed")),
        ):
            assert not await hass.config_entries.async_setup(
                mock_config_entry.entry_id
            )
            await hass.async_block_till_done()

        assert not shared_session.closed
        assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
        assert (
            mock_config_entry
            not in hass.config_entries.async_loaded_entries(DOMAIN)
        )

    async def test_setup_entry_forward_setups_failure_preserves_other_entries(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        other_username = "other@example.com"
        fake_dolphin_cloud.valid_credentials[other_username] = TEST_PASSWORD
        other_entry = MockConfigEntry(
            domain=DOMAIN,
            title=other_username,
            unique_id=other_username,
            data={CONF_USERNAME: other_username, CONF_PASSWORD: TEST_PASSWORD},
            entry_id="dolphin_other_entry",
        )
        other_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(other_entry.entry_id)
        await hass.async_block_till_done()
        other_coordinator = other_entry.runtime_data

        mock_config_entry.add_to_hass(hass)
        shared_session = async_get_clientsession(hass)

        with patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new=AsyncMock(side_effect=RuntimeError("platform setup failed")),
        ):
            assert not await hass.config_entries.async_setup(
                mock_config_entry.entry_id
            )
            await hass.async_block_till_done()

        assert not shared_session.closed
        assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
        assert (
            mock_config_entry
            not in hass.config_entries.async_loaded_entries(DOMAIN)
        )
        assert hass.config_entries.async_loaded_entries(DOMAIN) == [other_entry]
        assert other_entry.runtime_data is other_coordinator

        await hass.config_entries.async_unload(other_entry.entry_id)
        await hass.async_block_till_done()

    async def test_unload_keeps_domain_data_until_last_entry_unloaded(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        second_username = "second@example.com"
        fake_dolphin_cloud.valid_credentials[second_username] = TEST_PASSWORD

        entry_one = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            entry_id="dolphin_entry_one",
        )
        entry_two = MockConfigEntry(
            domain=DOMAIN,
            title=second_username,
            unique_id=second_username.lower(),
            data={CONF_USERNAME: second_username, CONF_PASSWORD: TEST_PASSWORD},
            entry_id="dolphin_entry_two",
        )
        entry_one.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry_one.entry_id)
        await hass.async_block_till_done()

        # Give the second account its own device so entity unique_ids stay distinct
        fake_dolphin_cloud.devices = [
            {"deviceName": "DOLPHIN_002", "nickname": "Guest Boiler"}
        ]
        fake_dolphin_cloud.set_device_state("DOLPHIN_002")
        fake_dolphin_cloud.energy_meters["DOLPHIN_002"] = "1"

        entry_two.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry_two.entry_id)
        await hass.async_block_till_done()

        assert set(hass.config_entries.async_loaded_entries(DOMAIN)) == {
            entry_one,
            entry_two,
        }
        assert isinstance(entry_one.runtime_data, UpdateCoordinator)
        assert isinstance(entry_two.runtime_data, UpdateCoordinator)

        # Unload first entry — entry_two runtime_data and services remain active
        assert await hass.config_entries.async_unload(entry_one.entry_id)
        await hass.async_block_till_done()
        assert not hasattr(entry_one, "runtime_data")
        assert isinstance(entry_two.runtime_data, UpdateCoordinator)
        assert hass.config_entries.async_loaded_entries(DOMAIN) == [entry_two]
        for svc in _ALL_SCHEDULE_SERVICES:
            assert hass.services.has_service(DOMAIN, svc)

        # Unload second entry — runtime_data is cleared, services remain registered
        # and raise ServiceValidationError when no loaded entries exist.
        assert await hass.config_entries.async_unload(entry_two.entry_id)
        await hass.async_block_till_done()
        assert not hasattr(entry_two, "runtime_data")
        assert hass.config_entries.async_loaded_entries(DOMAIN) == []
        for svc in _ALL_SCHEDULE_SERVICES:
            assert hass.services.has_service(DOMAIN, svc)
        with pytest.raises(ServiceValidationError, match="No Dolphin devices"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_SCHEDULE,
                {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
                blocking=True,
            )

    async def test_unload_entry_returns_false_when_platforms_fail_unload(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
    ) -> None:
        coordinator: UpdateCoordinator = init_integration.runtime_data

        with patch.object(
            hass.config_entries,
            "async_unload_platforms",
            new=AsyncMock(return_value=False),
        ):
            result = await async_unload_entry(hass, init_integration)

        assert result is False
        assert init_integration.runtime_data is coordinator
        assert coordinator.dolphin.session is async_get_clientsession(hass)
        assert not coordinator.dolphin.session.closed

    async def test_device_registry_snapshot(
        self,
        init_integration: MockConfigEntry,
        device_registry: dr.DeviceRegistry,
        snapshot: SnapshotAssertion,
    ) -> None:
        """Snapshot the primary Dolphin device registry entry."""
        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, DEVICE_ID_PRIMARY), init_integration.entry_id
        )
        assert device_entry is not None
        assert device_entry == snapshot

    async def test_setup_native_disabled_skips_client_and_cleans_stale_timers(
        self,
        hass: HomeAssistant,
        entity_registry: er.EntityRegistry,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mock_config_entry.add_to_hass(hass)
        other_entry = MockConfigEntry(
            domain=DOMAIN,
            title="other@example.com",
            unique_id="other@example.com",
            data={CONF_USERNAME: "other@example.com", CONF_PASSWORD: TEST_PASSWORD},
            entry_id="dolphin_other_entry",
        )
        other_entry.add_to_hass(hass)

        stale_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
            config_entry=mock_config_entry,
            suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_schedule_101",
        )
        stale_legacy_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{LEGACY_TIMER_UNIQUE_ID_MARKER}102",
            config_entry=mock_config_entry,
            suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_timer_102",
        )
        stale_fixed_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            (
                f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
                f"{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201"
            ),
            config_entry=mock_config_entry,
            suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_fixed_schedule_201",
        )
        stale_mode_switch = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            (
                f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
                f"{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
            ),
            config_entry=mock_config_entry,
            suggested_object_id=(
                f"{DEVICE_ID_PRIMARY.lower()}{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
            ),
        )
        other_entry_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dolphin_002{SCHEDULE_UNIQUE_ID_MARKER}201",
            config_entry=other_entry,
            suggested_object_id="dolphin_002_schedule_201",
        )
        other_entry_legacy_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dolphin_002{LEGACY_TIMER_UNIQUE_ID_MARKER}202",
            config_entry=other_entry,
            suggested_object_id="dolphin_002_timer_202",
        )
        preserved_switches = {
            suffix: entity_registry.async_get_or_create(
                Platform.SWITCH,
                DOMAIN,
                f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}_{suffix}",
                config_entry=mock_config_entry,
                suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_{suffix}",
            )
            for suffix in ("drop1", "sabbath_mode", "fixed_temperature")
        }

        with patch(
            "custom_components.dolphin_boiler.DolphinNative",
        ) as mock_native_cls:
            assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
            await hass.async_block_till_done()

        mock_native_cls.assert_not_called()
        assert mock_config_entry.state is ConfigEntryState.LOADED
        coordinator: UpdateCoordinator = mock_config_entry.runtime_data
        assert coordinator.native_api is None
        assert coordinator.native_api_enabled is False
        assert coordinator.timers_synced == set()
        assert coordinator.data[DEVICE_ID_PRIMARY].timers == {}
        assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []

        assert entity_registry.async_get(stale_schedule.entity_id) is None
        assert entity_registry.async_get(stale_legacy_timer.entity_id) is None
        assert entity_registry.async_get(stale_fixed_schedule.entity_id) is None
        assert entity_registry.async_get(stale_mode_switch.entity_id) is None
        assert entity_registry.async_get(other_entry_schedule.entity_id) is not None
        assert entity_registry.async_get(other_entry_legacy_timer.entity_id) is not None
        for suffix, original_entry in preserved_switches.items():
            current_entry = entity_registry.async_get(original_entry.entity_id)
            assert current_entry is not None, f"Missing preserved switch {suffix}"
            assert current_entry.id == original_entry.id

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    async def test_setup_native_enabled_logs_in_and_populates_timers(
        self,
        hass: HomeAssistant,
        entity_registry: er.EntityRegistry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_native_enabled",
        )
        entry.add_to_hass(hass)

        existing_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
            config_entry=entry,
            suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_schedule_101",
        )

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _sample_timer_dict("101"),
                        _sample_timer_dict(
                            "102",
                            is_active="0",
                            time="19:00:00",
                            day="",
                            quantity="60",
                            label="Evening",
                        ),
                    ]
                ),
            ),
        )

        orig_login = DolphinNative.login
        with patch.object(
            DolphinNative,
            "login",
            autospec=True,
            side_effect=orig_login,
        ) as mock_login:
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        mock_login.assert_awaited_once()
        assert entry.state is ConfigEntryState.LOADED
        coordinator: UpdateCoordinator = entry.runtime_data
        assert coordinator.native_api is not None
        assert coordinator.native_api_enabled is True
        assert coordinator.timers_synced == {DEVICE_ID_PRIMARY}
        assert coordinator.native_api.session_token == "native-session-token"

        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)) == 1

        timers = coordinator.data[DEVICE_ID_PRIMARY].timers
        assert set(timers.keys()) == {"101", "102"}
        assert timers["101"] == Timer(
            id="101",
            is_active=True,
            time="07:30:00",
            days=["1", "3", "5"],
            quantity=45,
            label="Morning",
        )
        assert timers["102"].is_active is False
        assert timers["102"].is_once is True
        assert entity_registry.async_get(existing_timer.entity_id) is not None

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    @pytest.mark.parametrize("empty_devices", [False, True])
    async def test_setup_native_disabled_preserves_device_with_timer_in_name(
        self,
        hass: HomeAssistant,
        entity_registry: er.EntityRegistry,
        empty_devices: bool,
    ) -> None:
        device_name = "MY_TIMER_SCHEDULE_BOILER"
        cloud = FakeDolphinCloud(
            devices=(
                []
                if empty_devices
                else [{"deviceName": device_name, "nickname": "Schedule Boiler"}]
            )
        )
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: False},
            entry_id="dolphin_device_with_timer_in_name",
        )
        entry.add_to_hass(hass)

        stale_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
            config_entry=entry,
            suggested_object_id=f"{device_name.lower()}_schedule_101",
        )
        stale_legacy_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{LEGACY_TIMER_UNIQUE_ID_MARKER}102",
            config_entry=entry,
            suggested_object_id=f"{device_name.lower()}_timer_102",
        )
        stale_fixed_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            (
                f"{Platform.SWITCH}.{device_name.lower()}"
                f"{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201"
            ),
            config_entry=entry,
            suggested_object_id=f"{device_name.lower()}_fixed_schedule_201",
        )
        stale_mode_switch = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            (
                f"{Platform.SWITCH}.{device_name.lower()}"
                f"{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
            ),
            config_entry=entry,
            suggested_object_id=(
                f"{device_name.lower()}{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
            ),
        )
        preserved_switches = {
            suffix: entity_registry.async_get_or_create(
                Platform.SWITCH,
                DOMAIN,
                f"{Platform.SWITCH}.{device_name.lower()}_{suffix}",
                config_entry=entry,
                suggested_object_id=f"{device_name.lower()}_{suffix}",
            )
            for suffix in ("drop1", "drop6", "sabbath_mode", "fixed_temperature")
        }

        with patch.object(aiohttp.ClientSession, "request", new=cloud.request_context):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        assert entity_registry.async_get(stale_schedule.entity_id) is None
        assert entity_registry.async_get(stale_legacy_timer.entity_id) is None
        assert entity_registry.async_get(stale_fixed_schedule.entity_id) is None
        assert entity_registry.async_get(stale_mode_switch.entity_id) is None
        for suffix, original_entry in preserved_switches.items():
            current_entry = entity_registry.async_get(original_entry.entity_id)
            assert current_entry is not None, f"Missing preserved switch {suffix}"
            assert current_entry.id == original_entry.id

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    @pytest.mark.parametrize(
        "override",
        [
            _native_login_failed(),
            (401, HTML_ERROR_BODY),
            (403, HTML_ERROR_BODY),
        ],
    )
    async def test_setup_native_auth_failure_raises_auth_failed_and_reauth(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_native_auth_fail",
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN,
            override,  # type: ignore[arg-type]
        )
        shared_session = async_get_clientsession(hass)

        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)

        assert not hasattr(entry, "runtime_data")
        assert not shared_session.closed
        assert entry.entry_id not in get_outage_tracker(hass)._down_since

        # Through ConfigEntries.async_setup, ConfigEntryAuthFailed sets SETUP_ERROR
        # and starts a SOURCE_REAUTH flow without re-posting credentials.
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert not hasattr(entry, "runtime_data")
        assert not shared_session.closed
        assert entry.entry_id not in get_outage_tracker(hass)._down_since
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 2
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []
        assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1

    @pytest.mark.parametrize(
        "override",
        [
            (500, HTML_ERROR_BODY),
            TimeoutError("native timeout"),
            (200, json.dumps({"sessionToken": ""})),
        ],
    )
    async def test_setup_native_enabled_login_failure_raises_not_ready(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_native_fail",
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN,
            override,  # type: ignore[arg-type]
        )
        shared_session = async_get_clientsession(hass)

        with pytest.raises(
            ConfigEntryNotReady,
            match="Failed to connect to Dolphin native API",
        ):
            await async_setup_entry(hass, entry)

        assert not hasattr(entry, "runtime_data")
        assert not shared_session.closed
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])) == 1
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_devices"])) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []
        assert entry.entry_id in get_outage_tracker(hass)._down_since

        # Through ConfigEntries.async_setup, ConfigEntryNotReady sets SETUP_RETRY.
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert not hasattr(entry, "runtime_data")
        assert not shared_session.closed
        assert entry.entry_id in get_outage_tracker(hass)._down_since

    async def test_setup_native_enabled_legacy_auth_failure_stops_with_setup_error(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_native_legacy_auth_fail",
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            (200, AUTH_FAILED_BODY),
        )
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())

        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert not hasattr(entry, "runtime_data")
        assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []
        assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1

    async def test_options_update_triggers_config_entry_reload(
        self,
        hass: HomeAssistant,
        entity_registry: er.EntityRegistry,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        initial_coordinator: UpdateCoordinator = init_integration.runtime_data
        assert initial_coordinator.native_api is None
        assert initial_coordinator.native_api_enabled is False

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_sample_timer_dict("101")])),
        )

        with patch.object(
            hass.config_entries,
            "async_reload",
            wraps=hass.config_entries.async_reload,
        ) as mock_reload:
            step1 = await hass.config_entries.options.async_init(
                init_integration.entry_id
            )
            assert step1.get("step_id") == "settings"
            step2 = await hass.config_entries.options.async_configure(
                step1["flow_id"],
                user_input={CONF_ENABLE_NATIVE_API: True},
            )
            assert step2.get("step_id") == "schedule_label_option"
            await hass.config_entries.options.async_configure(
                step2["flow_id"],
                user_input={CONF_ENABLE_SCHEDULE_LABEL: False},
            )
            await hass.async_block_till_done()

            mock_reload.assert_awaited_once_with(init_integration.entry_id)
            assert init_integration.state is ConfigEntryState.LOADED
            reloaded_coordinator: UpdateCoordinator = init_integration.runtime_data
            assert reloaded_coordinator is not initial_coordinator
            assert reloaded_coordinator.native_api_enabled is True
            assert "101" in reloaded_coordinator.data[DEVICE_ID_PRIMARY].timers

            stale_schedule = entity_registry.async_get_or_create(
                Platform.SWITCH,
                DOMAIN,
                (
                    f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
                    f"{SCHEDULE_UNIQUE_ID_MARKER}101"
                ),
                config_entry=init_integration,
                suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_schedule_101",
            )
            stale_legacy_timer = entity_registry.async_get_or_create(
                Platform.SWITCH,
                DOMAIN,
                (
                    f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
                    f"{LEGACY_TIMER_UNIQUE_ID_MARKER}102"
                ),
                config_entry=init_integration,
                suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_timer_102",
            )

            menu = await hass.config_entries.options.async_init(
                init_integration.entry_id
            )
            assert menu.get("step_id") == "init"
            settings_step = await hass.config_entries.options.async_configure(
                menu["flow_id"],
                user_input={"next_step_id": "settings"},
            )
            assert settings_step.get("step_id") == "settings"
            await hass.config_entries.options.async_configure(
                settings_step["flow_id"],
                user_input={
                    CONF_ENABLE_NATIVE_API: False,
                    CONF_ENABLE_SCHEDULE_LABEL: False,
                },
            )
            await hass.async_block_till_done()

            assert mock_reload.await_count == 2
            disabled_coordinator: UpdateCoordinator = init_integration.runtime_data
            assert disabled_coordinator.native_api is None
            assert disabled_coordinator.native_api_enabled is False
            assert entity_registry.async_get(stale_schedule.entity_id) is None
            assert entity_registry.async_get(stale_legacy_timer.entity_id) is None


class TestUpdateCoordinator:
    """Tests for UpdateCoordinator helper methods, polling, and recovery."""

    def test_get_device_name_resolves_nickname_or_fallback(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        user = User(TEST_API_KEY)
        user.device = [
            {
                "deviceName": DEVICE_ID_PRIMARY,
                "nickname": DEVICE_NICKNAME_PRIMARY,
            },
            {
                "deviceName": DEVICE_ID_NO_NICKNAME,
            },
            {
                "deviceName": "DOLPHIN_EMPTY_NICK",
                "nickname": "",
            },
            {
                "deviceName": "DOLPHIN_NONE_NICK",
                "nickname": None,
            },
            {
                "deviceName": "DOLPHIN_INT_NICK",
                "nickname": 42,
            },
        ]
        coordinator = UpdateCoordinator(
            hass, mock_config_entry, MagicMock(spec=Dolphin), user
        )

        assert coordinator.get_device_name(DEVICE_ID_PRIMARY) == DEVICE_NICKNAME_PRIMARY
        assert coordinator.get_device_name(DEVICE_ID_NO_NICKNAME) == "Dolphin"
        assert coordinator.get_device_name("DOLPHIN_EMPTY_NICK") == "Dolphin"
        assert coordinator.get_device_name("DOLPHIN_NONE_NICK") == "Dolphin"
        assert coordinator.get_device_name("DOLPHIN_INT_NICK") == "Dolphin"
        assert coordinator.get_device_name("UNKNOWN_DEVICE") == "Dolphin"

    async def test_periodic_polling_updates_state_every_30_seconds(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        coordinator: UpdateCoordinator = init_integration.runtime_data
        assert coordinator.data[DEVICE_ID_PRIMARY].temperature == 42.0
        assert coordinator.data[DEVICE_ID_PRIMARY].power is False

        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY,
            Power="ON",
            Temperature=53,
            Energy=10.8,
        )

        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        poll_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_main_screen_data"])
        assert len(poll_calls) == 1
        assert coordinator.last_update_success is True
        assert coordinator.data[DEVICE_ID_PRIMARY].power is True
        assert coordinator.data[DEVICE_ID_PRIMARY].temperature == 53.0
        assert coordinator.data[DEVICE_ID_PRIMARY].energy == 10.8

    async def test_coordinator_handles_update_failed_and_recovers(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        coordinator: UpdateCoordinator = init_integration.runtime_data
        water_heater_entity_id = "water_heater.master_boiler"

        initial_state = hass.states.get(water_heater_entity_id)
        assert initial_state is not None
        assert initial_state.state != STATE_UNAVAILABLE

        # Inject transient cloud failure on next 30s poll
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            TimeoutError("cloud timeout"),
        )
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        failed_state = hass.states.get(water_heater_entity_id)
        assert failed_state is not None
        assert failed_state.state == STATE_UNAVAILABLE

        # Clear cloud failure and verify recovery on next 30s poll
        fake_dolphin_cloud.clear_error(API_ENDPOINTS["get_main_screen_data"])
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, Power="ON", Temperature=51, targetTemperature=62
        )
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        recovered_state = hass.states.get(water_heater_entity_id)
        assert recovered_state is not None
        assert recovered_state.state == "electric"
        assert recovered_state.attributes["current_temperature"] == 51.0
        assert recovered_state.attributes["temperature"] == 62.0

    def test_native_api_default_none_and_enabled_property(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)

        coordinator_default = UpdateCoordinator(hass, mock_config_entry, dolphin, user)
        assert coordinator_default.native_api is None
        assert coordinator_default.native_api_enabled is False
        assert coordinator_default.timers_synced == set()

        native_api = MagicMock(spec=DolphinNative)
        coordinator_native = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )
        assert coordinator_native.native_api is native_api
        assert coordinator_native.native_api_enabled is True
        assert coordinator_native.timers_synced == set()

    async def test_coordinator_updates_timers_and_degrades_gracefully_on_none(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_coordinator_native",
        )
        entry.add_to_hass(hass)

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _sample_timer_dict("101"),
                        _sample_timer_dict("102", time="20:15:00", label="Night"),
                    ]
                ),
            ),
        )

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = entry.runtime_data
        assert set(coordinator.data[DEVICE_ID_PRIMARY].timers.keys()) == {"101", "102"}

        # Subsequent successful poll replaces timers with the updated server list.
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_sample_timer_dict("102", is_active="0")])),
        )
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        assert list(coordinator.data[DEVICE_ID_PRIMARY].timers.keys()) == ["102"]
        assert coordinator.data[DEVICE_ID_PRIMARY].timers["102"].is_active is False

        # When get_timers returns None (e.g. HTTP 500), log warning, preserve timers,
        # update /HA/V1/ fields, and do not raise UpdateFailed.
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (500, HTML_ERROR_BODY))
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, Power="ON", Temperature=50
        )

        with caplog.at_level(logging.WARNING):
            freezer.tick(UPDATE_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        assert coordinator.data[DEVICE_ID_PRIMARY].power is True
        assert coordinator.data[DEVICE_ID_PRIMARY].temperature == 50.0
        assert list(coordinator.data[DEVICE_ID_PRIMARY].timers.keys()) == ["102"]
        assert f"Failed to fetch timers for device {DEVICE_ID_PRIMARY}" in caplog.text

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def test_async_update_data_preserves_timers_with_fresh_device_instances(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(
            side_effect=lambda _u: {DEVICE_ID_PRIMARY: Device(make_main_screen_data())}
        )
        timer = Timer(
            id="101",
            is_active=True,
            time="07:30:00",
            days=["1", "3", "5"],
            quantity=45,
            label="Morning",
        )
        native_api = MagicMock(spec=DolphinNative)
        native_api.get_settings = AsyncMock(
            return_value={"isFixedTemperatureEnabled": "0"}
        )
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock(side_effect=[[timer], None])

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        first_devices = await coordinator._async_update_data()
        assert first_devices[DEVICE_ID_PRIMARY].timers == {"101": timer}
        coordinator.async_set_updated_data(first_devices)

        with caplog.at_level(logging.WARNING):
            second_devices = await coordinator._async_update_data()

        assert second_devices is not first_devices
        assert second_devices[DEVICE_ID_PRIMARY].timers == {"101": timer}
        assert f"Failed to fetch timers for device {DEVICE_ID_PRIMARY}" in caplog.text

    async def test_async_update_data_raises_update_failed_before_timers_on_ha_error(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(side_effect=aiohttp.ClientError("boom"))
        native_api = MagicMock(spec=DolphinNative)
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock()

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        with pytest.raises(UpdateFailed, match="Error communicating with Dolphin API"):
            await coordinator._async_update_data()

        native_api.timers.get_all.assert_not_awaited()

    async def test_async_update_data_degrades_gracefully_on_unexpected_exception(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(
            side_effect=lambda _u: {DEVICE_ID_PRIMARY: Device(make_main_screen_data())}
        )
        timer = Timer(
            id="101",
            is_active=True,
            time="07:30:00",
            days=["1", "3", "5"],
            quantity=45,
            label="Morning",
        )
        native_api = MagicMock(spec=DolphinNative)
        native_api.get_settings = AsyncMock(
            return_value={"isFixedTemperatureEnabled": "0"}
        )
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock(
            side_effect=[None, [timer], RuntimeError("unexpected timer crash")]
        )

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        # Initial refresh when coordinator.data is None and get_timers returns None.
        with caplog.at_level(logging.WARNING):
            initial_devices = await coordinator._async_update_data()
        assert initial_devices[DEVICE_ID_PRIMARY].timers == {}
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced
        assert f"Failed to fetch timers for device {DEVICE_ID_PRIMARY}" in caplog.text

        # Second update succeeds and populates timers.
        populated_devices = await coordinator._async_update_data()
        assert populated_devices[DEVICE_ID_PRIMARY].timers == {"101": timer}
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced
        coordinator.async_set_updated_data(populated_devices)

        # Third update raises an unexpected exception from get_timers:
        # logs warning, preserves previous timers, and returns devices without failing.
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            fallback_devices = await coordinator._async_update_data()

        assert fallback_devices[DEVICE_ID_PRIMARY].timers == {"101": timer}
        assert (
            f"Failed to fetch timers for device {DEVICE_ID_PRIMARY}: "
            "unexpected timer crash"
        ) in caplog.text

    async def test_async_update_data_empty_timer_list_marks_synced_exception_does_not(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(
            side_effect=lambda _u: {DEVICE_ID_PRIMARY: Device(make_main_screen_data())}
        )
        native_api = MagicMock(spec=DolphinNative)
        native_api.get_settings = AsyncMock(
            return_value={"isFixedTemperatureEnabled": "0"}
        )
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock(
            side_effect=[RuntimeError("initial crash"), []]
        )

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        # Initial failure leaves device unsynced.
        first_devices = await coordinator._async_update_data()
        assert first_devices[DEVICE_ID_PRIMARY].timers == {}
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        # Empty list (non-None) marks device as synced.
        second_devices = await coordinator._async_update_data()
        assert second_devices[DEVICE_ID_PRIMARY].timers == {}
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced

    async def test_settings_fetch_and_active_mode_branching(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_fixed_mode_branching",
        )
        entry.add_to_hass(hass)

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (200, json.dumps([_sample_fixed_timer_dict("201")])),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_sample_timer_dict("101")])),
        )

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = entry.runtime_data
        device = coordinator.data[DEVICE_ID_PRIMARY]
        assert coordinator.settings_synced == {DEVICE_ID_PRIMARY}
        assert coordinator.timers_synced == {DEVICE_ID_PRIMARY}
        assert device.is_fixed_temperature_enabled is True
        assert list(device.fixed_timers.keys()) == ["201"]
        assert device.timers == {}
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_FIXED_TIMERS)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []

        # Switching to regular mode fetches get_timers and clears fixed_timers.
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        device = coordinator.data[DEVICE_ID_PRIMARY]
        assert device.is_fixed_temperature_enabled is False
        assert list(device.timers.keys()) == ["101"]
        assert device.fixed_timers == {}
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_FIXED_TIMERS) == []

        # Switching back to fixed mode fetches get_fixed_timers and clears timers.
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        device = coordinator.data[DEVICE_ID_PRIMARY]
        assert device.is_fixed_temperature_enabled is True
        assert list(device.fixed_timers.keys()) == ["201"]
        assert device.timers == {}
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_FIXED_TIMERS)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def test_settings_and_fixed_timers_failure_preserve_previous_state(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(
            side_effect=lambda _u: {DEVICE_ID_PRIMARY: Device(make_main_screen_data())}
        )
        fixed_timer = FixedTemperatureTimer(
            id="201",
            is_active=True,
            begin_time="07:00",
            end_time="08:30",
            days=["Sun", "Tue"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=4,
            temperature=52,
            label="Fixed",
        )
        native_api = MagicMock(spec=DolphinNative)
        native_api.get_settings = AsyncMock(
            side_effect=[
                None,
                {"isFixedTemperatureEnabled": "1"},
                RuntimeError("settings crash"),
                None,
            ]
        )
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock(return_value=[])
        native_api.fixed_timers = MagicMock(spec=FixedTimerApi)
        native_api.fixed_timers.get_all = AsyncMock(
            side_effect=[[fixed_timer], None, None]
        )

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        # 1. Initial get_settings failure skips settings_synced and leaves mode False.
        with caplog.at_level(logging.WARNING):
            first = await coordinator._async_update_data()
        assert first[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled is False
        assert DEVICE_ID_PRIMARY not in coordinator.settings_synced
        assert f"Failed to fetch settings for device {DEVICE_ID_PRIMARY}" in caplog.text
        coordinator.async_set_updated_data(first)

        # 2. Settings succeed with fixed mode -> populates fixed_timers & syncs both.
        second = await coordinator._async_update_data()
        assert second[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled is True
        assert second[DEVICE_ID_PRIMARY].fixed_timers == {"201": fixed_timer}
        assert second[DEVICE_ID_PRIMARY].timers == {}
        assert DEVICE_ID_PRIMARY in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced
        coordinator.async_set_updated_data(second)

        # 3. Settings raise exception + get_fixed_timers returns None:
        #    preserves is_fixed_temperature_enabled=True and previous fixed_timers.
        coordinator.settings_synced.clear()
        coordinator.timers_synced.clear()
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            third = await coordinator._async_update_data()
        assert third[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled is True
        assert third[DEVICE_ID_PRIMARY].fixed_timers == {"201": fixed_timer}
        assert DEVICE_ID_PRIMARY not in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced
        assert "settings crash" in caplog.text
        coordinator.async_set_updated_data(third)

        # 4. Also verify timers from previous state are preserved if populated
        #    when fresh Device instances are returned and timer fetch fails.
        regular_timer = Timer(
            id="101", is_active=True, time="07:00:00", days=["Sun"], quantity=40
        )
        third[DEVICE_ID_PRIMARY].timers = {"101": regular_timer}
        fourth = await coordinator._async_update_data()
        assert fourth[DEVICE_ID_PRIMARY].fixed_timers == {"201": fixed_timer}
        assert fourth[DEVICE_ID_PRIMARY].timers == {"101": regular_timer}
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

    async def test_get_settings_failure_on_startup_skips_timers_keeps_fixed_entities(
        self,
        hass: HomeAssistant,
        entity_registry: er.EntityRegistry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Startup get_settings failure skips timers and keeps fixed entities."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_settings_fail_startup",
        )
        entry.add_to_hass(hass)

        existing_fixed = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}_fixed_schedule_201",
            config_entry=entry,
            suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_fixed_schedule_201",
        )

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_GET_SETTINGS, (500, HTML_ERROR_BODY))
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = entry.runtime_data
        assert DEVICE_ID_PRIMARY not in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)) == 0
        assert entity_registry.async_get(existing_fixed.entity_id) is not None

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def test_get_settings_missing_key_and_int_bool_values(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Missing key skips sync; int 1 and bool True enable fixed mode."""
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(
            side_effect=lambda _u: {DEVICE_ID_PRIMARY: Device(make_main_screen_data())}
        )
        native_api = MagicMock(spec=DolphinNative)
        native_api.get_settings = AsyncMock(
            side_effect=[
                {},
                {"isFixedTemperatureEnabled": 1},
                {"isFixedTemperatureEnabled": True},
            ]
        )
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock(return_value=[])
        native_api.fixed_timers = MagicMock(spec=FixedTimerApi)
        native_api.fixed_timers.get_all = AsyncMock(return_value=[])

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        # 1. Empty dict {} (missing key) logs warning and skips sync/get_timers.
        with caplog.at_level(logging.WARNING):
            first = await coordinator._async_update_data()
        assert DEVICE_ID_PRIMARY not in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced
        assert first[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled is False
        native_api.timers.get_all.assert_not_awaited()
        native_api.fixed_timers.get_all.assert_not_awaited()
        assert f"Failed to fetch settings for device {DEVICE_ID_PRIMARY}" in caplog.text

        # 2. Integer 1 enables fixed mode and syncs.
        second = await coordinator._async_update_data()
        assert DEVICE_ID_PRIMARY in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced
        assert second[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled is True

        # 3. Boolean True enables fixed mode and syncs.
        coordinator.settings_synced.clear()
        coordinator.timers_synced.clear()
        third = await coordinator._async_update_data()
        assert DEVICE_ID_PRIMARY in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced
        assert third[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled is True

    async def test_setup_entry_is_energy_meter_failure_retries_and_recovers(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["is_energy_meter"],
            (500, "Server Error"),
        )
        mock_config_entry.add_to_hass(hass)

        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not hasattr(mock_config_entry, "runtime_data")

        fake_dolphin_cloud.clear_error(API_ENDPOINTS["is_energy_meter"])
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.LOADED
        coordinator: UpdateCoordinator = mock_config_entry.runtime_data
        assert coordinator.energy_meters == {DEVICE_ID_PRIMARY: True}
        assert hass.states.get("sensor.master_boiler_electric_current") is not None

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    async def test_coordinator_re_logins_automatically_after_api_key_expiration(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        coordinator: UpdateCoordinator = init_integration.runtime_data
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])) == 1
        assert coordinator.user is not None
        assert coordinator.user.api == TEST_API_KEY

        # Simulate API key rotation; next poll re-authenticates seamlessly in place.
        fake_dolphin_cloud.api_key = "rotated-api-key"
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY,
            Power="ON",
            Temperature=55,
        )
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        assert coordinator.user is not None
        assert coordinator.user.api == "rotated-api-key"
        assert coordinator.data[DEVICE_ID_PRIMARY].power is True
        assert coordinator.data[DEVICE_ID_PRIMARY].temperature == 55.0
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])) == 2

    async def test_coordinator_preserves_device_nickname_while_user_is_none(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        coordinator: UpdateCoordinator = init_integration.runtime_data
        assert coordinator.get_device_name(DEVICE_ID_PRIMARY) == DEVICE_NICKNAME_PRIMARY

        coordinator.user = None
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            TimeoutError("cloud unreachable"),
        )
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        assert coordinator.user is None
        assert coordinator.get_device_name(DEVICE_ID_PRIMARY) == DEVICE_NICKNAME_PRIMARY

    async def test_coordinator_runtime_auth_failure_starts_reauth_flow(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        coordinator: UpdateCoordinator = init_integration.runtime_data

        # Simulate API key rotation + rejected credentials on next login attempt.
        fake_dolphin_cloud.api_key = "rotated-api-key"
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            (200, AUTH_FAILED_BODY),
        )

        # Single poll hits auth error -> re-login -> DolphinLoginError -> reauth.
        with pytest.raises(ConfigEntryAuthFailed):
            await coordinator._async_update_data()
        assert coordinator.user is None

        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        assert (
            len(list(init_integration.async_get_active_flows(hass, {SOURCE_REAUTH})))
            == 1
        )

    @pytest.mark.parametrize(
        "failing_endpoint", [ENDPOINT_GET_SETTINGS, ENDPOINT_GET_TIMERS]
    )
    async def test_coordinator_native_relogin_refused_stops_polling_and_starts_reauth(
        self,
        hass: HomeAssistant,
        freezer: FrozenDateTimeFactory,
        failing_endpoint: str,
    ) -> None:
        second_device = "DOLPHIN_002"
        cloud = FakeDolphinCloud(
            devices=[
                {"deviceName": DEVICE_ID_PRIMARY, "nickname": DEVICE_NICKNAME_PRIMARY},
                {"deviceName": second_device, "nickname": "Guest Boiler"},
            ]
        )
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_native_relogin_refused",
        )
        entry.add_to_hass(hass)

        cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_sample_timer_dict("101")])),
        )

        with patch.object(aiohttp.ClientSession, "request", new=cloud.request_context):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            coordinator: UpdateCoordinator = entry.runtime_data
            assert set(coordinator.data.keys()) == {DEVICE_ID_PRIMARY, second_device}

            # Expire native token and refuse the subsequent re-login attempt.
            cloud.clear_calls()
            cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())
            cloud.set_error(
                failing_endpoint,
                (200, json.dumps({"Error": "Session expired"})),
            )

            with pytest.raises(ConfigEntryAuthFailed):
                await coordinator._async_update_data()

            # Refusal happened on first device: second device is not polled and
            # credentials are not re-posted.
            assert len(cloud.get_calls(ENDPOINT_LOGIN)) == 1
            polled_devices = [
                call.data.get("deviceName")
                for call in cloud.get_calls(failing_endpoint)
                if call.data is not None
            ]
            assert polled_devices == [DEVICE_ID_PRIMARY]
            if failing_endpoint == ENDPOINT_GET_SETTINGS:
                assert cloud.get_calls(ENDPOINT_GET_TIMERS) == []

            # Trigger scheduled refresh through HA coordinator -> initiates reauth
            # without making another login POST.
            freezer.tick(UPDATE_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

            assert coordinator.last_update_success is False
            assert len(cloud.get_calls(ENDPOINT_LOGIN)) == 1
            assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1

            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()

    async def test_coordinator_native_auth_error_propagation_unit(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        user = User(TEST_API_KEY)
        dolphin = MagicMock(spec=Dolphin)
        dolphin.update = AsyncMock(
            side_effect=lambda _u: {
                DEVICE_ID_PRIMARY: Device(make_main_screen_data()),
                "DOLPHIN_002": Device(make_main_screen_data()),
            }
        )
        native_api = MagicMock(spec=DolphinNative)
        native_api.get_settings = AsyncMock(
            side_effect=DolphinNativeAuthError("bad native creds")
        )
        native_api.timers = MagicMock(spec=RegularTimerApi)
        native_api.timers.get_all = AsyncMock()

        coordinator = UpdateCoordinator(
            hass, mock_config_entry, dolphin, user, native_api=native_api
        )

        with pytest.raises(ConfigEntryAuthFailed, match="bad native creds"):
            await coordinator._async_update_data()

        assert native_api.get_settings.await_count == 1
        native_api.timers.get_all.assert_not_awaited()

    async def test_outage_tracker_notification_threshold_and_recovery(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        notifications = _track_persistent_notifications(hass)
        notification_id = f"{DOMAIN}_{init_integration.entry_id}_offline"
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            TimeoutError("cloud unreachable"),
        )

        # Initial failure: sets _down_since, no notification yet.
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert notification_id not in notifications

        # Still before 2-minute threshold: no notification.
        freezer.tick(OFFLINE_NOTIFY_AFTER - UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert notification_id not in notifications

        # At >= 2 minutes: persistent notification is created once with entry title.
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert notification_id in notifications
        assert (
            notifications[notification_id]["title"]
            == f"Dolphin unavailable ({TEST_USERNAME})"
        )
        assert (
            "Unable to reach Dolphin cloud since"
            in notifications[notification_id]["message"]
        )

        # Repeated poll failures do NOT re-create / spam the notification.
        with patch(
            "custom_components.dolphin_boiler.outage.persistent_notification"
            ".async_create"
        ) as mock_create:
            freezer.tick(UPDATE_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            mock_create.assert_not_called()

        # Cloud recovers: notification is dismissed.
        fake_dolphin_cloud.clear_error(API_ENDPOINTS["get_main_screen_data"])
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert notification_id not in notifications

    async def test_outage_tracker_persists_across_setup_retries_and_clears_on_remove(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        notifications = _track_persistent_notifications(hass)
        notification_id = f"{DOMAIN}_{mock_config_entry.entry_id}_offline"
        mock_config_entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            TimeoutError("offline during startup"),
        )

        # First setup attempt -> SETUP_RETRY, no notification yet.
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert notification_id not in notifications

        # Subsequent setup retry after 2 minutes -> notification created.
        freezer.tick(OFFLINE_NOTIFY_AFTER)
        assert not await hass.config_entries.async_reload(
            mock_config_entry.entry_id
        )
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert notification_id in notifications

        # Removing the config entry dismisses the active outage notification.
        await hass.config_entries.async_remove(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert notification_id not in notifications

    async def test_outage_tracker_notifies_on_persistent_is_energy_meter_setup_failures(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        """Persistent isEnergyMeter setup failures preserve _down_since on retries."""
        notifications = _track_persistent_notifications(hass)
        notification_id = f"{DOMAIN}_{mock_config_entry.entry_id}_offline"
        mock_config_entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["is_energy_meter"],
            (503, "Service Unavailable"),
        )

        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert notification_id not in notifications

        # Retry after 2 min: first_refresh succeeds, isEnergyMeter still fails.
        freezer.tick(OFFLINE_NOTIFY_AFTER)
        assert not await hass.config_entries.async_reload(
            mock_config_entry.entry_id
        )
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert notification_id in notifications

        # Recover and reload -> setup succeeds and notification is dismissed.
        fake_dolphin_cloud.clear_error(API_ENDPOINTS["is_energy_meter"])
        freezer.tick(UPDATE_INTERVAL)
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.LOADED
        assert notification_id not in notifications

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    async def test_coordinator_concurrent_relogin_deduplicated(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Concurrent auth failures contend on _login_lock and share one re-login."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.api_key = "rotated-api-key"
        fake_dolphin_cloud.clear_calls()

        both_failed = asyncio.Event()
        initial_failures = 0
        orig_is_energy_meter = coordinator.dolphin.isEnergyMeter

        async def _synchronized_energy_meter(user: User, device: str) -> str:
            nonlocal initial_failures
            if user.api == TEST_API_KEY:
                initial_failures += 1
                if initial_failures == 2:
                    both_failed.set()
                await both_failed.wait()
            return await orig_is_energy_meter(user, device)

        with patch.object(
            coordinator.dolphin,
            "isEnergyMeter",
            side_effect=_synchronized_energy_meter,
        ):
            results = await asyncio.gather(
                coordinator._async_call(
                    coordinator.dolphin.isEnergyMeter, DEVICE_ID_PRIMARY
                ),
                coordinator._async_call(
                    coordinator.dolphin.isEnergyMeter, DEVICE_ID_PRIMARY
                ),
            )

        assert results == ["1", "1"]
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["is_energy_meter"])) == 4
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])) == 1
        assert coordinator.user is not None
        assert coordinator.user.api == "rotated-api-key"

    async def test_coordinator_async_send_retries_once_on_auth_error(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """async_send re-authenticates once on rejected API key and succeeds."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.api_key = "rotated-api-key"
        fake_dolphin_cloud.clear_calls()

        await coordinator.async_send(
            coordinator.dolphin.turnOnManually, 58, DEVICE_ID_PRIMARY
        )

        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])) == 1
        assert fake_dolphin_cloud.device_states[DEVICE_ID_PRIMARY]["Power"] == "ON"
        assert coordinator.user is not None
        assert coordinator.user.api == "rotated-api-key"

    async def test_coordinator_async_send_login_error_starts_reauth_and_raises(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """DolphinLoginError during async_send clears user and triggers reauth."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.api_key = "rotated-api-key"
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            (200, AUTH_FAILED_BODY),
        )

        with pytest.raises(HomeAssistantError) as exc_info:
            await coordinator.async_send(
                coordinator.dolphin.turnOffManually, DEVICE_ID_PRIMARY
            )
        await hass.async_block_till_done()

        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "command_failed"
        assert exc_info.value.translation_placeholders is not None
        assert exc_info.value.translation_placeholders["error"]
        assert coordinator.user is None
        assert (
            len(list(init_integration.async_get_active_flows(hass, {SOURCE_REAUTH})))
            == 1
        )

    async def test_coordinator_async_send_error_refreshes_and_raises_translated(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """DolphinError during async_send triggers refresh and raises command_failed."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["turn_on_manually"],
            (500, HTML_ERROR_BODY),
        )

        with (
            patch.object(
                coordinator, "async_request_refresh", new_callable=AsyncMock
            ) as mock_refresh,
            pytest.raises(HomeAssistantError) as exc_info,
        ):
            await coordinator.async_send(
                coordinator.dolphin.turnOnManually, 58, DEVICE_ID_PRIMARY
            )

        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "command_failed"
        assert exc_info.value.translation_placeholders is not None
        assert "500" in exc_info.value.translation_placeholders["error"]
        mock_refresh.assert_awaited_once()

    async def test_coordinator_check_sabbath_mode(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
    ) -> None:
        """check_sabbath_mode raises translated ServiceValidationError when active."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        coordinator.check_sabbath_mode(DEVICE_ID_PRIMARY)

        coordinator.data[DEVICE_ID_PRIMARY].shabbat = True
        with pytest.raises(ServiceValidationError) as exc_info:
            coordinator.check_sabbath_mode(DEVICE_ID_PRIMARY)
        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "sabbath_mode"

    async def test_coordinator_async_stop_heating_independent_flags(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """async_stop_heating turns off power and fixedTemperature independently."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        device = coordinator.data[DEVICE_ID_PRIMARY]

        assert await coordinator.async_stop_heating("MISSING") is False
        assert await coordinator.async_stop_heating(DEVICE_ID_PRIMARY) is False

        # Fixed temperature alone (power=False) still gets turned off.
        device.power = False
        device.fixedTemperature = True
        assert await coordinator.async_stop_heating(DEVICE_ID_PRIMARY) is True
        assert device.fixedTemperature is False
        assert (
            len(
                fake_dolphin_cloud.get_calls(
                    API_ENDPOINTS["turn_off_fixed_temperature"]
                )
            )
            == 1
        )
        assert (
            len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]))
            == 0
        )

        # Both active -> both turned off and active drop cleared.
        device.power = True
        device.fixedTemperature = True
        coordinator.set_active_drop(DEVICE_ID_PRIMARY, 3, 50)
        assert await coordinator.async_stop_heating(DEVICE_ID_PRIMARY) is True
        assert device.power is False
        assert device.fixedTemperature is False
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None
        assert (
            len(
                fake_dolphin_cloud.get_calls(
                    API_ENDPOINTS["turn_off_fixed_temperature"]
                )
            )
            == 2
        )
        assert (
            len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]))
            == 1
        )

    async def test_coordinator_per_boiler_offline_availability(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        """One offline boiler becomes unavailable while its sibling stays available."""
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, **make_main_screen_data()
        )
        fake_dolphin_cloud.energy_meters[DEVICE_ID_SECONDARY] = "1"
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        primary_state = hass.states.get("water_heater.master_boiler")
        guest_state = hass.states.get("water_heater.guest_boiler")
        guest_switch = hass.states.get("switch.guest_boiler_sabbath_mode")
        guest_sensor = hass.states.get("sensor.guest_boiler_electric_current")
        guest_conn = hass.states.get("binary_sensor.guest_boiler_cloud_connection")
        assert primary_state is not None
        assert guest_state is not None
        assert guest_switch is not None
        assert guest_sensor is not None
        assert guest_conn is not None
        assert primary_state.state != STATE_UNAVAILABLE
        assert guest_state.state != STATE_UNAVAILABLE
        assert guest_switch.state != STATE_UNAVAILABLE
        assert guest_sensor.state != STATE_UNAVAILABLE
        assert guest_conn.state == "on"

        # Remove secondary boiler from cloud state -> wifi_timeout for secondary only.
        del fake_dolphin_cloud.device_states[DEVICE_ID_SECONDARY]
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        primary_state = hass.states.get("water_heater.master_boiler")
        guest_state = hass.states.get("water_heater.guest_boiler")
        guest_switch = hass.states.get("switch.guest_boiler_sabbath_mode")
        guest_sensor = hass.states.get("sensor.guest_boiler_electric_current")
        guest_conn = hass.states.get("binary_sensor.guest_boiler_cloud_connection")
        assert primary_state is not None
        assert guest_state is not None
        assert guest_switch is not None
        assert guest_sensor is not None
        assert guest_conn is not None
        assert primary_state.state != STATE_UNAVAILABLE
        assert guest_state.state == STATE_UNAVAILABLE
        assert guest_switch.state == STATE_UNAVAILABLE
        assert guest_sensor.state == STATE_UNAVAILABLE
        assert guest_conn.state == "off"
        primary_conn = hass.states.get("binary_sensor.master_boiler_cloud_connection")
        assert primary_conn is not None and primary_conn.state == "on"

        # Restore secondary boiler -> comes back available.
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, **make_main_screen_data()
        )
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        guest_state = hass.states.get("water_heater.guest_boiler")
        guest_switch = hass.states.get("switch.guest_boiler_sabbath_mode")
        guest_sensor = hass.states.get("sensor.guest_boiler_electric_current")
        assert guest_state is not None
        assert guest_switch is not None
        assert guest_sensor is not None
        assert guest_state.state != STATE_UNAVAILABLE
        assert guest_switch.state != STATE_UNAVAILABLE
        assert guest_sensor.state != STATE_UNAVAILABLE

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    async def test_coordinator_native_api_skips_offline_boiler(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        """Native API settings/timers polling skips offline devices."""
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, **make_main_screen_data()
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_LOGIN, _native_login_ok()
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))

        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_native_skip_offline",
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        del fake_dolphin_cloud.device_states[DEVICE_ID_SECONDARY]
        fake_dolphin_cloud.clear_calls()
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        settings_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_SETTINGS)
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert [c.data["deviceName"] for c in settings_calls if c.data] == [
            DEVICE_ID_PRIMARY
        ]
        assert [c.data["deviceName"] for c in timer_calls if c.data] == [
            DEVICE_ID_PRIMARY
        ]

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def test_energy_meter_preserved_via_entity_registry_on_flaky_zero(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Existing electric_current registry entry preserves meter on flaky '0'."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.energy_meters[DEVICE_ID_PRIMARY] = "0"
        fake_dolphin_cloud.clear_calls()

        await coordinator.async_fetch_energy_meters()

        assert coordinator.energy_meters[DEVICE_ID_PRIMARY] is True
        assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["is_energy_meter"]) == []

    async def test_energy_meter_response_error_warns_and_defaults_false(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """DolphinResponseError from isEnergyMeter logs a warning without failing."""
        mock_config_entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["is_energy_meter"],
            (200, json.dumps({"Error": "wifi_timeout"})),
        )

        with caplog.at_level(logging.WARNING):
            assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = mock_config_entry.runtime_data
        assert coordinator.energy_meters[DEVICE_ID_PRIMARY] is False
        assert f"Could not check energy meter for {DEVICE_ID_PRIMARY}" in caplog.text

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    async def test_sync_active_drops_auto_matches_preserves_and_skips_offline(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
    ) -> None:
        """_sync_active_drops matches targetTemperature and preserves active switch."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        device = Device(
            make_main_screen_data(
                Power="ON",
                targetTemperature=50,
            )
        )
        coordinator._sync_active_drops({DEVICE_ID_PRIMARY: device})
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 3

        # Shifting shower temperatures mid-heat preserves the active drop index.
        device.showerTemperature = [
            {"temp": 40},
            {"temp": 45},
            {"temp": 52},
            {"temp": 58},
            {"temp": 64},
            {"temp": 70},
        ]
        coordinator._sync_active_drops({DEVICE_ID_PRIMARY: device})
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 3

        # Offline device preserves prior active drop selection.
        device.online = False
        device.power = False
        coordinator._sync_active_drops({DEVICE_ID_PRIMARY: device})
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 3

        # Online + off clears active drop.
        device.online = True
        coordinator._sync_active_drops({DEVICE_ID_PRIMARY: device})
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None

        # Fixed temperature / Sabbath clears active drop.
        device.power = True
        device.fixedTemperature = True
        coordinator.set_active_drop(DEVICE_ID_PRIMARY, 3, 50)
        coordinator._sync_active_drops({DEVICE_ID_PRIMARY: device})
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None

        device.fixedTemperature = False
        device.shabbat = True
        coordinator.set_active_drop(DEVICE_ID_PRIMARY, 3, 50)
        coordinator._sync_active_drops({DEVICE_ID_PRIMARY: device})
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None

    async def test_coordinator_async_stop_heating_partial_failure_notifies(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Partial failure in async_stop_heating commits state and notifies."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        device = coordinator.data[DEVICE_ID_PRIMARY]
        coordinator.set_active_drop(DEVICE_ID_PRIMARY, 3, 50)
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["turn_off_fixed_temperature"],
            (500, HTML_ERROR_BODY),
        )

        notified = 0

        @callback
        def _listener() -> None:
            nonlocal notified
            notified += 1

        unsub = coordinator.async_add_listener(_listener)
        try:
            with pytest.raises(HomeAssistantError) as exc_info:
                await coordinator.async_stop_heating(DEVICE_ID_PRIMARY)
        finally:
            unsub()

        assert exc_info.value.translation_key == "command_failed"
        assert device.power is False
        assert device.fixedTemperature is True
        assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None
        assert notified >= 1

    async def test_coordinator_double_plain_auth_error_raises_update_failed(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Persistent API key rejection after re-login raises UpdateFailed."""
        coordinator: UpdateCoordinator = init_integration.runtime_data
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            (200, json.dumps({"Error": "Authentication failure"})),
        )

        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()

        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])) == 1
        assert (
            len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_main_screen_data"]))
            == 2
        )

    async def test_outage_tracker_clears_on_auth_failure_and_unload(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        """Auth failure and entry unload both dismiss active outage notifications."""
        notifications = _track_persistent_notifications(hass)
        notification_id = f"{DOMAIN}_{mock_config_entry.entry_id}_offline"
        tracker = get_outage_tracker(hass)
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        tracker.mark_down(
            mock_config_entry.entry_id,
            TimeoutError("down"),
            title=mock_config_entry.title,
        )
        freezer.tick(OFFLINE_NOTIFY_AFTER)
        tracker.mark_down(
            mock_config_entry.entry_id,
            TimeoutError("still down"),
            title=mock_config_entry.title,
        )
        assert notification_id in notifications

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert notification_id not in notifications

        # Auth failure during setup also clears active outage notification.
        tracker.mark_down(
            mock_config_entry.entry_id,
            TimeoutError("down"),
            title=mock_config_entry.title,
        )
        freezer.tick(OFFLINE_NOTIFY_AFTER)
        tracker.mark_down(
            mock_config_entry.entry_id,
            TimeoutError("still down"),
            title=mock_config_entry.title,
        )
        assert notification_id in notifications
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"], (200, AUTH_FAILED_BODY)
        )
        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, mock_config_entry)
        assert notification_id not in notifications

    async def test_async_migrate_entry_normalizes_unique_id_and_handles_duplicates(
        self,
        hass: HomeAssistant,
    ) -> None:
        """async_migrate_entry normalizes legacy unique_id and skips collisions."""
        legacy = MockConfigEntry(
            domain=DOMAIN,
            title="Legacy",
            unique_id=None,
            minor_version=1,
            data={CONF_USERNAME: "  User@Example.COM ", CONF_PASSWORD: TEST_PASSWORD},
            entry_id="legacy_entry",
        )
        legacy.add_to_hass(hass)
        assert await async_migrate_entry(hass, legacy) is True
        assert legacy.unique_id == "user@example.com"
        assert legacy.minor_version == 2

        duplicate = MockConfigEntry(
            domain=DOMAIN,
            title="Duplicate",
            unique_id="old-id",
            minor_version=1,
            data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: TEST_PASSWORD},
            entry_id="dup_entry",
        )
        duplicate.add_to_hass(hass)
        assert await async_migrate_entry(hass, duplicate) is True
        assert duplicate.unique_id == "old-id"
        assert duplicate.minor_version == 2

    async def test_remove_stale_timer_entities_cleans_removed_devices(
        self,
        hass: HomeAssistant,
        entity_registry: er.EntityRegistry,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Disabling native API removes orphaned timer switches of removed boilers."""
        mock_config_entry.add_to_hass(hass)
        orphan_id = f"{Platform.SWITCH}.removed_boiler{SCHEDULE_UNIQUE_ID_MARKER}99"
        orphan_mode = (
            f"{Platform.SWITCH}.removed_boiler{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
        )
        orphan_entry = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            orphan_id,
            config_entry=mock_config_entry,
        )
        orphan_mode_entry = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            orphan_mode,
            config_entry=mock_config_entry,
        )
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert entity_registry.async_get(orphan_entry.entity_id) is None
        assert entity_registry.async_get(orphan_mode_entry.entity_id) is None

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    async def test_coordinator_invalidates_timers_synced_on_mode_flip(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Flipping isFixedTemperatureEnabled invalidates timers_synced."""
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_mode_flip",
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = entry.runtime_data
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced

        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS, (500, HTML_ERROR_BODY)
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def test_coordinator_async_refresh_device_schedules_offline_device(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """async_refresh_device_schedules refreshes native schedules even offline."""
        fake_dolphin_cloud.devices = make_multi_devices_payload()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_SECONDARY, **make_main_screen_data()
        )
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_offline_schedule_refresh",
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        del fake_dolphin_cloud.device_states[DEVICE_ID_SECONDARY]
        coordinator: UpdateCoordinator = entry.runtime_data
        fake_dolphin_cloud.clear_calls()
        await coordinator.async_refresh_device_schedules(DEVICE_ID_SECONDARY)
        await hass.async_block_till_done()

        settings_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_SETTINGS)
        timer_calls = fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        assert any(
            c.data and c.data["deviceName"] == DEVICE_ID_SECONDARY
            for c in settings_calls
        )
        assert any(
            c.data and c.data["deviceName"] == DEVICE_ID_SECONDARY
            for c in timer_calls
        )

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    def test_extract_entry_credentials_strips_username(self) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_USERNAME: "  user@example.com  ", CONF_PASSWORD: "pw"},
        )
        assert extract_entry_credentials(entry) == ("user@example.com", "pw")

    async def test_async_refresh_device_schedules_when_sole_boiler_offline(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Sole-boiler outage (last_update_success=False) still refreshes schedules."""
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_sole_boiler_offline_refresh",
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = entry.runtime_data
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            (200, json.dumps({"Error": "wifi_timeout"})),
        )
        fake_dolphin_cloud.clear_calls()
        await coordinator.async_refresh_device_schedules(DEVICE_ID_PRIMARY)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        assert coordinator.data[DEVICE_ID_PRIMARY].online is True
        assert any(
            c.data and c.data["deviceName"] == DEVICE_ID_PRIMARY
            for c in fake_dolphin_cloud.get_calls(ENDPOINT_GET_SETTINGS)
        )
        assert any(
            c.data and c.data["deviceName"] == DEVICE_ID_PRIMARY
            for c in fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS)
        )

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def test_mode_flip_after_optimistic_toggle_discards_timers_synced(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        """Optimistic mode toggle still discards timers_synced on timer fetch error."""
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_optimistic_mode_flip",
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator: UpdateCoordinator = entry.runtime_data
        assert DEVICE_ID_PRIMARY in coordinator.timers_synced

        # Simulate optimistic mutation before get_settings returns the new mode.
        coordinator.data[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled = True
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS, (500, HTML_ERROR_BODY)
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
