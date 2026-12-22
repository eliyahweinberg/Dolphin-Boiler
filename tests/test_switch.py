"""Tests for the Dolphin switch platform (Shabbat, FixedTemperature, DropSwitch)."""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.components.switch.const import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.dolphin_boiler.API.dolphin_native import (
    ENDPOINT_DISABLE_FIXED_TEMPERATURE,
    ENDPOINT_DISABLE_FIXED_TIMER,
    ENDPOINT_DISABLE_TIMER,
    ENDPOINT_ENABLE_FIXED_TEMPERATURE,
    ENDPOINT_ENABLE_FIXED_TIMER,
    ENDPOINT_ENABLE_TIMER,
    ENDPOINT_GET_FIXED_TIMERS,
    ENDPOINT_GET_SETTINGS,
    ENDPOINT_GET_TIMERS,
    ENDPOINT_LOGIN,
)
from custom_components.dolphin_boiler.API.models import FixedTemperatureTimer, Timer
from custom_components.dolphin_boiler.const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    CONF_ENABLE_NATIVE_API,
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_PASSWORD,
    CONF_SCHEDULE_LABEL_NAME,
    CONF_USERNAME,
    DOMAIN,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    LEGACY_TIMER_UNIQUE_ID_MARKER,
    SCHEDULE_LABEL_ICON,
    SCHEDULE_LABEL_NAME,
    SCHEDULE_UNIQUE_ID_MARKER,
)
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from custom_components.dolphin_boiler.schedules.formatting import format_schedule_days
from custom_components.dolphin_boiler.switch import (
    DropSwitch,
    FixedTemperature,
    ShabbatSwitch,
    async_setup_entry,
)
from custom_components.dolphin_boiler.timer_switch import (
    FixedTemperatureScheduleModeSwitch,
    FixedTemperatureTimerSwitch,
    TimerEntityMap,
    TimerEntitySync,
    TimerSwitch,
)
from tests.conftest import (
    FakeDolphinCloud,
    make_add_entities_collector,
    setup_platform_integration,
)
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEFAULT_SHOWER_TEMPERATURES,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
    HTML_ERROR_BODY,
    TEST_PASSWORD,
    TEST_USERNAME,
)

SHABBAT_ENTITY_ID = "switch.master_boiler_sabbath_mode"
FIXED_TEMP_ENTITY_ID = "switch.master_boiler_fixed_temperature"
WATER_HEATER_ENTITY_ID = "water_heater.master_boiler"


def drop_entity_id(index: int) -> str:
    """Return the expected entity_id for DropSwitch 1..6."""
    temp = DEFAULT_SHOWER_TEMPERATURES[index - 1]
    unit = "shower" if index == 1 else "showers"
    return f"switch.master_boiler_{index}_{unit}_{temp}deg"


async def test_switch_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot all static switch entities and states."""
    async with setup_platform_integration(
        hass, mock_config_entry, [Platform.SWITCH]
    ):
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


async def test_switch_native_timers_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot switch platform with deterministic native timers enabled."""
    native_entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: True},
        entry_id="dolphin_native_switch_snapshot",
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_LOGIN, (200, json.dumps({"sessionToken": "native-token"}))
    )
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
                    _timer_payload(
                        "101",
                        is_active="1",
                        time="07:30:00",
                        day="Sun,Tue",
                        quantity="45",
                        label="Morning",
                    ),
                    _timer_payload(
                        "102",
                        is_active="0",
                        time="19:45:00",
                        day="",
                        quantity="60",
                        label="",
                    ),
                ]
            ),
        ),
    )
    async with setup_platform_integration(hass, native_entry, [Platform.SWITCH]):
        await snapshot_platform(
            hass, entity_registry, snapshot, native_entry.entry_id
        )


async def test_switch_registration_unique_ids_and_device_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """All 8 switches register with deterministic unique_ids and boiler device name."""
    expected_unique_ids = {
        SHABBAT_ENTITY_ID: f"switch.{DEVICE_ID_PRIMARY.lower()}_sabbath_mode",
        FIXED_TEMP_ENTITY_ID: f"switch.{DEVICE_ID_PRIMARY.lower()}_fixed_temperature",
        **{
            drop_entity_id(i): f"switch.{DEVICE_ID_PRIMARY.lower()}_drop{i}"
            for i in range(1, 7)
        },
    }

    expected_categories = {
        SHABBAT_ENTITY_ID: EntityCategory.CONFIG,
        FIXED_TEMP_ENTITY_ID: EntityCategory.CONFIG,
        **{drop_entity_id(i): None for i in range(1, 7)},
    }

    for entity_id, unique_id in expected_unique_ids.items():
        entry = entity_registry.async_get(entity_id)
        assert entry is not None, f"Missing entity {entity_id}"
        assert entry.domain == SWITCH_DOMAIN
        assert entry.unique_id == unique_id
        assert entry.entity_category is expected_categories[entity_id]
        assert entry.device_id is not None
        device = device_registry.async_get(entry.device_id)
        assert device is not None
        # Regression check (1.3): device name is boiler nickname, never "Sabbath mode".
        assert device.name == DEVICE_NICKNAME_PRIMARY

    for index, temp in enumerate(DEFAULT_SHOWER_TEMPERATURES, start=1):
        state = hass.states.get(drop_entity_id(index))
        assert state is not None
        expected_label = (
            f"{index} Shower · {temp}°"
            if index == 1
            else f"{index} Showers · {temp}°"
        )
        assert state.attributes["friendly_name"] in {
            expected_label,
            f"{DEVICE_NICKNAME_PRIMARY} {expected_label}",
        }


async def test_shabbat_switch_turn_on_off_and_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """ShabbatSwitch stops heating, keeps entities visible, and blocks commands."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    # Start manual heating + fixed temp first -> enabling Shabbat turns both off.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    fake_dolphin_cloud.clear_calls()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    call_paths = [c.path for c in fake_dolphin_cloud.calls]
    idx_off = call_paths.index(API_ENDPOINTS["turn_off_manually"])
    idx_fixed_off = call_paths.index(API_ENDPOINTS["turn_off_fixed_temperature"])
    idx_shabbat = call_paths.index(API_ENDPOINTS["enable_shabbat"])
    assert idx_off < idx_shabbat
    assert idx_fixed_off < idx_shabbat
    assert hass.states.get(SHABBAT_ENTITY_ID).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(WATER_HEATER_ENTITY_ID).state != STATE_UNAVAILABLE  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(3)).state != STATE_UNAVAILABLE  # type: ignore[union-attr]
    assert hass.states.get(FIXED_TEMP_ENTITY_ID).state != STATE_UNAVAILABLE  # type: ignore[union-attr]

    # Blocked commands in Sabbath mode raise translated ServiceValidationError.
    fake_dolphin_cloud.clear_calls()
    for blocked_id in (drop_entity_id(3), FIXED_TEMP_ENTITY_ID):
        for svc in (SERVICE_TURN_ON, SERVICE_TURN_OFF):
            with pytest.raises(ServiceValidationError) as exc_info:
                await hass.services.async_call(
                    SWITCH_DOMAIN,
                    svc,
                    {ATTR_ENTITY_ID: blocked_id},
                    blocking=True,
                )
            assert exc_info.value.translation_domain == DOMAIN
            assert exc_info.value.translation_key == "sabbath_mode"
    assert fake_dolphin_cloud.calls == []

    # Failed disableShabbat raises HomeAssistantError and keeps state ON.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["disable_shabbat"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_failed"
    assert coordinator.data[DEVICE_ID_PRIMARY].shabbat is True

    # Successful turn off clears Sabbath mode (key omitted in FakeDolphinCloud).
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
        blocking=True,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["disable_shabbat"])) == 2
    assert hass.states.get(SHABBAT_ENTITY_ID).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(WATER_HEATER_ENTITY_ID).state != STATE_UNAVAILABLE  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]

    # Failed enableShabbat raises HomeAssistantError and keeps state OFF.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["enable_shabbat"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_failed"
    assert coordinator.data[DEVICE_ID_PRIMARY].shabbat is False


async def test_fixed_temperature_switch_turn_on_off_and_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """FixedTemperature keeps DropSwitches visible and blocks turning them on."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"])
    assert len(calls) == 1
    assert calls[0].data is not None
    assert calls[0].data["temperature"] == 55.0
    assert hass.states.get(FIXED_TEMP_ENTITY_ID).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: drop_entity_id(3)},
            blocking=True,
        )
    assert exc_info.value.translation_key == "fixed_temperature"

    # Failed turnOffFixedTemperature raises and leaves fixedTemperature=True.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_fixed_temperature"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_failed"
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is True

    # Successful turn off.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
        blocking=True,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(FIXED_TEMP_ENTITY_ID).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]

    # Failed turnOnFixedTemperature raises and leaves fixedTemperature=False.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["set_fixed_temperature"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_failed"
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is False


async def test_drop_switch_preset_behavior(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """DropSwitch acts as a mutually exclusive manual heating preset."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    with caplog.at_level(
        logging.DEBUG, logger="custom_components.dolphin_boiler.switch"
    ):
        # Current temp is 42°C; drop1 is 38°C (< 42) -> bounces OFF with DEBUG log.
        caplog.clear()
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: drop_entity_id(1)},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get(drop_entity_id(1)).state == STATE_OFF  # type: ignore[union-attr]
        assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []
        assert any(
            r.levelno == logging.DEBUG and "Skipping drop switch 1" in r.message
            for r in caplog.records
        )

        # Current temp equals drop2 (44°C == 44°C) -> now turns ON (matches WH).
        fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Temperature=44)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: drop_entity_id(2)},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get(drop_entity_id(2)).state == STATE_ON  # type: ignore[union-attr]
        assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])) == 1
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Power="OFF")
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    # Restore baseline water temperature (42°C).
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Temperature=42)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # Drop 3 is 50°C (>= 42); failed API call raises and leaves state OFF.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_on_manually"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: drop_entity_id(3)},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_failed"
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]

    # Successful turn on of drop 3 -> drop 3 ON, peers stay available (OFF).
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    await hass.async_block_till_done()

    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 2  # 1 failed + 1 succeeded
    assert on_calls[1].data is not None
    assert on_calls[1].data["temperature"] == 50
    assert hass.states.get(drop_entity_id(3)).state == STATE_ON  # type: ignore[union-attr]
    for idx in (1, 2, 4, 5, 6):
        assert hass.states.get(drop_entity_id(idx)).state == STATE_OFF  # type: ignore[union-attr]

    # Re-calling turn_on on already-ON drop 3 is a no-op (no duplicate API call).
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])) == 2
    assert hass.states.get(drop_entity_id(3)).state == STATE_ON  # type: ignore[union-attr]

    # Turning on drop 4 (56°C) while drop 3 is active retargets and turns drop 3 OFF.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(4)},
        blocking=True,
    )
    await hass.async_block_till_done()
    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 3
    assert on_calls[2].data is not None
    assert on_calls[2].data["temperature"] == 56
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]

    # Turning on drop 1 (38°C, already reached) while drop 4 is active bounces OFF,
    # makes no API call, and leaves drop 4 ON.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(1)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])) == 3
    assert hass.states.get(drop_entity_id(1)).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    # Calling turn_off on already-OFF peer (drop 3) is a no-op and leaves drop 4 ON.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]) == []
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    # Failed turnOffManually on active drop 4 raises and leaves drop 4 ON.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_manually"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: drop_entity_id(4)},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_failed"
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    # Successful turn_off on active drop 4 calls turnOffManually and sets drop 4 OFF.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: drop_entity_id(4)},
        blocking=True,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])) == 2
    assert hass.states.get(drop_entity_id(4)).state == STATE_OFF  # type: ignore[union-attr]

    # External heating matching drop 4 (56°C) auto-matches drop 4 ON, peers OFF.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", targetTemperature=56
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]
    for idx in (1, 2, 3, 5, 6):
        assert hass.states.get(drop_entity_id(idx)).state == STATE_OFF  # type: ignore[union-attr]

    # External heating not matching any drop (65°C) leaves ALL drops OFF.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", targetTemperature=65
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    for idx in range(1, 7):
        assert hass.states.get(drop_entity_id(idx)).state == STATE_OFF  # type: ignore[union-attr]

    # Turning on drop 4 while external heating (Power="ON", target=65, temp=42)
    # is active succeeds and sets drop 4 ON.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(4)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    # External targetTemperature change (65°C) while drop 4 is ON clears drop 4 OFF.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", targetTemperature=65
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(4)).state == STATE_OFF  # type: ignore[union-attr]

    # Re-activate drop 4, then external Power="OFF" clears all drop switches to OFF.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(4)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Power="OFF")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    for idx in range(1, 7):
        assert hass.states.get(drop_entity_id(idx)).state == STATE_OFF  # type: ignore[union-attr]


async def test_coordinator_sync_active_drops_clears_on_mode_or_removal(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Coordinator clears active drop on shabbat, fixedTemperature, or removal."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    # Activate drop 4, then enable shabbat mode -> active drop is cleared.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(4)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 4

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Shabbat="ON")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None
    assert hass.states.get(drop_entity_id(4)).state == STATE_OFF  # type: ignore[union-attr]

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Shabbat="OFF")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    # Heating at 56°C is still active on the cloud -> drop 4 auto-matches back ON.
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    # Enable fixedTemperature -> active drop is cleared.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, fixedTemperature="ON")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None
    assert hass.states.get(drop_entity_id(4)).state == STATE_OFF  # type: ignore[union-attr]

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, fixedTemperature="OFF")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(4)).state == STATE_ON  # type: ignore[union-attr]

    # Removing device from coordinator data clears stale active drop entry.
    coordinator.set_active_drop(DEVICE_ID_PRIMARY, 4, 56.0)
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 4
    coordinator._sync_active_drops({})
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None


async def test_switch_missing_data_and_edge_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Switch entities and async_setup_entry handle missing/empty coordinator data."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    drop = DropSwitch(coordinator=coordinator, index=1, device=DEVICE_ID_PRIMARY)
    shabbat = ShabbatSwitch(coordinator=coordinator, device=DEVICE_ID_PRIMARY)
    fixed = FixedTemperature(coordinator=coordinator, device=DEVICE_ID_PRIMARY)
    for entity in (drop, shabbat, fixed):
        monkeypatch.setattr(entity, "async_write_ha_state", lambda: None)
    monkeypatch.setattr(
        coordinator, "async_refresh", AsyncMock(return_value=None)
    )

    # FixedTemperature with both targetTemperature and last_target None -> warns.
    coordinator.data[DEVICE_ID_PRIMARY]._targetTemperature = None
    coordinator.data[DEVICE_ID_PRIMARY].last_target = None
    with caplog.at_level(logging.WARNING):
        await fixed.async_turn_on()
    assert "has no target temperature yet" in caplog.text

    # DropSwitch with temperature=None -> async_turn_on records active drop
    # and is_on reflects it when power=True (and False when power=False).
    coordinator.data[DEVICE_ID_PRIMARY]._temperature = None
    coordinator.data[DEVICE_ID_PRIMARY].power = False
    await drop.async_turn_on()
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 1
    assert drop.is_on is True
    coordinator.data[DEVICE_ID_PRIMARY].power = False
    assert drop.is_on is False
    coordinator.data[DEVICE_ID_PRIMARY].power = True
    coordinator.data[DEVICE_ID_PRIMARY]._targetTemperature = None
    assert drop.is_on is True

    # DropSwitch with non-numeric showerTemperature -> _drop_temperature is None.
    coordinator.data[DEVICE_ID_PRIMARY].showerTemperature = [{"temp": "bad"}]
    assert drop._drop_temperature is None
    assert drop.available is False

    # DropSwitch with showerTemperature=None -> name has no temp, unavailable.
    coordinator.data[DEVICE_ID_PRIMARY].showerTemperature = None
    assert drop.name == "1 Shower"
    assert drop.available is False
    await drop.async_turn_on()

    # Empty/None coordinator.data -> all entities guard cleanly.
    none_data: Any = None
    coordinator.data = none_data
    assert drop.available is False
    assert drop.is_on is False
    assert shabbat.available is False
    assert shabbat.is_on is False
    assert fixed.available is False
    assert fixed.is_on is False
    await drop.async_turn_on()
    await fixed.async_turn_on()

    coordinator.data = {}
    added, add_entities = make_add_entities_collector()
    await async_setup_entry(hass, init_integration, add_entities)
    assert added == []


def _timer_payload(
    timer_id: str,
    *,
    is_active: str = "1",
    time: str = "07:30:00",
    day: str = "Sun,Tue",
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


def _timer_unique_id(timer_id: str, device: str = DEVICE_ID_PRIMARY) -> str:
    return f"{Platform.SWITCH}.{device.lower()}{SCHEDULE_UNIQUE_ID_MARKER}{timer_id}"


def _fixed_timer_unique_id(timer_id: str, device: str = DEVICE_ID_PRIMARY) -> str:
    return (
        f"{Platform.SWITCH}.{device.lower()}"
        f"{FIXED_SCHEDULE_UNIQUE_ID_MARKER}{timer_id}"
    )


def _get_timer_entity_id(
    ent_reg: er.EntityRegistry,
    timer_id: str,
    device: str = DEVICE_ID_PRIMARY,
) -> str | None:
    return ent_reg.async_get_entity_id(
        Platform.SWITCH, DOMAIN, _timer_unique_id(timer_id, device)
    )


def _get_fixed_timer_entity_id(
    ent_reg: er.EntityRegistry,
    timer_id: str,
    device: str = DEVICE_ID_PRIMARY,
) -> str | None:
    return ent_reg.async_get_entity_id(
        Platform.SWITCH, DOMAIN, _fixed_timer_unique_id(timer_id, device)
    )


def _mode_entity_id() -> str:
    return "switch.master_boiler_fixed_temperature_schedule_mode"
def _fixed_timer_payload(
    timer_id: str,
    *,
    is_active: str = "1",
    begin_time: str = "07:00",
    end_time: str = "07:26",
    day: str = "Sun,Mon,Tue,Wed,Thu,Fri,Sat",
    is_once: str = "0",
    is_target_on_start: str = "1",
    trigger_threshold: str = "4",
    temperature: str = "50",
    label: str = "Morning",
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
    }


async def _setup_native_entry(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    timers: list[dict[str, Any]],
    *,
    settings: dict[str, Any] | None = None,
    fixed_timers: list[dict[str, Any]] | None = None,
    extra_options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    options: dict[str, Any] = {CONF_ENABLE_NATIVE_API: True}
    if extra_options:
        options.update(extra_options)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options=options,
        entry_id="dolphin_native_switch_test",
    )
    entry.add_to_hass(hass)
    fake_dolphin_cloud.set_error(
        ENDPOINT_LOGIN, (200, json.dumps({"sessionToken": "native-token"}))
    )
    resolved_settings = (
        settings if settings is not None else {"isFixedTemperatureEnabled": "0"}
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_SETTINGS, (200, json.dumps(resolved_settings))
    )
    fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps(timers)))
    if fixed_timers is not None:
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS, (200, json.dumps(fixed_timers))
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_timer_switch_not_created_when_native_api_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """No TimerSwitch entities or listener are registered when native API is off."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    assert coordinator.native_api_enabled is False
    timer_entries = [
        e
        for e in er.async_entries_for_config_entry(
            entity_registry, init_integration.entry_id
        )
        if SCHEDULE_UNIQUE_ID_MARKER in e.unique_id
        or LEGACY_TIMER_UNIQUE_ID_MARKER in e.unique_id
    ]
    assert timer_entries == []

    # Updating coordinator.data with timers still creates no TimerSwitch entities.
    coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
        id="999",
        is_active=True,
        time="08:00:00",
        days=["Sun"],
        quantity=40,
        label="Ignored",
    )
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    assert _get_timer_entity_id(entity_registry, "999") is None
    assert hass.states.get(_mode_entity_id()) is None
    assert _get_fixed_timer_entity_id(entity_registry, "999") is None


async def test_timer_switch_registration_attributes_and_toggling(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """TimerSwitch exposes attributes, naming, device link, and enable/disable."""
    initial_timers = [
        _timer_payload(
            "101",
            is_active="1",
            time="07:30:00",
            day="Sun,Tue",
            quantity="45",
            label="Morning",
        ),
        _timer_payload(
            "102",
            is_active="0",
            time="19:45:00",
            day="",
            quantity="60",
            label="",
        ),
    ]
    entry = await _setup_native_entry(hass, fake_dolphin_cloud, initial_timers)
    try:
        coordinator: UpdateCoordinator = entry.runtime_data

        e1 = _get_timer_entity_id(entity_registry, "101")
        e2 = _get_timer_entity_id(entity_registry, "102")
        assert e1 is not None
        assert e2 is not None

        reg1 = entity_registry.async_get(e1)
        reg2 = entity_registry.async_get(e2)
        assert reg1 is not None
        assert reg2 is not None
        expected_uid = (
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
            f"{SCHEDULE_UNIQUE_ID_MARKER}101"
        )
        assert reg1.unique_id == expected_uid
        assert reg1.device_id is not None
        device = device_registry.async_get(reg1.device_id)
        assert device is not None
        assert device.name == DEVICE_NICKNAME_PRIMARY

        state1 = hass.states.get(e1)
        state2 = hass.states.get(e2)
        assert state1 is not None
        assert state2 is not None
        assert state1.state == STATE_ON
        assert state2.state == STATE_OFF
        assert state1.attributes["icon"] == "mdi:timer-outline"
        assert state2.attributes["icon"] == "mdi:timer-outline"
        assert "Timer" not in state1.attributes["friendly_name"]
        assert "Timer" not in state2.attributes["friendly_name"]
        assert state1.attributes["friendly_name"] in {
            "07:30 2.2shw Sun, Tue · 45° · Morning",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 2.2shw Sun, Tue · 45° · Morning",
        }
        assert state2.attributes["friendly_name"] in {
            "19:45 4.7shw Once · 60°",
            f"{DEVICE_NICKNAME_PRIMARY} 19:45 4.7shw Once · 60°",
        }
        assert not state2.attributes["friendly_name"].endswith(" · ")
        assert state1.attributes[ATTR_SCHEDULE_ID] == "101"
        assert state1.attributes[ATTR_TIME] == "07:30:00"
        assert state1.attributes[ATTR_DAYS] == ["Sun", "Tue"]
        assert state1.attributes[ATTR_IS_ONCE] is False
        assert state1.attributes[ATTR_QUANTITY] == 45
        assert state1.attributes[ATTR_LABEL] == "Morning"
        assert state2.attributes[ATTR_IS_ONCE] is True
        assert state2.attributes[ATTR_DAYS] == []

        # Failed disableTimer raises HomeAssistantError and keeps state ON.
        fake_dolphin_cloud.set_error(ENDPOINT_DISABLE_TIMER, (500, HTML_ERROR_BODY))
        with pytest.raises(
            HomeAssistantError, match="Failed to disable schedule '101'"
        ):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                {ATTR_ENTITY_ID: e1},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert coordinator.data[DEVICE_ID_PRIMARY].timers["101"].is_active is True
        assert hass.states.get(e1).state == STATE_ON  # type: ignore[union-attr]

        # Turning off timer 101 calls disableTimer.php and sets state OFF.
        fake_dolphin_cloud.set_error(
            ENDPOINT_DISABLE_TIMER, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_payload("101", is_active="0"),
                        initial_timers[1],
                    ]
                ),
            ),
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: e1},
            blocking=True,
        )
        await hass.async_block_till_done()

        disable_calls = fake_dolphin_cloud.get_calls(ENDPOINT_DISABLE_TIMER)
        assert len(disable_calls) == 2
        assert disable_calls[1].data is not None
        assert disable_calls[1].data["ID"] == "101"
        assert hass.states.get(e1).state == STATE_OFF  # type: ignore[union-attr]

        # Failed enableTimer raises HomeAssistantError and leaves state OFF.
        fake_dolphin_cloud.set_error(ENDPOINT_ENABLE_TIMER, (500, HTML_ERROR_BODY))
        with pytest.raises(HomeAssistantError, match="Failed to enable schedule '102'"):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_ON,
                {ATTR_ENTITY_ID: e2},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert coordinator.data[DEVICE_ID_PRIMARY].timers["102"].is_active is False
        assert hass.states.get(e2).state == STATE_OFF  # type: ignore[union-attr]

        # Successful enableTimer on 102 turns it ON and refreshes immediately.
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_TIMER, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_payload("101", is_active="0"),
                        _timer_payload(
                            "102",
                            is_active="1",
                            time="19:45:00",
                            day="",
                            quantity="60",
                            label="",
                        ),
                    ]
                ),
            ),
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: e2},
            blocking=True,
        )
        await hass.async_block_till_done()

        enable_calls = fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_TIMER)
        assert len(enable_calls) == 2
        assert enable_calls[1].data is not None
        assert enable_calls[1].data["ID"] == "102"
        assert hass.states.get(e2).state == STATE_ON  # type: ignore[union-attr]
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_timer_switch_dynamic_add_and_remove(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dynamically add new TimerSwitch entities and remove deleted ones."""
    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        [
            _timer_payload("101"),
            _timer_payload("102", label="Evening", time="20:00:00"),
        ],
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data

        e101 = _get_timer_entity_id(entity_registry, "101")
        e102 = _get_timer_entity_id(entity_registry, "102")
        assert e101 is not None
        assert e102 is not None
        assert hass.states.get(e101) is not None
        assert hass.states.get(e102) is not None
        assert _get_timer_entity_id(entity_registry, "103") is None

        # Refresh with 101 removed and 103 added -> 103 added, 101 removed.
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_payload("102", label="Evening", time="20:00:00"),
                        _timer_payload("103", label="Noon", time="12:00:00"),
                    ]
                ),
            ),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert entity_registry.async_get(e101) is None
        assert hass.states.get(e101) is None
        assert hass.states.get(e102) is not None
        e103 = _get_timer_entity_id(entity_registry, "103")
        assert e103 is not None
        state_103 = hass.states.get(e103)
        assert state_103 is not None
        assert state_103.state == STATE_ON

        # Missing from entity_registry -> fallback schedules entity.async_remove().
        removed_calls: list[TimerSwitch] = []
        orig_async_remove = TimerSwitch.async_remove

        async def _spy_remove(self: TimerSwitch, *, force_remove: bool = False) -> None:
            removed_calls.append(self)
            await orig_async_remove(self, force_remove=force_remove)

        monkeypatch.setattr(entity_registry, "async_get_entity_id", lambda *_args: None)
        monkeypatch.setattr(TimerSwitch, "async_remove", _spy_remove)
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps([_timer_payload("102", label="Evening", time="20:00:00")]),
            ),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert len(removed_calls) == 1
        assert removed_calls[0]._timer_id == "103"
        state_103_after = hass.states.get(e103)
        assert state_103_after is None or state_103_after.state == STATE_UNAVAILABLE

        # None coordinator.data leaves remaining timer entities untouched.
        none_data: Any = None
        coordinator.async_set_updated_data(none_data)
        await hass.async_block_till_done()
        assert entity_registry.async_get(e102) is not None
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_timer_switch_name_formatting_and_dynamic_shower_temp_updates(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """TimerSwitch.name formats showers ('x'), compact days, and table updates."""
    # DEFAULT_SHOWER_TEMPERATURES = (38, 44, 50, 56, 62, 68)
    initial_timers = [
        _timer_payload(
            "101",
            time="07:30:00",
            day="Sun,Mon,Tue,Wed,Thu",
            quantity="55",
            label="Morning",
        ),
        _timer_payload(
            "102", time="07:30:00", day="Fri,Sat", quantity="1", label="Single"
        ),
        _timer_payload(
            "103",
            time="07:30:00",
            day="Sun,Mon,Tue,Wed,Thu,Fri,Sat",
            quantity="3",
            label="Daily3",
        ),
        _timer_payload(
            "104", time="07:30:00", day="Sun,Tue,Thu", quantity="38", label="Preset1"
        ),
        _timer_payload(
            "105",
            time="07:30:00",
            day="Sun,Mon,Tue,Wed,Thu,Sat",
            quantity="50",
            label="Preset3",
        ),
        _timer_payload(
            "106", time="07:30:00", day="", quantity="40", label="Fractional"
        ),
        _timer_payload(
            "107", time="", day="", quantity="55", label="NoTime"
        ),
    ]
    entry = await _setup_native_entry(hass, fake_dolphin_cloud, initial_timers)
    try:
        coordinator: UpdateCoordinator = entry.runtime_data

        expected_names = {
            "101": "07:30 3.8shw Sun-Thu · 55° · Morning",
            "102": "07:30 1shw Fri, Sat · 38° · Single",
            "103": "07:30 3shw Daily · 50° · Daily3",
            "104": "07:30 1shw Sun, Tue, Thu · 38° · Preset1",
            "105": "07:30 3shw Sun-Thu, Sat · 50° · Preset3",
            "106": "07:30 1.3shw Once · 40° · Fractional",
            "107": "3.8shw Once · 55° · NoTime",
        }
        timer_entity_ids = {
            tid: _get_timer_entity_id(entity_registry, tid) for tid in expected_names
        }
        for timer_id, expected_name in expected_names.items():
            eid = timer_entity_ids[timer_id]
            assert eid is not None
            state = hass.states.get(eid)
            assert state is not None
            assert state.attributes["icon"] == "mdi:timer-outline"
            friendly_name = state.attributes["friendly_name"]
            assert "Timer" not in friendly_name
            assert friendly_name in {
                expected_name,
                f"{DEVICE_NICKNAME_PRIMARY} {expected_name}",
            }

        # Update device.showerTemperature via coordinator refresh:
        # 50 becomes 2.7shw, 40 becomes 1shw.
        fake_dolphin_cloud.set_device_state(
            DEVICE_ID_PRIMARY,
            showerTemperature=[
                {"temp": 40},
                {"temp": 46},
                {"temp": 52},
                {"temp": 58},
                {"temp": 64},
                {"temp": 70},
            ],
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert timer_entity_ids["105"] is not None
        assert timer_entity_ids["106"] is not None
        state_105 = hass.states.get(timer_entity_ids["105"])
        state_106 = hass.states.get(timer_entity_ids["106"])
        assert state_105 is not None
        assert state_106 is not None
        assert state_105.attributes["friendly_name"] in {
            "07:30 2.7shw Sun-Thu, Sat · 50° · Preset3",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 2.7shw Sun-Thu, Sat · 50° · Preset3",
        }
        assert state_106.attributes["friendly_name"] in {
            "07:30 1shw Once · 40° · Fractional",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 1shw Once · 40° · Fractional",
        }

        # Temporary fallback to degrees when showerTemperature table is unavailable.
        fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, showerTemperature=[])
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert timer_entity_ids["101"] is not None
        assert timer_entity_ids["102"] is not None
        assert timer_entity_ids["103"] is not None
        state_101 = hass.states.get(timer_entity_ids["101"])
        state_102 = hass.states.get(timer_entity_ids["102"])
        state_103 = hass.states.get(timer_entity_ids["103"])
        assert state_101 is not None
        assert state_102 is not None
        assert state_103 is not None
        assert state_101.attributes["friendly_name"] in {
            "07:30 Sun-Thu · 55° · Morning",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 Sun-Thu · 55° · Morning",
        }
        assert state_102.attributes["friendly_name"] in {
            "07:30 1shw Fri, Sat · Single",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 1shw Fri, Sat · Single",
        }
        assert state_103.attributes["friendly_name"] in {
            "07:30 3shw Daily · Daily3",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 3shw Daily · Daily3",
        }

        # Fahrenheit unit system converts degree fallback to Fahrenheit with °.
        hass.config.units = US_CUSTOMARY_SYSTEM
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        state_101_f = hass.states.get(timer_entity_ids["101"])
        assert state_101_f is not None
        # 55°C == 131°F
        assert state_101_f.attributes["friendly_name"] in {
            "07:30 Sun-Thu · 131° · Morning",
            f"{DEVICE_NICKNAME_PRIMARY} 07:30 Sun-Thu · 131° · Morning",
        }
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_timer_switch_missing_timer_and_native_disabled_guards(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TimerSwitch handles missing timer data, fallback name, and native_api=None."""
    entry = await _setup_native_entry(
        hass, fake_dolphin_cloud, [_timer_payload("101")]
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        timer_switch = TimerSwitch(
            coordinator=coordinator,
            device=DEVICE_ID_PRIMARY,
            timer_id="999",
        )
        monkeypatch.setattr(timer_switch, "async_write_ha_state", lambda: None)

        assert timer_switch.name == "999"
        assert timer_switch.available is False
        assert timer_switch.is_on is False
        assert timer_switch.extra_state_attributes == {}

        # Empty time and missing quantity with empty days (is_once=True) shows Once.
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999", is_active=True, time="", days=[], quantity=None, label=""
        )
        assert timer_switch.name == "Once"
        assert timer_switch.available is True
        assert timer_switch.is_on is True

        # Whitespace-only time, invalid days (not once), missing quantity, and blank
        # label fall back to timer_id.
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999",
            is_active=True,
            time="   ",
            days=["Invalid"],
            quantity=None,
            label="   ",
        )
        assert timer_switch.name == "999"

        # Missing quantity with valid time formats time, Once, and label.
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999",
            is_active=True,
            time="07:30:00",
            days=[],
            quantity=None,
            label="Morning",
        )
        assert timer_switch.name == "07:30 Once · Morning"

        # Missing time with quantity formats target, Once, and label.
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999", is_active=True, time="", days=[], quantity=30, label="Timer"
        )
        assert timer_switch.name == "0shw Once · 30° · Timer"

        # 1-digit hour formats cleanly alongside target and Once (blank label omitted).
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999", is_active=True, time="7:30:00", days=[], quantity=30, label=""
        )
        assert timer_switch.name == "07:30 0shw Once · 30°"
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999", is_active=True, time="7:30", days=[], quantity=30, label="   "
        )
        assert timer_switch.name == "07:30 0shw Once · 30°"
        coordinator.data[DEVICE_ID_PRIMARY].timers["999"] = Timer(
            id="999", is_active=True, time="7", days=[], quantity=2, label="Timer"
        )
        assert timer_switch.name == "7 2shw Once · 44° · Timer"

        # Native API disabled -> unavailable and turn_on/off return early.
        coordinator.native_api = None
        assert timer_switch.available is False
        await timer_switch.async_turn_on()
        await timer_switch.async_turn_off()
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_startup_orphan_timer_cleanup_synced_vs_unsynced(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Startup removes orphan timer entries only for synced devices."""
    device_name = "MY_TIMER_BOILER"
    cloud = FakeDolphinCloud(
        devices=[{"deviceName": device_name, "nickname": "Timer Boiler"}]
    )

    with patch.object(aiohttp.ClientSession, "request", new=cloud.request_context):
        # Case 1: Synced device removes orphans without touching non-timer switches.
        synced_entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_startup_orphan_synced",
        )
        synced_entry.add_to_hass(hass)
        orphan_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
            config_entry=synced_entry,
            suggested_object_id=f"{device_name.lower()}_schedule_101",
        )
        legacy_timer_orphan = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{LEGACY_TIMER_UNIQUE_ID_MARKER}102",
            config_entry=synced_entry,
            suggested_object_id=f"{device_name.lower()}_timer_102",
        )
        kept_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{SCHEDULE_UNIQUE_ID_MARKER}102",
            config_entry=synced_entry,
            suggested_object_id=f"{device_name.lower()}_schedule_102",
        )
        kept_shabbat = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}_sabbath_mode",
            config_entry=synced_entry,
            suggested_object_id=f"{device_name.lower()}_sabbath_mode",
        )
        kept_drop = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}_drop1",
            config_entry=synced_entry,
            suggested_object_id=f"{device_name.lower()}_drop1",
        )

        cloud.set_error(
            ENDPOINT_LOGIN, (200, json.dumps({"sessionToken": "native-token"}))
        )
        cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_timer_payload("102", label="Evening")])),
        )

        assert await hass.config_entries.async_setup(synced_entry.entry_id)
        await hass.async_block_till_done()
        try:
            coordinator: UpdateCoordinator = synced_entry.runtime_data
            assert device_name in coordinator.timers_synced
            assert entity_registry.async_get(orphan_schedule.entity_id) is None
            assert entity_registry.async_get(legacy_timer_orphan.entity_id) is None
            assert entity_registry.async_get(kept_schedule.entity_id) is not None
            assert entity_registry.async_get(kept_shabbat.entity_id) is not None
            assert entity_registry.async_get(kept_drop.entity_id) is not None
        finally:
            await hass.config_entries.async_unload(synced_entry.entry_id)
            await hass.async_block_till_done()

        # Case 2: Unsynced device (get_timers failed on startup) preserves entries.
        unsynced_entry = MockConfigEntry(
            domain=DOMAIN,
            title="unsynced@example.com",
            unique_id="unsynced@example.com",
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
            entry_id="dolphin_startup_orphan_unsynced",
        )
        unsynced_entry.add_to_hass(hass)
        preserved_schedule = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{SCHEDULE_UNIQUE_ID_MARKER}201",
            config_entry=unsynced_entry,
            suggested_object_id=f"{device_name.lower()}_schedule_201",
        )
        preserved_legacy_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{device_name.lower()}{LEGACY_TIMER_UNIQUE_ID_MARKER}202",
            config_entry=unsynced_entry,
            suggested_object_id=f"{device_name.lower()}_timer_202",
        )
        cloud.set_error(ENDPOINT_GET_TIMERS, (500, HTML_ERROR_BODY))

        assert await hass.config_entries.async_setup(unsynced_entry.entry_id)
        await hass.async_block_till_done()
        try:
            unsynced_coord: UpdateCoordinator = unsynced_entry.runtime_data
            assert device_name not in unsynced_coord.timers_synced
            assert entity_registry.async_get(preserved_schedule.entity_id) is not None
            assert (
                entity_registry.async_get(preserved_legacy_timer.entity_id) is not None
            )
        finally:
            await hass.config_entries.async_unload(unsynced_entry.entry_id)
            await hass.async_block_till_done()


async def test_sync_timer_entities_skips_async_remove_when_hass_is_none(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TimerEntitySync guards fallback removal when entity.hass is None."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    detached_entity = TimerSwitch(
        coordinator=coordinator,
        device=DEVICE_ID_PRIMARY,
        timer_id="102",
    )
    assert detached_entity.hass is None

    async def _capture_remove(
        self: TimerSwitch, *, force_remove: bool = False
    ) -> None:
        raise AssertionError("async_remove must not be called when hass is None")

    monkeypatch.setattr(TimerSwitch, "async_remove", _capture_remove)

    timer_entities: TimerEntityMap = {
        ("regular", DEVICE_ID_PRIMARY, "102"): detached_entity
    }
    sync_helper = TimerEntitySync(
        hass,
        coordinator,
        entity_registry,
        MagicMock(),
        timer_entities,
    )

    with patch.object(
        hass, "async_create_task", wraps=hass.async_create_task
    ) as spy_task:
        sync_helper.sync()
        await hass.async_block_till_done()

        spy_task.assert_not_called()

    assert timer_entities == {}


async def test_drop_switch_name_fahrenheit_unit_system(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """DropSwitch.name converts Celsius to Fahrenheit with degree symbol only."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    hass.config.units = US_CUSTOMARY_SYSTEM

    # DEFAULT_SHOWER_TEMPERATURES = (38, 44, 50, 56, 62, 68)
    # 38°C -> 100°F, 44°C -> 111°F
    drop1 = DropSwitch(coordinator=coordinator, index=1, device=DEVICE_ID_PRIMARY)
    drop2 = DropSwitch(coordinator=coordinator, index=2, device=DEVICE_ID_PRIMARY)
    assert drop1.name == "1 Shower · 100°"
    assert drop2.name == "2 Showers · 111°"


@pytest.mark.parametrize(
    ("days", "is_once", "expected"),
    [
        (["fri", "Mon", "mon", "Sun"], False, "Sun, Mon, Fri"),
        (["Sun", "Mon", "Tue", "Thu", "Fri", "Sat"], False, "Sun-Tue, Thu-Sat"),
        ([], False, ""),
        (["Sun", "Funday", "", "Tue", "invalid"], False, "Sun, Tue"),
        (["Funday", "invalid"], False, ""),
    ],
)
def test_format_schedule_days_edge_cases(
    days: list[str], is_once: bool, expected: str
) -> None:
    """format_schedule_days normalizes case, duplicates, runs, empty, and unknowns."""
    assert format_schedule_days(days, is_once=is_once) == expected


async def test_fixed_temp_schedule_mode_switch_lifecycle_and_availability(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FixedTemperatureScheduleModeSwitch exposes CONFIG switch, toggles, and gates."""
    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        timers=[],
        settings={"isFixedTemperatureEnabled": "0"},
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        entity_id = _mode_entity_id()
        reg_entry = entity_registry.async_get(entity_id)
        assert reg_entry is not None
        assert reg_entry.unique_id == (
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
            f"{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
        )
        assert reg_entry.entity_category is EntityCategory.CONFIG

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_OFF
        assert state.attributes["icon"] == "mdi:calendar-clock"

        # Turn ON calls enableFixedTemperature.php and refreshes coordinator.
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_FIXED_TEMPERATURE, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS, (200, json.dumps([]))
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_FIXED_TEMPERATURE)) == 1
        assert hass.states.get(entity_id).state == STATE_ON  # type: ignore[union-attr]

        # Failure on disable raises HomeAssistantError and keeps state ON.
        fake_dolphin_cloud.set_error(
            ENDPOINT_DISABLE_FIXED_TEMPERATURE, (500, HTML_ERROR_BODY)
        )
        with pytest.raises(
            HomeAssistantError,
            match=(
                "Failed to disable fixed temperature schedule mode "
                f"for '{DEVICE_ID_PRIMARY}'"
            ),
        ):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                {ATTR_ENTITY_ID: entity_id},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == STATE_ON  # type: ignore[union-attr]

        # Turn OFF succeeds and refreshes coordinator.
        fake_dolphin_cloud.set_error(
            ENDPOINT_DISABLE_FIXED_TEMPERATURE, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert (
            len(fake_dolphin_cloud.get_calls(ENDPOINT_DISABLE_FIXED_TEMPERATURE)) == 2
        )
        assert hass.states.get(entity_id).state == STATE_OFF  # type: ignore[union-attr]

        # Failure on enable raises HomeAssistantError and keeps state OFF.
        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_FIXED_TEMPERATURE, (500, HTML_ERROR_BODY)
        )
        with pytest.raises(
            HomeAssistantError,
            match=(
                "Failed to enable fixed temperature schedule mode "
                f"for '{DEVICE_ID_PRIMARY}'"
            ),
        ):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_ON,
                {ATTR_ENTITY_ID: entity_id},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == STATE_OFF  # type: ignore[union-attr]

        # Direct availability & guard checks for settings_synced / native_api_enabled.
        mode_switch = FixedTemperatureScheduleModeSwitch(
            coordinator=coordinator, device=DEVICE_ID_PRIMARY
        )
        monkeypatch.setattr(mode_switch, "async_write_ha_state", lambda: None)
        assert mode_switch.available is True

        coordinator.settings_synced.discard(DEVICE_ID_PRIMARY)
        assert mode_switch.available is False

        coordinator.settings_synced.add(DEVICE_ID_PRIMARY)
        coordinator.native_api = None
        assert mode_switch.available is False
        assert mode_switch.is_on is False
        await mode_switch.async_turn_on()
        await mode_switch.async_turn_off()
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_timer_switch_naming_attributes_and_toggling(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FixedTemperatureTimerSwitch formats names, attributes, F units, and toggles."""
    # DEFAULT_SHOWER_TEMPERATURES = (38, 44, 50, 56, 62, 68) -> 50°C is 3shw.
    initial_fixed = [
        _fixed_timer_payload(
            "201",
            is_active="1",
            begin_time="07:00",
            end_time="07:26",
            day="Sun,Mon,Tue,Wed,Thu,Fri,Sat",
            is_once="0",
            is_target_on_start="1",
            trigger_threshold="4",
            temperature="50",
            label="Morning",
        ),
        _fixed_timer_payload(
            "202",
            is_active="0",
            begin_time="23:59",
            end_time="00:00",
            day="Sun,Mon,Tue,Wed,Thu,Fri,Sat",
            is_once="1",
            is_target_on_start="1",
            trigger_threshold="0",
            temperature="50",
            label="",
        ),
    ]
    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        timers=[],
        settings={"isFixedTemperatureEnabled": "1"},
        fixed_timers=initial_fixed,
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data

        e1 = _get_fixed_timer_entity_id(entity_registry, "201")
        e2 = _get_fixed_timer_entity_id(entity_registry, "202")
        assert e1 is not None
        assert e2 is not None
        reg1 = entity_registry.async_get(e1)
        assert reg1 is not None
        assert reg1.unique_id == (
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}"
            f"{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201"
        )

        s1 = hass.states.get(e1)
        s2 = hass.states.get(e2)
        assert s1 is not None
        assert s2 is not None
        assert s1.state == STATE_ON
        assert s2.state == STATE_OFF
        assert s1.attributes["icon"] == "mdi:timer-outline"
        assert s1.attributes["friendly_name"] in {
            "07:00-07:26 3shw Daily · 50° · Morning",
            f"{DEVICE_NICKNAME_PRIMARY} 07:00-07:26 3shw Daily · 50° · Morning",
        }
        # 23:59 -> 00:00 is a 1-min window, and isOnce="1" overrides 7-day list!
        assert s2.attributes["friendly_name"] in {
            "23:59 3shw Once · 50°",
            f"{DEVICE_NICKNAME_PRIMARY} 23:59 3shw Once · 50°",
        }
        assert not s2.attributes["friendly_name"].endswith(" · ")
        assert s1.attributes[ATTR_SCHEDULE_ID] == "201"
        assert s1.attributes[ATTR_BEGIN_TIME] == "07:00"
        assert s1.attributes[ATTR_END_TIME] == "07:26"
        assert s1.attributes[ATTR_DAYS] == [
            "Sun",
            "Mon",
            "Tue",
            "Wed",
            "Thu",
            "Fri",
            "Sat",
        ]
        assert s1.attributes[ATTR_IS_ONCE] is False
        assert s1.attributes[ATTR_TEMPERATURE] == 50
        assert s1.attributes[ATTR_TRIGGER_THRESHOLD] == 4
        assert s1.attributes[ATTR_PREHEAT_FOR_START_TIME] is True
        assert s1.attributes[ATTR_LABEL] == "Morning"

        # Fahrenheit unit conversion
        hass.config.units = US_CUSTOMARY_SYSTEM
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        s1_f = hass.states.get(e1)
        assert s1_f is not None
        # 50°C == 122°F
        assert s1_f.attributes["friendly_name"] in {
            "07:00-07:26 3shw Daily · 122° · Morning",
            f"{DEVICE_NICKNAME_PRIMARY} 07:00-07:26 3shw Daily · 122° · Morning",
        }

        # Failed disableFixedTemperatureTimer raises HomeAssistantError
        fake_dolphin_cloud.set_error(
            ENDPOINT_DISABLE_FIXED_TIMER, (500, HTML_ERROR_BODY)
        )
        with pytest.raises(
            HomeAssistantError, match="Failed to disable schedule '201'"
        ):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                {ATTR_ENTITY_ID: e1},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert hass.states.get(e1).state == STATE_ON  # type: ignore[union-attr]

        # Successful disable / enable
        fake_dolphin_cloud.set_error(
            ENDPOINT_DISABLE_FIXED_TIMER, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (
                200,
                json.dumps(
                    [_fixed_timer_payload("201", is_active="0"), initial_fixed[1]]
                ),
            ),
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: e1},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get(e1).state == STATE_OFF  # type: ignore[union-attr]

        fake_dolphin_cloud.set_error(
            ENDPOINT_ENABLE_FIXED_TIMER, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (
                200,
                json.dumps(
                    [_fixed_timer_payload("201", is_active="1"), initial_fixed[1]]
                ),
            ),
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: e1},
            blocking=True,
        )
        await hass.async_block_till_done()
        enable_call = fake_dolphin_cloud.get_calls(ENDPOINT_ENABLE_FIXED_TIMER)[-1]
        assert enable_call.data is not None
        assert enable_call.data["ID"] == "201"
        assert enable_call.data["appVersion"] == "3.8"
        assert hass.states.get(e1).state == STATE_ON  # type: ignore[union-attr]

        # Missing/blank fixed timer falls back to timer_id.
        missing_switch = FixedTemperatureTimerSwitch(
            coordinator=coordinator,
            device=DEVICE_ID_PRIMARY,
            timer_id="999",
        )
        monkeypatch.setattr(missing_switch, "async_write_ha_state", lambda: None)
        assert missing_switch.name == "999"
        assert missing_switch.available is False
        assert missing_switch.extra_state_attributes == {}

        coordinator.data[DEVICE_ID_PRIMARY].fixed_timers["999"] = (
            FixedTemperatureTimer(
                id="999",
                is_active=True,
                begin_time="",
                end_time="",
                days=[],
                is_once=False,
                is_target_on_start=False,
                trigger_threshold=0,
                temperature=None,
            )
        )
        assert missing_switch.name == "999"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_and_regular_entity_registry_pruning_on_startup_and_mode_switch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Startup and live mode switches prune inactive-mode timer entities."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: True},
        entry_id="dolphin_mode_prune_test",
    )
    entry.add_to_hass(hass)

    stale_regular = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
        config_entry=entry,
        suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_schedule_101",
    )
    stale_fixed = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{FIXED_SCHEDULE_UNIQUE_ID_MARKER}299",
        config_entry=entry,
        suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_fixed_schedule_299",
    )
    kept_fixed = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201",
        config_entry=entry,
        suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_fixed_schedule_201",
    )

    fake_dolphin_cloud.set_error(
        ENDPOINT_LOGIN, (200, json.dumps({"sessionToken": "native-token"}))
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_SETTINGS,
        (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_FIXED_TIMERS,
        (200, json.dumps([_fixed_timer_payload("201")])),
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_TIMERS,
        (200, json.dumps([_timer_payload("101")])),
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    try:
        # Startup in fixed mode pruned stale regular and stale fixed entities.
        assert entity_registry.async_get(stale_regular.entity_id) is None
        assert entity_registry.async_get(stale_fixed.entity_id) is None
        assert entity_registry.async_get(kept_fixed.entity_id) is not None
        assert hass.states.get(kept_fixed.entity_id) is not None
        assert _get_timer_entity_id(entity_registry, "101") is None

        # Toggle mode switch OFF -> switches to regular mode, prunes 201, adds 101.
        fake_dolphin_cloud.set_error(
            ENDPOINT_DISABLE_FIXED_TEMPERATURE, (200, json.dumps({"Success": "done"}))
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "0"})),
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: _mode_entity_id()},
            blocking=True,
        )
        await hass.async_block_till_done()

        assert entity_registry.async_get(kept_fixed.entity_id) is None
        assert hass.states.get(kept_fixed.entity_id) is None
        e_101 = _get_timer_entity_id(entity_registry, "101")
        assert e_101 is not None
        assert hass.states.get(e_101) is not None

        # Refresh back into fixed mode -> prunes 101 and re-adds 201.
        coordinator: UpdateCoordinator = entry.runtime_data
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert entity_registry.async_get(e_101) is None
        assert hass.states.get(e_101) is None
        e_201 = _get_fixed_timer_entity_id(entity_registry, "201")
        assert e_201 is not None
        assert hass.states.get(e_201) is not None
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize("label_option", [None, False])
async def test_schedule_label_not_created_or_assigned_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
    label_option: bool | None,
) -> None:
    """Default behavior creates and assigns no HA label."""
    extra_options: dict[str, Any] = {}
    if label_option is not None:
        extra_options[CONF_ENABLE_SCHEDULE_LABEL] = label_option

    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        [_timer_payload("101")],
        settings={"isFixedTemperatureEnabled": "0"},
        fixed_timers=[_fixed_timer_payload("201")],
        extra_options=extra_options,
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data

        assert list(label_registry.async_list_labels()) == []
        e_101 = _get_timer_entity_id(entity_registry, "101")
        assert e_101 is not None
        reg_101 = entity_registry.async_get(e_101)
        assert reg_101 is not None
        assert reg_101.labels == set()

        # Dynamically added regular timer also gets no label.
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_payload("101"),
                        _timer_payload("102", label="Dynamic"),
                    ]
                ),
            ),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert list(label_registry.async_list_labels()) == []
        e_102 = _get_timer_entity_id(entity_registry, "102")
        assert e_102 is not None
        reg_102 = entity_registry.async_get(e_102)
        assert reg_102 is not None
        assert reg_102.labels == set()

        # Fixed-temperature timer also gets no label.
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert list(label_registry.async_list_labels()) == []
        e_201 = _get_fixed_timer_entity_id(entity_registry, "201")
        assert e_201 is not None
        fixed_201 = entity_registry.async_get(e_201)
        assert fixed_201 is not None
        assert fixed_201.labels == set()
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("extra_options", "expected_label_name"),
    [
        ({CONF_ENABLE_SCHEDULE_LABEL: True}, SCHEDULE_LABEL_NAME),
        (
            {
                CONF_ENABLE_SCHEDULE_LABEL: True,
                CONF_SCHEDULE_LABEL_NAME: "  Custom Boiler Label  ",
            },
            "Custom Boiler Label",
        ),
    ],
)
async def test_schedule_label_assigned_to_regular_and_dynamic_timers_only(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
    extra_options: dict[str, Any],
    expected_label_name: str,
) -> None:
    """Regular/dynamic TimerSwitch gets configured schedule label; others do not."""
    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        [_timer_payload("101")],
        settings={"isFixedTemperatureEnabled": "0"},
        extra_options=extra_options,
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data

        label_entry = label_registry.async_get_label_by_name(expected_label_name)
        assert label_entry is not None
        assert label_entry.name == expected_label_name
        assert label_entry.icon == SCHEDULE_LABEL_ICON

        e_101 = _get_timer_entity_id(entity_registry, "101")
        assert e_101 is not None
        timer_entry = entity_registry.async_get(e_101)
        assert timer_entry is not None
        assert timer_entry.entity_category is None
        assert label_entry.label_id in timer_entry.labels

        # Non-schedule switches must NOT receive the schedule label.
        non_schedule_ids = [
            _mode_entity_id(),
            SHABBAT_ENTITY_ID,
            FIXED_TEMP_ENTITY_ID,
            *(drop_entity_id(i) for i in range(1, 7)),
        ]
        for entity_id in non_schedule_ids:
            reg_entry = entity_registry.async_get(entity_id)
            assert reg_entry is not None
            assert label_entry.label_id not in reg_entry.labels

        # Dynamically added schedule via TimerEntitySync also receives the label.
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_payload("101"),
                        _timer_payload("102", label="Dynamic"),
                    ]
                ),
            ),
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        e_102 = _get_timer_entity_id(entity_registry, "102")
        assert e_102 is not None
        dynamic_entry = entity_registry.async_get(e_102)
        assert dynamic_entry is not None
        assert dynamic_entry.entity_category is None
        assert label_entry.label_id in dynamic_entry.labels
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_schedule_label_assigned_to_fixed_timers_and_preserves_existing(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """FixedTemperatureTimerSwitch reuses label and preserves user labels."""
    existing_schedule_label = label_registry.async_create(
        SCHEDULE_LABEL_NAME,
        color="blue",
        icon="mdi:calendar-star",
    )
    user_label = label_registry.async_create("Morning Routine")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
        },
        entry_id="dolphin_fixed_label_preserve_test",
    )
    entry.add_to_hass(hass)

    pre_existing_fixed = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201",
        config_entry=entry,
        suggested_object_id=f"{DEVICE_ID_PRIMARY.lower()}_fixed_schedule_201",
    )
    entity_registry.async_update_entity(
        pre_existing_fixed.entity_id,
        labels={user_label.label_id},
    )

    fake_dolphin_cloud.set_error(
        ENDPOINT_LOGIN, (200, json.dumps({"sessionToken": "native-token"}))
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_SETTINGS,
        (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
    )
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_FIXED_TIMERS,
        (200, json.dumps([_fixed_timer_payload("201"), _fixed_timer_payload("202")])),
    )
    fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    try:
        # Pre-existing label is reused without duplicating or overwriting color/icon.
        matching_labels = [
            lbl
            for lbl in label_registry.async_list_labels()
            if lbl.name == SCHEDULE_LABEL_NAME
        ]
        assert len(matching_labels) == 1
        assert matching_labels[0].label_id == existing_schedule_label.label_id
        assert matching_labels[0].color == "blue"
        assert matching_labels[0].icon == "mdi:calendar-star"

        fixed_201 = entity_registry.async_get(pre_existing_fixed.entity_id)
        e_202 = _get_fixed_timer_entity_id(entity_registry, "202")
        assert e_202 is not None
        fixed_202 = entity_registry.async_get(e_202)
        assert fixed_201 is not None
        assert fixed_202 is not None
        assert fixed_201.entity_category is None
        assert fixed_202.entity_category is None
        assert fixed_201.labels == {
            user_label.label_id,
            existing_schedule_label.label_id,
        }
        assert existing_schedule_label.label_id in fixed_202.labels
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_schedule_label_rename_and_disable_end_to_end_via_options_flow(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Renaming or disabling schedule label reloads entry and updates timers."""
    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        [_timer_payload("101")],
        settings={"isFixedTemperatureEnabled": "0"},
        extra_options={
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: "Initial Schedules",
        },
    )
    try:
        initial_label = label_registry.async_get_label_by_name("Initial Schedules")
        assert initial_label is not None
        user_label = label_registry.async_create("User Keep")

        timer_id = _get_timer_entity_id(entity_registry, "101")
        assert timer_id is not None
        timer_entry = entity_registry.async_get(timer_id)
        assert timer_entry is not None
        entity_registry.async_update_entity(
            timer_id,
            labels=timer_entry.labels | {user_label.label_id},
        )
        timer_entry = entity_registry.async_get(timer_id)
        assert timer_entry is not None
        assert timer_entry.labels == {
            initial_label.label_id,
            user_label.label_id,
        }

        # Rename schedule label via OptionsFlow -> reloads entry & reassigns label.
        menu = await hass.config_entries.options.async_init(entry.entry_id)
        settings = await hass.config_entries.options.async_configure(
            menu["flow_id"],
            user_input={"next_step_id": "settings"},
        )
        label_step = await hass.config_entries.options.async_configure(
            settings["flow_id"],
            user_input={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: True,
            },
        )
        await hass.config_entries.options.async_configure(
            label_step["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "Renamed Schedules"},
        )
        await hass.async_block_till_done()

        assert label_registry.async_get_label_by_name("Initial Schedules") is not None
        renamed_label = label_registry.async_get_label_by_name("Renamed Schedules")
        assert renamed_label is not None
        assert renamed_label.icon == SCHEDULE_LABEL_ICON
        timer_entry = entity_registry.async_get(timer_id)
        assert timer_entry is not None
        assert timer_entry.labels == {
            renamed_label.label_id,
            user_label.label_id,
        }
        mode_entry = entity_registry.async_get(_mode_entity_id())
        assert mode_entry is not None
        assert renamed_label.label_id not in mode_entry.labels

        # Disable schedule label via OptionsFlow -> reloads entry & removes label.
        menu2 = await hass.config_entries.options.async_init(entry.entry_id)
        settings2 = await hass.config_entries.options.async_configure(
            menu2["flow_id"],
            user_input={"next_step_id": "settings"},
        )
        await hass.config_entries.options.async_configure(
            settings2["flow_id"],
            user_input={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: False,
            },
        )
        await hass.async_block_till_done()

        assert label_registry.async_get_label_by_name("Renamed Schedules") is not None
        timer_entry = entity_registry.async_get(timer_id)
        assert timer_entry is not None
        assert timer_entry.labels == {user_label.label_id}
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_drop_switch_parses_string_temps_and_ignores_malformed_entries(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """DropSwitch accepts numeric string temps and rejects bool/NaN/non-dict items."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    device = coordinator.data[DEVICE_ID_PRIMARY]

    device.showerTemperature = [
        {"temp": "50"},
        {"temp": True},
        {"temp": float("nan")},
        None,  # type: ignore[list-item]
    ]
    device.power = True
    device._targetTemperature = 50.0

    drops = [
        DropSwitch(
            coordinator=coordinator,
            index=i,
            device=DEVICE_ID_PRIMARY,
        )
        for i in range(1, 5)
    ]
    drop1, drop2, drop3, drop4 = drops

    assert drop1.available is True
    assert drop1.is_on is False
    assert drop1.name == "1 Shower · 50°"
    assert drop2.available is False
    assert drop3.available is False
    assert drop4.available is False

    # Turning on drop1 works even when already heating with targetTemperature=None.
    device._targetTemperature = None
    await drop1.async_turn_on()
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) == 1
    assert drop1.is_on is True
    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 1
    assert on_calls[0].data is not None
    assert on_calls[0].data["temperature"] == 50.0


async def test_fixed_temperature_uses_last_target_and_clears_drop(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """FixedTemperature falls back to last_target and clears active drop."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    device = coordinator.data[DEVICE_ID_PRIMARY]
    device._targetTemperature = None
    device.last_target = 58.0
    coordinator.set_active_drop(DEVICE_ID_PRIMARY, 3, 50)
    fake_dolphin_cloud.clear_calls()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"])
    assert len(calls) == 1
    assert calls[0].data is not None
    assert calls[0].data["temperature"] == 58.0
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None


async def test_timer_switches_handle_native_auth_error_and_mode_mismatch(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Native auth errors trigger reauth and mismatched-mode timers go unavailable."""
    from homeassistant.config_entries import SOURCE_REAUTH

    from custom_components.dolphin_boiler.API.dolphin_native import (
        DolphinNativeAuthError,
    )

    entry = await _setup_native_entry(
        hass,
        fake_dolphin_cloud,
        [_timer_payload("101")],
        settings={"isFixedTemperatureEnabled": "0"},
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        mode_switch = FixedTemperatureScheduleModeSwitch(
            coordinator=coordinator, device=DEVICE_ID_PRIMARY
        )
        timer_switch = TimerSwitch(
            coordinator=coordinator, device=DEVICE_ID_PRIMARY, timer_id="101"
        )
        assert timer_switch.available is True

        # Mode mismatch marks regular TimerSwitch unavailable even with cached timer.
        coordinator.data[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled = True
        assert timer_switch.available is False
        coordinator.data[DEVICE_ID_PRIMARY].is_fixed_temperature_enabled = False

        assert coordinator.native_api is not None
        with (
            patch.object(
                coordinator.native_api,
                "enable_fixed_temperature",
                side_effect=DolphinNativeAuthError("expired"),
            ),
            pytest.raises(DolphinNativeAuthError),
        ):
            await mode_switch._async_set_mode(True)
        await hass.async_block_till_done()
        assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1

        with (
            patch.object(
                coordinator.native_api.timers,
                "enable",
                side_effect=DolphinNativeAuthError("expired"),
            ),
            pytest.raises(DolphinNativeAuthError),
        ):
            await timer_switch._async_set_active(True)
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_timer_entity_sync_prunes_delayed_device_and_handles_add_race(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """TimerEntitySync prunes delayed devices and marks pending entities removed."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    stale_uid = _timer_unique_id("999")
    stale_entry = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        stale_uid,
        config_entry=init_integration,
    )

    coordinator.timers_synced.clear()
    _added, add_entities = make_add_entities_collector()
    sync_helper = TimerEntitySync(
        hass,
        coordinator,
        entity_registry,
        add_entities,
        {},
    )
    # Device not yet synced -> stale entry untouched.
    sync_helper.sync()
    assert entity_registry.async_get(stale_entry.entity_id) is not None

    # Device finishes syncing -> stale entry pruned.
    coordinator.timers_synced.add(DEVICE_ID_PRIMARY)
    sync_helper.sync()
    assert entity_registry.async_get(stale_entry.entity_id) is None

    # Async add/remove race: remove before async_added_to_hass sets _removed=True.
    pending = TimerSwitch(
        coordinator=coordinator, device=DEVICE_ID_PRIMARY, timer_id="777"
    )
    sync_helper._timer_entities[("regular", DEVICE_ID_PRIMARY, "777")] = pending
    assert pending.hass is None
    sync_helper.sync()
    assert pending._removed is True

    # Calling async_added_to_hass on the removed entity cleans it up without labeling.
    pending.hass = hass
    pending.entity_id = "switch.pending_timer_777"
    pending_entry = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        _timer_unique_id("777"),
        config_entry=init_integration,
    )
    pending.entity_id = pending_entry.entity_id
    with patch(
        "homeassistant.helpers.entity.Entity.async_added_to_hass",
        new_callable=AsyncMock,
    ):
        await pending.async_added_to_hass()
    assert entity_registry.async_get(pending_entry.entity_id) is None
