"""Tests for the Dolphin climate platform (DolphinWaterHeater)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.components.climate.const import ClimateEntityFeature, HVACMode
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin.climate import DolphinWaterHeater
from custom_components.dolphin.const import (
    ATTR_ESTIMATED_TARGET_TIME,
    DOMAIN,
    MAX_TEMP,
    MIN_TEMP,
    TARGET_TEMP_STEP,
)
from custom_components.dolphin.coordinator import UpdateCoordinator
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEFAULT_ESTIMATED_TARGET_TIME,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
)

ENTITY_ID = "climate.master_boiler"


async def test_climate_entity_registration_and_attributes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Climate entity registers with deterministic unique_id and DeviceInfo."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    entry = ent_reg.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"climate.{DEVICE_ID_PRIMARY.lower()}"
    assert entry.domain == CLIMATE_DOMAIN

    assert entry.device_id is not None
    device = dev_reg.async_get(entry.device_id)
    assert device is not None
    assert device.name == DEVICE_NICKNAME_PRIMARY
    assert device.manufacturer == "Dolphin"
    assert (DOMAIN, DEVICE_ID_PRIMARY) in device.identifiers

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes["current_temperature"] == 42
    # Regression check (1.7): target_temperature stays valid even when off.
    assert state.attributes["temperature"] == 55
    assert state.attributes["min_temp"] == MIN_TEMP
    assert state.attributes["max_temp"] == MAX_TEMP
    assert state.attributes["target_temp_step"] == TARGET_TEMP_STEP
    assert state.attributes[ATTR_ESTIMATED_TARGET_TIME] is None
    assert state.attributes["hvac_modes"] == [HVACMode.HEAT, HVACMode.OFF]
    expected_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    assert (
        state.attributes["supported_features"] & expected_features == expected_features
    )
    assert (
        hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        or state.attributes.get("temperature_unit") is None
    )


async def test_climate_heating_state_and_shabbat_unavailability(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Climate entity reflects heating state and becomes unavailable in Shabbat."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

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
    assert state.state == HVACMode.HEAT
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
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_ESTIMATED_TARGET_TIME] is None

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Shabbat="ON")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_climate_turn_on_off_and_hvac_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """turn_on, turn_off, and set_hvac_mode call the expected API endpoints."""
    # Turning OFF when already OFF is a no-op.
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_manually"]) == []

    # Turn ON via climate.turn_on -> calls turnOnManually with max_temp=71.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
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
    assert state.state == HVACMode.HEAT

    # Turning HEAT when already HEAT is a no-op.
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_HVAC_MODE: HVACMode.HEAT},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []

    # Turn OFF via climate.turn_off.
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    await hass.services.async_call(
        CLIMATE_DOMAIN,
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
    assert state.state == HVACMode.OFF


async def test_climate_turn_off_disables_fixed_temperature(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Turning HVAC off while fixedTemperature is active also disables fixed temp."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_HVAC_MODE: HVACMode.OFF},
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


async def test_climate_turn_off_keeps_fixed_temperature_on_api_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """When turnOffFixedTemperature fails, fixedTemperature stays True."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", fixedTemperature="ON"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_fixed_temperature"], (500, "err")
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_HVAC_MODE: HVACMode.OFF},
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
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is True


async def test_climate_hvac_mode_api_failures_do_not_mutate_state(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Failed turnOnManually or turnOffManually aborts without state mutation."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_on_manually"], (500, "err")
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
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
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].power is True
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is True
    assert (
        fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_off_fixed_temperature"]) == []
    )


async def test_climate_set_temperature_branches(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """set_temperature handles >= current, fixedTemp, < current, None, and failure."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

    # 1. Target >= current (42) -> calls turnOnManually(65).
    await hass.services.async_call(
        CLIMATE_DOMAIN,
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
        CLIMATE_DOMAIN,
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

    # 3. Failed turnOnManually aborts before set_fixed_temperature.
    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_on_manually"], (500, "err")
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 70},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"]) == []

    # 4. Target < current (42) -> clamps targetTemperature to current without API call.
    fake_dolphin_cloud.clear_calls()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 30},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []
    assert coordinator.data[DEVICE_ID_PRIMARY].targetTemperature == 42


async def test_climate_set_temperature_logs_warning_when_fixed_temp_fails(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failed turnOnFixedTemperature logs a warning and still refreshes."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, fixedTemperature="ON")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["set_fixed_temperature"], (500, "err")
    )
    with caplog.at_level("WARNING", logger="custom_components.dolphin.climate"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 66},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"])) == 1
    assert (
        len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["set_fixed_temperature"])) == 1
    )
    assert (
        len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_main_screen_data"])) >= 1
    )
    assert "Failed to update fixed temperature" in caplog.text


async def test_climate_missing_data_and_noop_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Properties and service methods guard against missing coordinator data."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    entity = DolphinWaterHeater(
        hass=hass, coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )
    monkeypatch.setattr(entity, "async_write_ha_state", lambda: None)
    monkeypatch.setattr(
        coordinator, "async_request_refresh", AsyncMock(return_value=None)
    )

    # Missing ATTR_TEMPERATURE -> no-op.
    await entity.async_set_temperature()

    # Clear coordinator data -> properties return None / False, commands return early.
    coordinator.data = cast_none()
    assert entity.native_current_temperature is None
    assert entity.native_target_temperature is None
    assert entity.hvac_mode is None
    assert entity.extra_state_attributes == {ATTR_ESTIMATED_TARGET_TIME: None}
    assert entity.available is False
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 55})
    await entity.async_set_hvac_mode(HVACMode.HEAT)


def cast_none() -> Any:
    """Return None typed as Any for coordinator.data edge-case tests."""
    return None
