"""Tests for the Dolphin water_heater platform (DolphinWaterHeater)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.water_heater.const import (
    ATTR_OPERATION_MODE,
    SERVICE_SET_OPERATION_MODE,
    SERVICE_SET_TEMPERATURE,
    STATE_ELECTRIC,
    WaterHeaterEntityFeature,
)
from homeassistant.components.water_heater.const import (
    DOMAIN as WATER_HEATER_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_UNAVAILABLE,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.dolphin_boiler.const import (
    ATTR_ESTIMATED_TARGET_TIME,
    DOMAIN,
    MAX_TEMP,
    MIN_TEMP,
    TARGET_TEMP_STEP,
)
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from custom_components.dolphin_boiler.water_heater import DolphinWaterHeater
from tests.conftest import FakeDolphinCloud, setup_platform_integration
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEFAULT_ESTIMATED_TARGET_TIME,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
)

ENTITY_ID = "water_heater.master_boiler"


async def test_water_heater_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot all water_heater entities and states."""
    async with setup_platform_integration(
        hass, mock_config_entry, [Platform.WATER_HEATER]
    ):
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


async def test_water_heater_entity_registration_and_attributes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Water heater entity registers with deterministic unique_id and DeviceInfo."""
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"water_heater.{DEVICE_ID_PRIMARY.lower()}"
    assert entry.domain == WATER_HEATER_DOMAIN

    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
    assert isinstance(device, dr.DeviceEntry)
    assert device.name == DEVICE_NICKNAME_PRIMARY
    assert device.manufacturer == "Dolphin"
    assert (DOMAIN, DEVICE_ID_PRIMARY) in device.identifiers

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes["current_temperature"] == 42
    # Regression check (1.7): target_temperature stays valid even when off.
    assert state.attributes["temperature"] == 55
    assert state.attributes["min_temp"] == MIN_TEMP
    assert state.attributes["max_temp"] == MAX_TEMP
    assert state.attributes["target_temp_step"] == TARGET_TEMP_STEP
    assert state.attributes[ATTR_ESTIMATED_TARGET_TIME] is None
    assert state.attributes["operation_list"] == [STATE_ELECTRIC, STATE_OFF]
    assert state.attributes["operation_mode"] == STATE_OFF
    assert "icon" not in state.attributes
    expected_features = (
        WaterHeaterEntityFeature.TARGET_TEMPERATURE
        | WaterHeaterEntityFeature.OPERATION_MODE
        | WaterHeaterEntityFeature.ON_OFF
    )
    assert (
        state.attributes["supported_features"] & expected_features == expected_features
    )
    assert (
        hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        or state.attributes.get("temperature_unit") is None
    )


async def test_water_heater_heating_state_and_shabbat_stays_available(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Water heater reflects heating state and stays available (blocked) in Shabbat."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY,
        Power="ON",
        Temperature=48,
        targetTemperature=60,
        estimatedTargetTime=DEFAULT_ESTIMATED_TARGET_TIME,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ELECTRIC
    assert state.attributes["operation_mode"] == STATE_ELECTRIC
    assert state.attributes["current_temperature"] == 48
    assert state.attributes["temperature"] == 60
    assert state.attributes[ATTR_ESTIMATED_TARGET_TIME] == DEFAULT_ESTIMATED_TARGET_TIME

    # Turning off clears estimated_target_time.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="OFF", estimatedTargetTime=None
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_ESTIMATED_TARGET_TIME] is None

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Shabbat="ON")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE
    assert state.state == STATE_OFF

    # Commands are rejected with translated ServiceValidationError in Sabbath mode.
    fake_dolphin_cloud.clear_calls()
    for service, data in (
        (SERVICE_TURN_ON, {ATTR_ENTITY_ID: ENTITY_ID}),
        (SERVICE_TURN_OFF, {ATTR_ENTITY_ID: ENTITY_ID}),
        (
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 60},
        ),
    ):
        with pytest.raises(ServiceValidationError) as exc_info:
            await hass.services.async_call(
                WATER_HEATER_DOMAIN, service, data, blocking=True
            )
        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "sabbath_mode"
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]) == []


async def test_water_heater_turn_on_off_and_operation_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """turn_on, turn_off, and set_operation_mode call the expected API endpoints."""
    # Turning OFF when already OFF is a no-op.
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]) == []

    # Turn ON via water_heater.turn_on -> calls turnOnManually with max_temp=71.
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 1
    assert on_calls[0].data is not None
    assert on_calls[0].data["temperature"] == MAX_TEMP

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ELECTRIC

    # Setting ELECTRIC when already ELECTRIC is a no-op.
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_OPERATION_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: STATE_ELECTRIC},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []

    # Invalid operation_mode is rejected by HA's WaterHeaterEntity validation.
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_SET_OPERATION_MODE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: "invalid_mode"},
            blocking=True,
        )

    # Turn OFF via water_heater.turn_off.
    coordinator: UpdateCoordinator = init_integration.runtime_data
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    off_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])
    assert len(off_calls) == 1
    assert (
        fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_fixed_temperature"]) == []
    )
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF


async def test_water_heater_turn_off_disables_fixed_temperature(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Turning water heater off while fixedTemperature is active also disables it."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_OPERATION_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: STATE_OFF},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])) == 1
    assert (
        len(
            fake_dolphin_cloud.get_calls(
                API_ENDPOINTS["turn_off_fixed_temperature"]
            )
        )
        == 1
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is False


async def test_water_heater_turn_off_disables_fixed_temperature_even_when_power_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Turning water heater off disables fixedTemperature even if power is False."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="OFF", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_OPERATION_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: STATE_OFF},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]) == []
    assert (
        len(
            fake_dolphin_cloud.get_calls(
                API_ENDPOINTS["turn_off_fixed_temperature"]
            )
        )
        == 1
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is False


async def test_water_heater_turn_off_keeps_fixed_temperature_on_api_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """When turnOffFixedTemperature fails, it raises and fixedTemperature stays True."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_fixed_temperature"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_SET_OPERATION_MODE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: STATE_OFF},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])) == 1
    assert (
        len(
            fake_dolphin_cloud.get_calls(
                API_ENDPOINTS["turn_off_fixed_temperature"]
            )
        )
        == 1
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is True


async def test_water_heater_operation_mode_api_failures_do_not_mutate_state(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Failed turnOnManually or turnOffManually raises without state mutation."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_on_manually"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert coordinator.data[DEVICE_ID_PRIMARY].power is False

    # Now set device ON and fail turnOffManually.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_manually"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert coordinator.data[DEVICE_ID_PRIMARY].power is True
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is True
    assert (
        fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_fixed_temperature"]) == []
    )


async def test_water_heater_set_temperature_branches(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """set_temperature handles >= current, fixedTemp, < current, None, and failure."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    # 1. Target >= current (42) -> calls turnOnManually(65).
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 65},
        blocking=True,
    )
    await hass.async_block_till_done()
    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 1
    assert on_calls[0].data is not None
    assert on_calls[0].data["temperature"] == 65.0

    # 2. Target >= current with fixedTemperature=True -> also updates fixed temp.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, fixedTemperature="ON")
    await coordinator.async_refresh()
    fake_dolphin_cloud.clear_calls()

    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 68},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])) == 1
    fixed_calls = fake_dolphin_cloud.get_calls(
        API_ENDPOINTS["set_fixed_temperature"]
    )
    assert len(fixed_calls) == 1
    assert fixed_calls[0].data is not None
    assert fixed_calls[0].data["temperature"] == 68.0

    # 3. Failed turnOnManually raises and aborts before set_fixed_temperature.
    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_on_manually"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 70},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"]) == []

    # 4. Target < current (42) while fixedTemperature=True lowers fixed temp setpoint.
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 30},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []
    fixed_calls = fake_dolphin_cloud.get_calls(
        API_ENDPOINTS["set_fixed_temperature"]
    )
    assert len(fixed_calls) == 1
    assert fixed_calls[0].data is not None
    assert fixed_calls[0].data["temperature"] == 30.0
    assert coordinator.data[DEVICE_ID_PRIMARY].targetTemperature == 30.0

    # 5. Target < current (42) while fixedTemperature=False logs warning, no mutation.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, fixedTemperature="OFF", targetTemperature=55
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 30},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"]) == []
    assert coordinator.data[DEVICE_ID_PRIMARY].targetTemperature == 55.0


async def test_water_heater_set_temperature_raises_when_fixed_temp_fails(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Failed turnOnFixedTemperature raises translated HomeAssistantError."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, fixedTemperature="ON")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["set_fixed_temperature"], (500, "err")
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 66},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"

    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])) == 1
    assert (
        len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"])) == 1
    )


async def test_water_heater_missing_data_and_noop_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Properties and service methods guard against missing coordinator data."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    entity = DolphinWaterHeater(coordinator=coordinator, device=DEVICE_ID_PRIMARY)
    monkeypatch.setattr(entity, "async_write_ha_state", lambda: None)
    monkeypatch.setattr(
        coordinator, "async_refresh", AsyncMock(return_value=None)
    )

    # Missing ATTR_TEMPERATURE -> no-op.
    await entity.async_set_temperature()

    # Clear coordinator data -> properties return None / False, commands return early.
    coordinator.data = cast_none()
    assert entity.native_current_temperature is None
    assert entity.native_target_temperature is None
    assert entity.current_operation is None
    assert entity.extra_state_attributes == {ATTR_ESTIMATED_TARGET_TIME: None}
    assert entity.available is False
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    await entity.async_set_operation_mode(STATE_ELECTRIC)


def cast_none() -> Any:
    """Return None typed as Any for coordinator.data edge-case tests."""
    return None


async def test_water_heater_set_temperature_rounding_clamping_and_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """set_temperature rounds °F floats, clamps range, honors mode, clears drop."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    entity = DolphinWaterHeater(coordinator=coordinator, device=DEVICE_ID_PRIMARY)
    entity.hass = hass
    entity.entity_id = ENTITY_ID

    # Float °F -> °C rounding (52.777 -> 53.0) and clears active drop.
    coordinator.set_active_drop(DEVICE_ID_PRIMARY, 3, 50)
    fake_dolphin_cloud.clear_calls()
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 52.777})
    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 1
    assert on_calls[0].data is not None
    assert on_calls[0].data["temperature"] == 53.0
    assert coordinator.get_active_drop(DEVICE_ID_PRIMARY) is None

    # Clamps above MAX_TEMP (90 -> 71).
    fake_dolphin_cloud.clear_calls()
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 90})
    on_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])
    assert len(on_calls) == 1
    assert on_calls[0].data is not None
    assert on_calls[0].data["temperature"] == float(MAX_TEMP)

    # Clamps below MIN_TEMP (10 -> 20) in fixed temp mode.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, fixedTemperature="ON")
    await coordinator.async_refresh()
    fake_dolphin_cloud.clear_calls()
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 10})
    fixed_calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"])
    assert len(fixed_calls) == 1
    assert fixed_calls[0].data is not None
    assert fixed_calls[0].data["temperature"] == float(MIN_TEMP)

    # Passing operation_mode=STATE_OFF turns boiler off instead of heating.
    fake_dolphin_cloud.clear_calls()
    await entity.async_set_temperature(
        **{ATTR_TEMPERATURE: 60, ATTR_OPERATION_MODE: STATE_OFF}
    )
    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"])) == 1
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []

    # Invalid operation_mode raises ServiceValidationError.
    with pytest.raises(ServiceValidationError):
        await entity.async_set_temperature(
            **{ATTR_TEMPERATURE: 60, ATTR_OPERATION_MODE: "bogus"}
        )
