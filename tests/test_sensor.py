"""Tests for the Dolphin sensor platform (PowerSensor and EstimatedTimeSensor)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import STATE_UNAVAILABLE, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin_boiler.const import DOMAIN, MANUFACTURER
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from custom_components.dolphin_boiler.sensor import (
    EstimatedTimeSensor,
    PowerSensor,
    async_setup_entry,
)
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEFAULT_ESTIMATED_TARGET_TIME,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
)

ENTITY_ID = f"sensor.{DEVICE_ID_PRIMARY.lower()}_electric_current"
ESTIMATED_TIME_ENTITY_ID = f"sensor.{DEVICE_ID_PRIMARY.lower()}_estimated_target_time"


async def test_sensor_created_when_energy_meter_enabled(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """PowerSensor is created with valid domain, unique_id, and DeviceInfo."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    entry = ent_reg.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.domain == SENSOR_DOMAIN
    assert entry.unique_id == f"sensor.{DEVICE_ID_PRIMARY.lower()}_electric_current"

    assert entry.device_id is not None
    device = dev_reg.async_get(entry.device_id)
    assert device is not None
    # Regression check (1.3): device name is boiler nickname, not "Electric current".
    assert device.name == DEVICE_NICKNAME_PRIMARY

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "0.0"
    assert state.attributes["unit_of_measurement"] == UnitOfElectricCurrent.AMPERE
    assert state.attributes["device_class"] == SensorDeviceClass.CURRENT
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT
    assert state.attributes["icon"] == "mdi:lightning-bolt"
    assert state.attributes["friendly_name"] in {
        "Electric current",
        f"{DEVICE_NICKNAME_PRIMARY} Electric current",
    }


async def test_sensor_not_created_when_not_energy_meter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """PowerSensor is omitted when isEnergyMeter == '0'; EstimatedTimeSensor stays."""
    fake_dolphin_cloud.energy_meters[DEVICE_ID_PRIMARY] = "0"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    try:
        ent_reg = er.async_get(hass)
        assert ent_reg.async_get(ENTITY_ID) is None
        assert hass.states.get(ENTITY_ID) is None

        est_entry = ent_reg.async_get(ESTIMATED_TIME_ENTITY_ID)
        assert est_entry is not None
        assert est_entry.domain == SENSOR_DOMAIN
        assert est_entry.unique_id == ESTIMATED_TIME_ENTITY_ID
    finally:
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


async def test_sensor_updates_value_and_handles_unavailability(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """PowerSensor tracks coordinator energy updates and handles unavailability."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", Energy=12.75
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "12.75"

    # Coordinator failure marks sensor unavailable.
    fake_dolphin_cloud.set_error(
        API_ENDPOINTS["get_main_screen_data"], (500, "err")
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_sensor_empty_data_and_missing_device_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """async_setup_entry and PowerSensor handle empty/missing coordinator data."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    sensor = PowerSensor(
        hass=hass, coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )

    none_data: Any = None
    coordinator.data = none_data
    assert sensor.available is False
    assert sensor.native_value is None

    coordinator.data = {}
    added: list[Any] = []
    await async_setup_entry(hass, init_integration, added.extend)
    assert added == []


async def test_estimated_time_sensor_registration_and_updates(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """EstimatedTimeSensor registers properly and tracks power, value, and failures."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]

    entry = ent_reg.async_get(ESTIMATED_TIME_ENTITY_ID)
    assert entry is not None
    assert entry.domain == SENSOR_DOMAIN
    assert entry.unique_id == ESTIMATED_TIME_ENTITY_ID

    assert entry.device_id is not None
    device = dev_reg.async_get(entry.device_id)
    assert device is not None
    assert device.name == DEVICE_NICKNAME_PRIMARY
    assert device.manufacturer == MANUFACTURER
    assert (DOMAIN, DEVICE_ID_PRIMARY) in device.identifiers

    # Initially off -> unavailable.
    state = hass.states.get(ESTIMATED_TIME_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes["icon"] == "mdi:timer-sand"
    assert state.attributes["friendly_name"] in {
        "Estimated target time",
        f"{DEVICE_NICKNAME_PRIMARY} Estimated target time",
    }

    # Power OFF with estimatedTargetTime present -> still unavailable.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY,
        Power="OFF",
        estimatedTargetTime=DEFAULT_ESTIMATED_TARGET_TIME,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ESTIMATED_TIME_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Power ON with estimatedTargetTime=None -> still unavailable.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", estimatedTargetTime=None
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ESTIMATED_TIME_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Power ON with estimatedTargetTime set -> available with native_value.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", estimatedTargetTime=DEFAULT_ESTIMATED_TARGET_TIME
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ESTIMATED_TIME_ENTITY_ID)
    assert state is not None
    assert state.state == DEFAULT_ESTIMATED_TARGET_TIME

    # Value updates cleanly.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", estimatedTargetTime="15:05"
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ESTIMATED_TIME_ENTITY_ID)
    assert state is not None
    assert state.state == "15:05"

    # Coordinator failure -> STATE_UNAVAILABLE.
    fake_dolphin_cloud.set_error(
        API_ENDPOINTS["get_main_screen_data"], (500, "err")
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ESTIMATED_TIME_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_estimated_time_sensor_missing_data_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """EstimatedTimeSensor handles None and missing-device coordinator data."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][init_integration.entry_id]
    sensor = EstimatedTimeSensor(
        hass=hass, coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )

    none_data: Any = None
    coordinator.data = none_data
    assert sensor.available is False
    assert sensor.native_value is None

    coordinator.data = {}
    assert sensor.available is False
    assert sensor.native_value is None
