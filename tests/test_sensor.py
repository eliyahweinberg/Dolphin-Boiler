"""Tests for the Dolphin sensor platform."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    UnitOfElectricCurrent,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.dolphin_boiler.const import (
    DOMAIN,
    MANUFACTURER,
    SENSOR_AVAILABLE_SHOWERS_ICON,
    SENSOR_AVAILABLE_SHOWERS_SUFFIX,
    UNIT_SHOWERS,
)
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from custom_components.dolphin_boiler.sensor import (
    AvailableShowersSensor,
    EstimatedTimeSensor,
    PowerSensor,
    async_setup_entry,
)
from tests.conftest import (
    FakeDolphinCloud,
    make_add_entities_collector,
    setup_platform_integration,
)
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEFAULT_ESTIMATED_TARGET_TIME,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
    make_shower_temperatures,
)

ENTITY_ID = "sensor.master_boiler_electric_current"
ESTIMATED_TIME_ENTITY_ID = "sensor.master_boiler_estimated_target_time"
AVAILABLE_SHOWERS_ENTITY_ID = "sensor.master_boiler_available_showers"

ELECTRIC_CURRENT_UNIQUE_ID = f"sensor.{DEVICE_ID_PRIMARY.lower()}_electric_current"
ESTIMATED_TIME_UNIQUE_ID = (
    f"sensor.{DEVICE_ID_PRIMARY.lower()}_estimated_target_time"
)
AVAILABLE_SHOWERS_UNIQUE_ID = (
    f"sensor.{DEVICE_ID_PRIMARY.lower()}_{SENSOR_AVAILABLE_SHOWERS_SUFFIX}"
)


async def test_sensor_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot all sensor entities and states."""
    async with setup_platform_integration(
        hass, mock_config_entry, [Platform.SENSOR]
    ):
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


async def test_sensor_created_when_energy_meter_enabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """PowerSensor is created with valid domain, unique_id, and DeviceInfo."""
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.domain == SENSOR_DOMAIN
    assert entry.unique_id == ELECTRIC_CURRENT_UNIQUE_ID

    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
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
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """PowerSensor is omitted when isEnergyMeter == '0'; EstimatedTimeSensor stays."""
    fake_dolphin_cloud.energy_meters[DEVICE_ID_PRIMARY] = "0"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    try:
        assert entity_registry.async_get(ENTITY_ID) is None
        assert hass.states.get(ENTITY_ID) is None

        est_entry = entity_registry.async_get(ESTIMATED_TIME_ENTITY_ID)
        assert est_entry is not None
        assert est_entry.domain == SENSOR_DOMAIN
        assert est_entry.unique_id == ESTIMATED_TIME_UNIQUE_ID

        showers_entry = entity_registry.async_get(AVAILABLE_SHOWERS_ENTITY_ID)
        assert showers_entry is not None
        assert showers_entry.domain == SENSOR_DOMAIN
        assert showers_entry.unique_id == AVAILABLE_SHOWERS_UNIQUE_ID
    finally:
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


async def test_sensor_updates_value_and_handles_unavailability(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """PowerSensor tracks coordinator energy updates and handles unavailability."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Power="ON", Energy=12.75
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "12.75"

    # Missing/invalid energy reports unknown rather than 0.0.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Energy=None)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    # Real 0 energy reports 0.0.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Energy=0)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "0.0"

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
    coordinator: UpdateCoordinator = init_integration.runtime_data
    sensor = PowerSensor(coordinator=coordinator, device=DEVICE_ID_PRIMARY)

    none_data: Any = None
    coordinator.data = none_data
    assert sensor.available is False
    assert sensor.native_value is None

    coordinator.data = {}
    added, add_entities = make_add_entities_collector()
    await async_setup_entry(hass, init_integration, add_entities)
    assert added == []


async def test_estimated_time_sensor_registration_and_updates(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """EstimatedTimeSensor registers properly and tracks power, value, and failures."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    entry = entity_registry.async_get(ESTIMATED_TIME_ENTITY_ID)
    assert entry is not None
    assert entry.domain == SENSOR_DOMAIN
    assert entry.unique_id == ESTIMATED_TIME_UNIQUE_ID

    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
    assert isinstance(device, dr.DeviceEntry)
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
    coordinator: UpdateCoordinator = init_integration.runtime_data
    sensor = EstimatedTimeSensor(
        coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )

    none_data: Any = None
    coordinator.data = none_data
    assert sensor.available is False
    assert sensor.native_value is None

    coordinator.data = {}
    assert sensor.available is False
    assert sensor.native_value is None


async def test_available_showers_sensor_registration_and_initial_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """AvailableShowersSensor registers with expected metadata and initial state."""
    entry = entity_registry.async_get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert entry is not None
    assert entry.domain == SENSOR_DOMAIN
    assert entry.unique_id == AVAILABLE_SHOWERS_UNIQUE_ID

    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
    assert isinstance(device, dr.DeviceEntry)
    assert device.name == DEVICE_NICKNAME_PRIMARY
    assert device.manufacturer == MANUFACTURER
    assert (DOMAIN, DEVICE_ID_PRIMARY) in device.identifiers

    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == "1.7"
    assert state.attributes["unit_of_measurement"] == UNIT_SHOWERS
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT
    assert state.attributes["icon"] == SENSOR_AVAILABLE_SHOWERS_ICON
    assert state.attributes["friendly_name"] in {
        "Available showers",
        f"{DEVICE_NICKNAME_PRIMARY} Available showers",
    }


async def test_available_showers_sensor_live_updates(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """AvailableShowersSensor formats exact, fractional, boundary, and >6 values."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    cases: list[tuple[dict[str, Any], str]] = [
        ({"Temperature": 44}, "2"),
        ({"Temperature": 40}, "1.3"),
        ({"Temperature": 35}, "0.5"),
        ({"Temperature": 30}, "0"),
        ({"Temperature": 70}, "6"),
        (
            {
                "showerTemperature": make_shower_temperatures(
                    (38, 44, 50, 56, 62, 68, 72, 76)
                ),
                "Temperature": 72,
            },
            "7",
        ),
        ({"Temperature": 80}, "8"),
    ]

    for updates, expected_state in cases:
        fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, **updates)
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
        assert state is not None
        assert state.state == expected_state


async def test_available_showers_sensor_unavailability(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """AvailableShowersSensor becomes unavailable on invalid temp/table or failure."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    # Temperature None -> unavailable.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Temperature=None)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Temperature 0 -> unavailable.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Temperature=0)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Restore valid temperature, empty showerTemperature -> unavailable.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, Temperature=44, showerTemperature=[]
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Invalid showerTemperature entries -> unavailable.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, showerTemperature=[{"temp": "bad"}]
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Restore valid showerTemperature -> available again.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY, showerTemperature=make_shower_temperatures()
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == "2"

    # Coordinator refresh failure -> unavailable.
    fake_dolphin_cloud.set_error(
        API_ENDPOINTS["get_main_screen_data"], (500, "err")
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(AVAILABLE_SHOWERS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_available_showers_table_precomputed_and_cached(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Coordinator pre-computes portion tables and caches unchanged payloads."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    initial_table = coordinator.get_shower_portion_table(DEVICE_ID_PRIMARY)
    assert initial_table is not None

    # Poll with changed temp but unchanged showerTemperature -> same table object.
    fake_dolphin_cloud.set_device_state(DEVICE_ID_PRIMARY, Temperature=50)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.get_shower_portion_table(DEVICE_ID_PRIMARY) is initial_table

    # Poll with changed showerTemperature -> new table object is built.
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_PRIMARY,
        showerTemperature=make_shower_temperatures((36, 42, 48, 54, 60, 66)),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    updated_table = coordinator.get_shower_portion_table(DEVICE_ID_PRIMARY)
    assert updated_table is not None
    assert updated_table is not initial_table
    assert updated_table.calculate(48) == 3

    # Stale device keys removed from cache when no longer in devices.
    coordinator._sync_shower_portion_tables({})
    assert coordinator.get_shower_portion_table(DEVICE_ID_PRIMARY) is None


async def test_available_showers_sensor_missing_data_guards(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """AvailableShowersSensor handles None, empty, and failed coordinator states."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    sensor = AvailableShowersSensor(
        coordinator=coordinator, device=DEVICE_ID_PRIMARY
    )

    coordinator.last_update_success = False
    assert sensor.available is False
    assert sensor.native_value is None

    coordinator.last_update_success = True
    none_data: Any = None
    coordinator.data = none_data
    assert sensor.available is False
    assert sensor.native_value is None

    coordinator.data = {}
    assert sensor.available is False
    assert sensor.native_value is None
