"""Tests for the Dolphin sensor platform (PowerSensor)."""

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

from custom_components.dolphin.const import DOMAIN
from custom_components.dolphin.coordinator import UpdateCoordinator
from custom_components.dolphin.sensor import PowerSensor, async_setup_entry
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
)

ENTITY_ID = f"sensor.{DEVICE_ID_PRIMARY.lower()}_electric_current"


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
    """PowerSensor is omitted when isEnergyMeter returns '0'."""
    fake_dolphin_cloud.energy_meters[DEVICE_ID_PRIMARY] = "0"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    try:
        assert er.async_get(hass).async_get(ENTITY_ID) is None
        assert hass.states.get(ENTITY_ID) is None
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
