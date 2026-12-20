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

from custom_components.dolphin_boiler.binary_sensor import (
    DolphinCloudConnectivity,
    async_setup_entry,
)
from custom_components.dolphin_boiler.const import (
    BINARY_SENSOR_CONNECTIVITY_SUFFIX,
    BINARY_SENSOR_HA_CLOUD_CONNECTIVITY_SUFFIX,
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
    DEVICE_ID_SECONDARY,
    DEVICE_NICKNAME_PRIMARY,
    make_main_screen_data,
    make_multi_devices_payload,
)

ENTITY_ID = "binary_sensor.master_boiler_cloud_connection"
UNIQUE_ID = (
    f"binary_sensor.{DEVICE_ID_PRIMARY.lower()}_{BINARY_SENSOR_CONNECTIVITY_SUFFIX}"
)


def _ha_cloud_unique_id(entry: MockConfigEntry) -> str:
    return (
        f"binary_sensor.{entry.entry_id}_"
        f"{BINARY_SENSOR_HA_CLOUD_CONNECTIVITY_SUFFIX}"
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
    """Per-boiler and hub connectivity sensors register with linked DeviceInfo."""
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.domain == BINARY_SENSOR_DOMAIN
    assert entry.unique_id == UNIQUE_ID
    assert entry.entity_category is EntityCategory.DIAGNOSTIC

    ha_entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, _ha_cloud_unique_id(init_integration)
    )
    assert ha_entity_id is not None
    ha_entry = entity_registry.async_get(ha_entity_id)
    assert ha_entry is not None
    assert ha_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert ha_entry.device_id is not None
    hub_device = device_registry.async_get(ha_entry.device_id)
    assert isinstance(hub_device, dr.DeviceEntry)
    assert hub_device.entry_type is dr.DeviceEntryType.SERVICE
    assert hub_device.manufacturer == MANUFACTURER
    assert (DOMAIN, init_integration.entry_id) in hub_device.identifiers

    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
    assert isinstance(device, dr.DeviceEntry)
    assert device.name == DEVICE_NICKNAME_PRIMARY
    assert device.manufacturer == MANUFACTURER
    assert (DOMAIN, DEVICE_ID_PRIMARY) in device.identifiers
    assert device.via_device_id == hub_device.id

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY
    assert state.attributes["friendly_name"] in {
        "Cloud connection",
        f"{DEVICE_NICKNAME_PRIMARY} Cloud connection",
    }

    ha_state = hass.states.get(ha_entity_id)
    assert ha_state is not None
    assert ha_state.state == STATE_ON
    assert ha_state.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY


async def test_connectivity_binary_sensor_tracks_outage_and_recovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Both hub and per-boiler sensors flip 'off' on outage and 'on' on recovery."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    ha_entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, _ha_cloud_unique_id(init_integration)
    )
    assert ha_entity_id is not None

    assert hass.states.get(ENTITY_ID).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(ha_entity_id).state == STATE_ON  # type: ignore[union-attr]

    # Cloud outage -> both stay available and report 'off'.
    fake_dolphin_cloud.set_error(
        API_ENDPOINTS["get_main_screen_data"], (500, "err")
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    ha_state = hass.states.get(ha_entity_id)
    assert state is not None and ha_state is not None
    assert state.state == STATE_OFF
    assert state.state != STATE_UNAVAILABLE
    assert ha_state.state == STATE_OFF
    assert ha_state.state != STATE_UNAVAILABLE

    # Cloud recovers -> both flip back to 'on'.
    fake_dolphin_cloud.clear_error(API_ENDPOINTS["get_main_screen_data"])
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    ha_state = hass.states.get(ha_entity_id)
    assert state is not None and ha_state is not None
    assert state.state == STATE_ON
    assert ha_state.state == STATE_ON


async def test_connectivity_binary_sensor_single_boiler_offline(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Single offline boiler flips its own sensor off while hub stays on."""
    fake_dolphin_cloud.devices = make_multi_devices_payload()
    fake_dolphin_cloud.set_device_state(
        DEVICE_ID_SECONDARY, **make_main_screen_data()
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ha_entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, _ha_cloud_unique_id(mock_config_entry)
    )
    assert ha_entity_id is not None

    del fake_dolphin_cloud.device_states[DEVICE_ID_SECONDARY]
    coordinator: UpdateCoordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(ha_entity_id).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(ENTITY_ID).state == STATE_ON  # type: ignore[union-attr]
    assert (
        hass.states.get("binary_sensor.guest_boiler_cloud_connection").state  # type: ignore[union-attr]
        == STATE_OFF
    )

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_connectivity_binary_sensor_empty_data_guard(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """async_setup_entry still adds hub DolphinCloudConnectivity when data is empty."""
    coordinator: UpdateCoordinator = init_integration.runtime_data
    coordinator.data = {}
    added, add_entities = make_add_entities_collector()
    await async_setup_entry(hass, init_integration, add_entities)
    assert len(added) == 1
    assert isinstance(added[0], DolphinCloudConnectivity)
