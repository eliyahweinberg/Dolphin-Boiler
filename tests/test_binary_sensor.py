"""Tests for the Dolphin binary_sensor platform (CloudConnectivity)."""

from __future__ import annotations

from homeassistant.components.binary_sensor.const import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
)
from homeassistant.components.binary_sensor.const import (
    BinarySensorDeviceClass,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.dolphin_boiler.binary_sensor import async_setup_entry
from custom_components.dolphin_boiler.const import (
    BINARY_SENSOR_CONNECTIVITY_SUFFIX,
    DOMAIN,
    MANUFACTURER,
)
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from tests.conftest import (
    FakeDolphinCloud,
    make_add_entities_collector,
    setup_platform_integration,
)
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
)

ENTITY_ID = "binary_sensor.master_boiler_cloud_connection"
UNIQUE_ID = (
    f"binary_sensor.{DEVICE_ID_PRIMARY.lower()}_{BINARY_SENSOR_CONNECTIVITY_SUFFIX}"
)


async def test_binary_sensor_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot all binary_sensor entities and states."""
    async with setup_platform_integration(
        hass, mock_config_entry, [Platform.BINARY_SENSOR]
    ):
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


async def test_connectivity_binary_sensor_registration(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """CloudConnectivity registers with expected metadata, DeviceInfo, and state."""
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.domain == BINARY_SENSOR_DOMAIN
    assert entry.unique_id == UNIQUE_ID
    assert entry.entity_category is EntityCategory.DIAGNOSTIC

    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
    assert isinstance(device, dr.DeviceEntry)
    assert device.name == DEVICE_NICKNAME_PRIMARY
    assert device.manufacturer == MANUFACTURER
    assert (DOMAIN, DEVICE_ID_PRIMARY) in device.identifiers

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY
    assert state.attributes["friendly_name"] in {
        "Cloud connection",
        f"{DEVICE_NICKNAME_PRIMARY} Cloud connection",
    }


async def test_connectivity_binary_sensor_tracks_outage_and_recovery(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """CloudConnectivity flips 'off' on outage and 'on' on recovery."""
    coordinator: UpdateCoordinator = init_integration.runtime_data

    assert hass.states.get(ENTITY_ID).state == STATE_ON  # type: ignore[union-attr]

    # Cloud outage -> entity stays available and reports 'off'.
    fake_dolphin_cloud.set_error(
        API_ENDPOINTS["get_main_screen_data"], (500, "err")
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.state != STATE_UNAVAILABLE

    # Cloud recovers -> entity flips back to 'on'.
    fake_dolphin_cloud.clear_error(API_ENDPOINTS["get_main_screen_data"])
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


async def test_connectivity_binary_sensor_empty_data_guard(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """async_setup_entry adds no entities when coordinator.data is empty."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    coordinator.data = {}
    added, add_entities = make_add_entities_collector()
    await async_setup_entry(hass, init_integration, add_entities)
    assert added == []
