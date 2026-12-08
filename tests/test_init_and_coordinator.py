"""Tests for Dolphin integration setup, unload lifecycle, and UpdateCoordinator."""

from __future__ import annotations

import json
import ssl
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.dolphin import async_setup_entry, async_unload_entry
from custom_components.dolphin.API.dolphin import Dolphin
from custom_components.dolphin.API.models import Device, User
from custom_components.dolphin.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    UPDATE_INTERVAL,
)
from custom_components.dolphin.coordinator import UpdateCoordinator
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    AUTH_FAILED_BODY,
    DEVICE_ID_NO_NICKNAME,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
    HTML_ERROR_BODY,
    TEST_API_KEY,
    TEST_PASSWORD,
    TEST_USERNAME,
)


class TestSetupAndUnloadLifecycle:
    """Tests for async_setup_entry and async_unload_entry."""

    @pytest.mark.parametrize(
        "bad_data",
        [
            {},
            {CONF_USERNAME: TEST_USERNAME},
            {CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: None, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: 12345, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: None},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: 999},
        ],
    )
    async def test_setup_entry_returns_false_on_invalid_entry_data(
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

        assert await async_setup_entry(hass, entry) is False
        assert fake_dolphin_cloud.calls == []
        assert DOMAIN not in hass.data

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
        assert DOMAIN in hass.data
        coordinator: UpdateCoordinator = hass.data[DOMAIN][mock_config_entry.entry_id]
        assert isinstance(coordinator, UpdateCoordinator)
        assert isinstance(coordinator.dolphin.ssl_context, ssl.SSLContext)
        assert coordinator.dolphin.session is not None
        assert DEVICE_ID_PRIMARY in coordinator.data
        assert isinstance(coordinator.data[DEVICE_ID_PRIMARY], Device)
        assert coordinator.update_interval == UPDATE_INTERVAL

        # Verify all expected setup API endpoints were invoked
        paths = [call.path for call in fake_dolphin_cloud.calls]
        assert API_ENDPOINTS["get_api_key"] in paths
        assert API_ENDPOINTS["get_devices"] in paths
        assert API_ENDPOINTS["get_main_screen_data"] in paths
        assert API_ENDPOINTS["is_energy_meter"] in paths

        # Unload cleans up hass.data and closes the aiohttp ClientSession
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
        assert coordinator.dolphin.session is None
        assert DOMAIN not in hass.data

    @pytest.mark.parametrize(
        "override",
        [
            (200, AUTH_FAILED_BODY),
            (200, HTML_ERROR_BODY),
            (500, "Server Error"),
            TimeoutError("timeout"),
        ],
    )
    async def test_setup_entry_auth_failure_retries_and_closes_session(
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

        with patch.object(
            Dolphin, "close", autospec=True, side_effect=Dolphin.close
        ) as spy_close:
            assert not await hass.config_entries.async_setup(
                mock_config_entry.entry_id
            )
            await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert spy_close.await_count == 1
        assert DOMAIN not in hass.data

    @pytest.mark.parametrize(
        "override",
        [
            (500, "Server Error"),
            (200, json.dumps({"error": "unauthorized"})),
            aiohttp.ClientConnectionError("connection dropped"),
        ],
    )
    async def test_setup_entry_get_devices_failure_retries_and_closes_session(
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

        with patch.object(
            Dolphin, "close", autospec=True, side_effect=Dolphin.close
        ) as spy_close:
            assert not await hass.config_entries.async_setup(
                mock_config_entry.entry_id
            )
            await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert spy_close.await_count == 1
        assert DOMAIN not in hass.data

    async def test_setup_entry_first_refresh_failure_retries_and_closes_session(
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

        with patch.object(
            Dolphin, "close", autospec=True, side_effect=Dolphin.close
        ) as spy_close:
            assert not await hass.config_entries.async_setup(
                mock_config_entry.entry_id
            )
            await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert spy_close.await_count == 1
        assert DOMAIN not in hass.data

    async def test_setup_entry_forward_setups_failure_cleans_up_session_and_data(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mock_config_entry.add_to_hass(hass)
        mock_config_entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)

        with (
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new=AsyncMock(side_effect=RuntimeError("platform setup failed")),
            ),
            patch.object(
                Dolphin, "close", autospec=True, side_effect=Dolphin.close
            ) as spy_close,
            pytest.raises(RuntimeError, match="platform setup failed"),
        ):
            await async_setup_entry(hass, mock_config_entry)

        assert spy_close.await_count == 1
        assert DOMAIN not in hass.data

    async def test_setup_entry_forward_setups_failure_preserves_other_entries(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        hass.data[DOMAIN] = {"other_entry": MagicMock()}
        mock_config_entry.add_to_hass(hass)
        mock_config_entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)

        with (
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new=AsyncMock(side_effect=RuntimeError("platform setup failed")),
            ),
            patch.object(
                Dolphin, "close", autospec=True, side_effect=Dolphin.close
            ) as spy_close,
            pytest.raises(RuntimeError, match="platform setup failed"),
        ):
            await async_setup_entry(hass, mock_config_entry)

        assert spy_close.await_count == 1
        assert DOMAIN in hass.data
        assert mock_config_entry.entry_id not in hass.data[DOMAIN]
        assert "other_entry" in hass.data[DOMAIN]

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

        assert set(hass.data[DOMAIN].keys()) == {
            entry_one.entry_id,
            entry_two.entry_id,
        }

        # Unload first entry — domain dict must remain for entry_two
        assert await hass.config_entries.async_unload(entry_one.entry_id)
        await hass.async_block_till_done()
        assert DOMAIN in hass.data
        assert list(hass.data[DOMAIN].keys()) == [entry_two.entry_id]

        # Unload second entry — domain key is removed completely
        assert await hass.config_entries.async_unload(entry_two.entry_id)
        await hass.async_block_till_done()
        assert DOMAIN not in hass.data

    async def test_unload_entry_returns_false_when_platforms_fail_unload(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
    ) -> None:
        coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

        with patch.object(
            hass.config_entries,
            "async_unload_platforms",
            new=AsyncMock(return_value=False),
        ):
            result = await async_unload_entry(hass, init_integration)

        assert result is False
        assert init_integration.entry_id in hass.data[DOMAIN]
        assert coordinator.dolphin.session is not None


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
    ) -> None:
        coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
        assert coordinator.data[DEVICE_ID_PRIMARY].temperature == 42.0
        assert coordinator.data[DEVICE_ID_PRIMARY].power is False

        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY,
            Power="ON",
            Temperature=53,
            Energy=10.8,
        )

        async_fire_time_changed(hass, dt_util.utcnow() + UPDATE_INTERVAL)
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
    ) -> None:
        coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
        climate_entity_id = "climate.master_boiler"

        initial_state = hass.states.get(climate_entity_id)
        assert initial_state is not None
        assert initial_state.state != STATE_UNAVAILABLE

        # Inject transient cloud failure on next 30s poll
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_main_screen_data"],
            TimeoutError("cloud timeout"),
        )
        now = dt_util.utcnow()
        async_fire_time_changed(hass, now + UPDATE_INTERVAL)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is False
        failed_state = hass.states.get(climate_entity_id)
        assert failed_state is not None
        assert failed_state.state == STATE_UNAVAILABLE

        # Clear cloud failure and verify recovery on next 30s poll
        fake_dolphin_cloud.clear_error(API_ENDPOINTS["get_main_screen_data"])
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY, Power="ON", Temperature=51, targetTemperature=62
        )
        async_fire_time_changed(hass, now + UPDATE_INTERVAL * 2)
        await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        recovered_state = hass.states.get(climate_entity_id)
        assert recovered_state is not None
        assert recovered_state.state == "heat"
        assert recovered_state.attributes["current_temperature"] == 51.0
        assert recovered_state.attributes["temperature"] == 62.0
