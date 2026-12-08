"""Tests for the Dolphin switch platform (Shabbat, FixedTemperature, DropSwitch)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin_boiler.const import DOMAIN
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from custom_components.dolphin_boiler.switch import (
    DropSwitch,
    FixedTemperature,
    ShabbatSwitch,
    async_setup_entry,
)
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEFAULT_SHOWER_TEMPERATURES,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
)

SHABBAT_ENTITY_ID = f"switch.{DEVICE_ID_PRIMARY.lower()}_sabbath_mode"
FIXED_TEMP_ENTITY_ID = f"switch.{DEVICE_ID_PRIMARY.lower()}_fixed_temperature"
WATER_HEATER_ENTITY_ID = "water_heater.master_boiler"


def drop_entity_id(index: int) -> str:
    """Return the expected entity_id for DropSwitch 1..6."""
    return f"switch.{DEVICE_ID_PRIMARY.lower()}_drop{index}"


async def test_switch_registration_unique_ids_and_device_name(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """All 8 switches register with deterministic unique_ids and boiler device name."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    expected_unique_ids = {
        SHABBAT_ENTITY_ID: f"switch.{DEVICE_ID_PRIMARY.lower()}_sabbath_mode",
        FIXED_TEMP_ENTITY_ID: f"switch.{DEVICE_ID_PRIMARY.lower()}_fixed_temperature",
        **{
            drop_entity_id(i): f"switch.{DEVICE_ID_PRIMARY.lower()}_drop{i}"
            for i in range(1, 7)
        },
    }

    for entity_id, unique_id in expected_unique_ids.items():
        entry = ent_reg.async_get(entity_id)
        assert entry is not None, f"Missing entity {entity_id}"
        assert entry.domain == SWITCH_DOMAIN
        assert entry.unique_id == unique_id
        assert entry.device_id is not None
        device = dev_reg.async_get(entry.device_id)
        assert device is not None
        # Regression check (1.3): device name is boiler nickname, never "Sabbath mode".
        assert device.name == DEVICE_NICKNAME_PRIMARY

    for index, temp in enumerate(DEFAULT_SHOWER_TEMPERATURES, start=1):
        state = hass.states.get(drop_entity_id(index))
        assert state is not None
        expected_label = (
            f"1 Shower - {temp}°C"
            if index == 1
            else f"{index} Showers - {temp}°C"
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
    """ShabbatSwitch toggles Shabbat mode and gates water heater + drop switches."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(fake_dolphin_cloud.get_calls(API_ENDPOINTS["enable_shabbat"])) == 1
    assert hass.states.get(SHABBAT_ENTITY_ID).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(WATER_HEATER_ENTITY_ID).state == STATE_UNAVAILABLE  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(3)).state == STATE_UNAVAILABLE  # type: ignore[union-attr]

    # Failed disableShabbat keeps state ON and skips refresh.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["disable_shabbat"], (500, "err")
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
        blocking=True,
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].shabbat is True

    # Successful turn off restores water heater and drop switches.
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

    # Failed enableShabbat keeps state OFF.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["enable_shabbat"], (500, "err")
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: SHABBAT_ENTITY_ID},
        blocking=True,
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].shabbat is False


async def test_fixed_temperature_switch_turn_on_off_and_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """FixedTemperature toggles fixed temp mode and makes DropSwitches unavailable."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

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
    assert hass.states.get(drop_entity_id(3)).state == STATE_UNAVAILABLE  # type: ignore[union-attr]

    # Failed turnOffFixedTemperature leaves fixedTemperature=True.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_fixed_temperature"], (500, "err")
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
        blocking=True,
    )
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

    # Failed turnOnFixedTemperature leaves fixedTemperature=False.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["set_fixed_temperature"], (500, "err")
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: FIXED_TEMP_ENTITY_ID},
        blocking=True,
    )
    assert coordinator.data[DEVICE_ID_PRIMARY].fixedTemperature is False


async def test_drop_switch_turn_on_off_and_mutual_exclusion(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """DropSwitch turns boiler on to shower temp, locks peers, and resets on off."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

    # Current temp is 42°C; drop1 is 38°C (< 42) so turning it on is ignored.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(1)},
        blocking=True,
    )
    assert fake_dolphin_cloud.get_calls(API_ENDPOINTS["turn_on_manually"]) == []

    # Drop 3 is 50°C (>= 42); failed API call leaves _is_on False.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_on_manually"], (500, "err")
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]

    # Successful turn on of drop 3 -> peer drop switches become unavailable.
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
    assert hass.states.get(drop_entity_id(4)).state == STATE_UNAVAILABLE  # type: ignore[union-attr]

    # Failed turnOffManually leaves drop 3 ON.
    fake_dolphin_cloud.queue_response(
        API_ENDPOINTS["turn_off_manually"], (500, "err")
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    assert hass.states.get(drop_entity_id(3)).state == STATE_ON  # type: ignore[union-attr]

    # Turn off drop 3 -> calls turnOffManually and restores peer drop switches.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(drop_entity_id(4)).state == STATE_OFF  # type: ignore[union-attr]

    # If drop 3 is ON and cloud reports Power=OFF externally, is_on resets to False.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: drop_entity_id(3)},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(3)).state == STATE_ON  # type: ignore[union-attr]

    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Power="OFF")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(drop_entity_id(3)).state == STATE_OFF  # type: ignore[union-attr]


async def test_switch_missing_data_and_edge_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switch entities and async_setup_entry handle missing/empty coordinator data."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    drop = DropSwitch(
        hass=hass, coordinator=coordinator, index=1, device=DEVICE_ID_PRIMARY
    )
    shabbat = ShabbatSwitch(
        hass=hass, coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )
    fixed = FixedTemperature(
        hass=hass, coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )
    for entity in (drop, shabbat, fixed):
        monkeypatch.setattr(entity, "async_write_ha_state", lambda: None)
    monkeypatch.setattr(
        coordinator, "async_request_refresh", AsyncMock(return_value=None)
    )

    # FixedTemperature with targetTemperature=None -> early return.
    coordinator.data[DEVICE_ID_PRIMARY]._targetTemperature = None
    await fixed.async_turn_on()

    # DropSwitch with showerTemperature=None -> name has None, unavailable.
    coordinator.data[DEVICE_ID_PRIMARY].showerTemperature = None
    assert drop.name == "1 Shower - None°C"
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
    added: list[Any] = []
    await async_setup_entry(hass, init_integration, added.extend)
    assert added == []
