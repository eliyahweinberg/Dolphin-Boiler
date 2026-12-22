"""Tests for Dolphin schedule services (set, edit, and delete schedule)."""

from __future__ import annotations

import json
from datetime import time as dt_time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
import yaml
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service as ha_service
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin_boiler.API.dolphin_native import (
    ENDPOINT_DELETE_FIXED_TIMER,
    ENDPOINT_DELETE_TIMER,
    ENDPOINT_EDIT_FIXED_TIMER,
    ENDPOINT_EDIT_TIMER,
    ENDPOINT_GET_FIXED_TIMERS,
    ENDPOINT_GET_SETTINGS,
    ENDPOINT_GET_TIMERS,
    ENDPOINT_LOGIN,
    ENDPOINT_SET_FIXED_TIMER,
    ENDPOINT_SET_TIMER,
)
from custom_components.dolphin_boiler.const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TARGET_TIME_ONLY,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    CONF_ENABLE_NATIVE_API,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
    MAX_TEMP,
    MAX_TRIGGER_THRESHOLD,
    MIN_TEMP,
    MIN_TRIGGER_THRESHOLD,
    SCHEDULE_UNIQUE_ID_MARKER,
    SERVICE_DELETE_FIXED_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_EDIT_FIXED_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_SET_FIXED_SCHEDULE,
    SERVICE_SET_SCHEDULE,
)
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    DEVICE_ID_PRIMARY,
    DEVICE_ID_SECONDARY,
    DEVICE_NICKNAME_PRIMARY,
    DEVICE_NICKNAME_SECONDARY,
    HTML_ERROR_BODY,
    TEST_PASSWORD,
    TEST_USERNAME,
    make_devices_payload,
    make_multi_devices_payload,
)


def _login_ok(token: str = "native-token") -> tuple[int, str]:
    return (200, json.dumps({"sessionToken": token}))


def _done_ok() -> tuple[int, str]:
    return (200, json.dumps({"Success": "done"}))


def _timer_dict(
    timer_id: str = "101",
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


def _fixed_timer_dict(
    timer_id: str = "201",
    *,
    is_active: str = "1",
    begin_time: str = "07:00",
    end_time: str = "09:00",
    day: str = "Sun,Tue",
    is_once: str = "0",
    is_target_on_start: str = "1",
    trigger_threshold: str = "5",
    temperature: str = "50",
    label: str = "Morning",
    is_temperature_reduction: str = "0",
    max_showers: str = "0",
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
        "isTemperatureReduction": is_temperature_reduction,
        "maxShowers": max_showers,
    }


_ALL_SCHEDULE_SERVICES = (
    SERVICE_SET_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_SET_FIXED_SCHEDULE,
    SERVICE_EDIT_FIXED_SCHEDULE,
    SERVICE_DELETE_FIXED_SCHEDULE,
)


async def _setup_entry(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    *,
    entry_id: str = "dolphin_services_entry",
    username: str = TEST_USERNAME,
    enable_native_api: bool = True,
    timers: list[dict[str, Any]] | None = None,
    fixed_mode: bool = False,
    fixed_timers: list[dict[str, Any]] | None = None,
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=username,
        unique_id=username.lower(),
        data={CONF_USERNAME: username, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: enable_native_api},
        entry_id=entry_id,
    )
    entry.add_to_hass(hass)
    if enable_native_api:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_SETTINGS,
            (
                200,
                json.dumps(
                    {"isFixedTemperatureEnabled": "1" if fixed_mode else "0"}
                ),
            ),
        )
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_timer_dict()] if timers is None else timers)),
        )
        if fixed_timers is not None:
            fake_dolphin_cloud.set_error(
                ENDPOINT_GET_FIXED_TIMERS, (200, json.dumps(fixed_timers))
            )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_services_registered_described_and_remain_after_last_unload(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Register services, expose YAML descriptions, and validate after unload."""
    fake_dolphin_cloud.valid_credentials["user1@example.com"] = TEST_PASSWORD
    fake_dolphin_cloud.valid_credentials["user2@example.com"] = TEST_PASSWORD
    entry1 = await _setup_entry(
        hass, fake_dolphin_cloud, entry_id="entry_1", username="user1@example.com"
    )
    entry2 = await _setup_entry(
        hass, fake_dolphin_cloud, entry_id="entry_2", username="user2@example.com"
    )

    for svc in _ALL_SCHEDULE_SERVICES:
        assert hass.services.has_service(DOMAIN, svc)

    descriptions = await ha_service.async_get_all_descriptions(hass)
    assert DOMAIN in descriptions
    assert set(descriptions[DOMAIN]) >= set(_ALL_SCHEDULE_SERVICES)

    # Unloading first entry preserves domain services while second entry remains.
    assert await hass.config_entries.async_unload(entry1.entry_id)
    await hass.async_block_till_done()
    assert not hasattr(entry1, "runtime_data")
    for svc in _ALL_SCHEDULE_SERVICES:
        assert hass.services.has_service(DOMAIN, svc)

    # Unloading last entry keeps domain services registered; calling them raises
    # ServiceValidationError when no loaded entries remain.
    assert await hass.config_entries.async_unload(entry2.entry_id)
    await hass.async_block_till_done()
    assert not hasattr(entry2, "runtime_data")
    for svc in _ALL_SCHEDULE_SERVICES:
        assert hass.services.has_service(DOMAIN, svc)

    with pytest.raises(ServiceValidationError, match="No Dolphin devices"):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
            blocking=True,
        )


async def test_set_timer_recurring_once_and_refreshes_entities(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    entity_registry: er.EntityRegistry,
) -> None:
    """set_timer validates payload, calls native API, refreshes, and adds entity."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[])
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [_timer_dict("201", time="07:30:00", day="Sun,Tue", quantity="55")]
                ),
            ),
        )

        # Recurring schedule with duplicate day deduplication and omitted device_name.
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {
                ATTR_TIME: "07:30",
                ATTR_DAYS: ["Sun", "Sun", "Tue"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 55,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

        calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)
        assert len(calls) == 1
        assert calls[0].data is not None
        assert calls[0].data["deviceName"] == DEVICE_ID_PRIMARY
        assert calls[0].data["time"] == "07:30:00"
        assert calls[0].data["day"] == "Sun,Tue"
        assert calls[0].data["isOnce"] == "0"
        assert calls[0].data["quantity"] == "55"
        entity_201 = entity_registry.async_get_entity_id(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}201",
        )
        assert entity_201 is not None
        assert hass.states.get(entity_201) is not None

        # One-time schedule with HH:MM:SS and boundary quantity=MAX_TEMP.
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_dict(
                            "201", time="07:30:00", day="Sun,Tue", quantity="55"
                        ),
                        _timer_dict(
                            "202",
                            time="23:59:59",
                            day="",
                            quantity=str(MAX_TEMP),
                            label="Once",
                        ),
                    ]
                ),
            ),
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {
                ATTR_DEVICE_NAME: DEVICE_ID_PRIMARY,
                ATTR_TIME: "23:59:59",
                ATTR_IS_ONCE: True,
                ATTR_QUANTITY: MAX_TEMP,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

        assert "202" in coordinator.data[DEVICE_ID_PRIMARY].timers
        entity_202 = entity_registry.async_get_entity_id(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}202",
        )
        assert entity_202 is not None
        assert hass.states.get(entity_202) is not None

        calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)
        assert len(calls) == 2
        assert calls[1].data is not None
        assert calls[1].data["day"] == ""
        assert calls[1].data["isOnce"] == "1"
        assert calls[1].data["time"] == "23:59:59"
        assert calls[1].data["quantity"] == str(MAX_TEMP)
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_edit_and_delete_timer_services(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    entity_registry: er.EntityRegistry,
) -> None:
    """edit_timer and delete_timer invoke native API endpoints and refresh."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        entity_101 = entity_registry.async_get_entity_id(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
        )
        assert entity_101 is not None
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _timer_dict(
                            "101",
                            time="20:15:00",
                            day="Mon,Wed",
                            quantity="60",
                            label="Night",
                        )
                    ]
                ),
            ),
        )

        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: 101,
                ATTR_TIME: "20:15",
                ATTR_DAYS: ["Mon", "Wed"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 60,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)
        assert len(edit_calls) == 1
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["ID"] == "101"
        assert edit_calls[0].data["deviceName"] == DEVICE_ID_PRIMARY
        assert edit_calls[0].data["time"] == "20:15:00"
        assert edit_calls[0].data["day"] == "Mon,Wed"
        assert edit_calls[0].data["isOnce"] == "0"
        assert edit_calls[0].data["quantity"] == "60"

        # Delete schedule removes it after immediate refresh.
        fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (200, json.dumps([])))
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DELETE_SCHEDULE,
            {ATTR_SCHEDULE_ID: "101"},
            blocking=True,
        )
        await hass.async_block_till_done()

        assert coordinator.data[DEVICE_ID_PRIMARY].timers == {}

        delete_calls = fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_TIMER)
        assert len(delete_calls) == 1
        assert delete_calls[0].data is not None
        assert delete_calls[0].data["ID"] == "101"
        assert (
            entity_registry.async_get_entity_id(
                Platform.SWITCH,
                DOMAIN,
                f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101",
            )
            is None
        )
        assert hass.states.get(entity_101) is None
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_services_raise_when_native_api_disabled(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """All timer services raise ServiceValidationError when native API is disabled."""
    for service_name, payload in (
        (
            SERVICE_SET_SCHEDULE,
            {ATTR_TIME: "07:00", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        ),
        (
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "101",
                ATTR_TIME: "07:00",
                ATTR_DAYS: ["Sun"],
                ATTR_QUANTITY: 40,
            },
        ),
        (SERVICE_DELETE_SCHEDULE, {ATTR_SCHEDULE_ID: "101"}),
        (
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "09:00",
                ATTR_DAYS: ["Sun"],
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
            },
        ),
        (
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "09:00",
                ATTR_DAYS: ["Sun"],
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
            },
        ),
        (SERVICE_DELETE_FIXED_SCHEDULE, {ATTR_SCHEDULE_ID: "201"}),
    ):
        with pytest.raises(
            ServiceValidationError,
            match="Native API is not enabled for this Dolphin device",
        ):
            await hass.services.async_call(
                DOMAIN, service_name, payload, blocking=True
            )


async def test_multi_device_and_missing_device_resolution(
    hass: HomeAssistant,
) -> None:
    """Multi-device requires device_name; unknown/zero devices raise errors."""
    cloud = FakeDolphinCloud(devices=make_multi_devices_payload())

    with patch.object(aiohttp.ClientSession, "request", new=cloud.request_context):
        entry = await _setup_entry(hass, cloud, timers=[])
        try:
            coordinator: UpdateCoordinator = entry.runtime_data

            # Multiple devices without device_name -> error.
            with pytest.raises(ServiceValidationError, match="Multiple Dolphin"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_SET_SCHEDULE,
                    {ATTR_TIME: "08:00", ATTR_IS_ONCE: True, ATTR_QUANTITY: 30},
                    blocking=True,
                )

            # Unknown or invalid device_name -> error.
            for bad_device in ("UNKNOWN_BOILER", "", 123):
                with pytest.raises(ServiceValidationError):
                    await hass.services.async_call(
                        DOMAIN,
                        SERVICE_DELETE_SCHEDULE,
                        {ATTR_SCHEDULE_ID: "101", ATTR_DEVICE_NAME: bad_device},
                        blocking=True,
                    )

            # Explicit secondary device succeeds.
            cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_SCHEDULE,
                {
                    ATTR_DEVICE_NAME: DEVICE_ID_SECONDARY,
                    ATTR_TIME: "08:00",
                    ATTR_IS_ONCE: True,
                    ATTR_QUANTITY: 35,
                },
                blocking=True,
            )
            calls = cloud.get_calls(ENDPOINT_SET_TIMER)
            assert len(calls) == 1
            assert calls[0].data is not None
            assert calls[0].data["deviceName"] == DEVICE_ID_SECONDARY

            # Zero devices available -> error.
            coordinator.data = {}
            with pytest.raises(ServiceValidationError, match="No Dolphin devices"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_DELETE_SCHEDULE,
                    {ATTR_SCHEDULE_ID: "101"},
                    blocking=True,
                )
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


async def test_multi_coordinator_cross_entry_resolution(
    hass: HomeAssistant,
) -> None:
    """Service resolution spans multiple config entries and checks target native_api."""
    cloud = FakeDolphinCloud(
        devices=make_devices_payload(
            [{"deviceName": DEVICE_ID_PRIMARY, "nickname": DEVICE_NICKNAME_PRIMARY}]
        )
    )

    with patch.object(aiohttp.ClientSession, "request", new=cloud.request_context):
        entry_no_native = await _setup_entry(
            hass,
            cloud,
            entry_id="entry_no_native",
            username=TEST_USERNAME,
            enable_native_api=False,
        )
        cloud.valid_credentials["second@example.com"] = TEST_PASSWORD
        cloud.devices = make_devices_payload(
            [
                {
                    "deviceName": DEVICE_ID_SECONDARY,
                    "nickname": DEVICE_NICKNAME_SECONDARY,
                }
            ]
        )
        cloud.set_device_state(DEVICE_ID_SECONDARY)
        entry_native = await _setup_entry(
            hass,
            cloud,
            entry_id="entry_native",
            username="second@example.com",
            enable_native_api=True,
            timers=[_timer_dict("101")],
        )
        try:
            # Targeting device on entry without native API raises exact error.
            with pytest.raises(
                ServiceValidationError,
                match="Native API is not enabled for this Dolphin device",
            ):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_DELETE_SCHEDULE,
                    {ATTR_SCHEDULE_ID: "101", ATTR_DEVICE_NAME: DEVICE_ID_PRIMARY},
                    blocking=True,
                )

            # Targeting device on native-enabled entry succeeds.
            cloud.set_error(ENDPOINT_DELETE_TIMER, _done_ok())
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_SCHEDULE,
                {ATTR_SCHEDULE_ID: "101", ATTR_DEVICE_NAME: DEVICE_ID_SECONDARY},
                blocking=True,
            )
            assert len(cloud.get_calls(ENDPOINT_DELETE_TIMER)) == 1
        finally:
            await hass.config_entries.async_unload(entry_native.entry_id)
            await hass.config_entries.async_unload(entry_no_native.entry_id)
            await hass.async_block_till_done()


@pytest.mark.parametrize(
    "bad_payload",
    [
        # Invalid time formats
        {ATTR_TIME: "7:5", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "007:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "24:00", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "12:60", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "12:00:60", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "12:00:0", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "not-a-time", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_TIME: 1230, ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        {ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
        # Invalid days
        {ATTR_TIME: "07:30", ATTR_DAYS: 123, ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_DAYS: "Sun,Monday", ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_DAYS: None, ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_DAYS: None, ATTR_IS_ONCE: False, ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_DAYS: "", ATTR_IS_ONCE: False, ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Monday"], ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_DAYS: [1], ATTR_QUANTITY: 40},
        # Invalid is_once / empty days + is_once=False
        {
            ATTR_TIME: "07:30",
            ATTR_DAYS: ["Sun"],
            ATTR_IS_ONCE: "yes",
            ATTR_QUANTITY: 40,
        },
        {ATTR_TIME: "07:30", ATTR_DAYS: [], ATTR_IS_ONCE: False, ATTR_QUANTITY: 40},
        {ATTR_TIME: "07:30", ATTR_QUANTITY: 40},
        # Invalid quantity
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"]},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: True},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: False},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 45.5},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 0.0},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: float(MAX_TEMP + 1)},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: float("nan")},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: float("inf")},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: "45"},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 0},
        {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: MAX_TEMP + 1},
    ],
)
async def test_set_and_edit_timer_validation_errors(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    bad_payload: dict[str, Any],
) -> None:
    """Invalid parameters raise ServiceValidationError without calling native API."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN, SERVICE_SET_SCHEDULE, bad_payload, blocking=True
            )
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_EDIT_SCHEDULE,
                {ATTR_SCHEDULE_ID: "101", **bad_payload},
                blocking=True,
            )
        assert fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER) == []
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_empty_days_without_is_once_error_message(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Missing days with is_once=False raises the specific validation message."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[])
    try:
        with pytest.raises(
            ServiceValidationError,
            match="Specify at least one day or set is_once to true",
        ):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_SCHEDULE,
                {
                    ATTR_TIME: "07:30",
                    ATTR_DAYS: [],
                    ATTR_IS_ONCE: False,
                    ATTR_QUANTITY: 40,
                },
                blocking=True,
            )
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize("bad_timer_id", [None, "", "   ", True, ["101"], 1.5])
async def test_edit_and_delete_timer_invalid_timer_id(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    bad_timer_id: Any,
) -> None:
    """Invalid or empty timer_id raises ServiceValidationError."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[])
    try:
        edit_data: dict[str, Any] = {
            ATTR_TIME: "07:30",
            ATTR_DAYS: ["Sun"],
            ATTR_QUANTITY: 40,
        }
        delete_data: dict[str, Any] = {}
        if bad_timer_id is not None:
            edit_data[ATTR_SCHEDULE_ID] = bad_timer_id
            delete_data[ATTR_SCHEDULE_ID] = bad_timer_id

        with pytest.raises(ServiceValidationError, match="schedule_id must"):
            await hass.services.async_call(
                DOMAIN, SERVICE_EDIT_SCHEDULE, edit_data, blocking=True
            )
        with pytest.raises(ServiceValidationError, match="schedule_id must"):
            await hass.services.async_call(
                DOMAIN, SERVICE_DELETE_SCHEDULE, delete_data, blocking=True
            )
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_api_failures_raise_home_assistant_error(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """API returning False raises HomeAssistantError and skips coordinator refresh."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, (500, HTML_ERROR_BODY))
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, (500, HTML_ERROR_BODY))
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_TIMER, (500, HTML_ERROR_BODY))

        with pytest.raises(HomeAssistantError, match="Failed to set schedule"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_SCHEDULE,
                {ATTR_TIME: "07:30", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 40},
                blocking=True,
            )
        with pytest.raises(HomeAssistantError, match="Failed to edit schedule"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_EDIT_SCHEDULE,
                {
                    ATTR_SCHEDULE_ID: "101",
                    ATTR_TIME: "07:30",
                    ATTR_DAYS: ["Sun"],
                    ATTR_QUANTITY: 40,
                },
                blocking=True,
            )
        with pytest.raises(HomeAssistantError, match="Failed to delete schedule"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_SCHEDULE,
                {ATTR_SCHEDULE_ID: "101"},
                blocking=True,
            )

        assert fake_dolphin_cloud.get_calls(ENDPOINT_GET_TIMERS) == []
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_set_and_edit_timer_flexible_inputs(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Accept whole floats, null days/is_once, CSV/CI days, dt_time, 1-digit hour."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, _done_ok())

        # Whole-number float quantity, 1-digit hour time, CSV + case-insensitive days,
        # and is_once: None -> False.
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {
                ATTR_TIME: "7:30",
                ATTR_DAYS: "sun, mon, SUN",
                ATTR_IS_ONCE: None,
                ATTR_QUANTITY: 55.0,
            },
            blocking=True,
        )
        # datetime.time, days: None with is_once: True, whole-number float shower count.
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {
                ATTR_TIME: dt_time(7, 30, 5),
                ATTR_DAYS: None,
                ATTR_IS_ONCE: True,
                ATTR_QUANTITY: 3.0,
            },
            blocking=True,
        )
        # edit_schedule with 1-digit hour + seconds, case-insensitive list days,
        # and datetime.time without seconds.
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "101",
                ATTR_TIME: "7:30:05",
                ATTR_DAYS: ["tue", "WED", "Tue"],
                ATTR_IS_ONCE: None,
                ATTR_QUANTITY: 60.0,
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "101",
                ATTR_TIME: dt_time(8, 5),
                ATTR_DAYS: "fri",
                ATTR_QUANTITY: 45,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

        set_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)
        assert len(set_calls) == 2
        assert set_calls[0].data is not None
        assert set_calls[0].data["time"] == "07:30:00"
        assert set_calls[0].data["day"] == "Sun,Mon"
        assert set_calls[0].data["isOnce"] == "0"
        assert set_calls[0].data["quantity"] == "55"

        assert set_calls[1].data is not None
        assert set_calls[1].data["time"] == "07:30:05"
        assert set_calls[1].data["day"] == ""
        assert set_calls[1].data["isOnce"] == "1"
        assert set_calls[1].data["quantity"] == "3"

        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)
        assert len(edit_calls) == 2
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["time"] == "07:30:05"
        assert edit_calls[0].data["day"] == "Tue,Wed"
        assert edit_calls[0].data["isOnce"] == "0"
        assert edit_calls[0].data["quantity"] == "60"

        assert edit_calls[1].data is not None
        assert edit_calls[1].data["time"] == "08:05:00"
        assert edit_calls[1].data["day"] == "Fri"
        assert edit_calls[1].data["isOnce"] == "0"
        assert edit_calls[1].data["quantity"] == "45"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_edit_and_delete_timer_ownership_validation(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """edit_timer and delete_timer enforce timer_id ownership when timers are synced."""
    # Case 1: Synced device rejects unknown timer_id without calling API.
    synced_entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_ownership_synced",
        timers=[_timer_dict("101")],
    )
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_TIMER, _done_ok())

        with pytest.raises(
            ServiceValidationError,
            match=f"Schedule 999 not found for device {DEVICE_ID_PRIMARY}",
        ):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_EDIT_SCHEDULE,
                {
                    ATTR_SCHEDULE_ID: "999",
                    ATTR_TIME: "07:30",
                    ATTR_DAYS: ["Sun"],
                    ATTR_QUANTITY: 45,
                },
                blocking=True,
            )

        with pytest.raises(
            ServiceValidationError,
            match=f"Schedule 999 not found for device {DEVICE_ID_PRIMARY}",
        ):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_SCHEDULE,
                {ATTR_SCHEDULE_ID: "999"},
                blocking=True,
            )

        assert fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_TIMER) == []
    finally:
        await hass.config_entries.async_unload(synced_entry.entry_id)
        await hass.async_block_till_done()

    # Case 2: Unsynced device (get_timers failed on startup) allows API call through.
    unsynced_entry = MockConfigEntry(
        domain=DOMAIN,
        title="unsynced_svc@example.com",
        unique_id="unsynced_svc@example.com",
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: True},
        entry_id="entry_ownership_unsynced",
    )
    unsynced_entry.add_to_hass(hass)
    fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
    fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (500, HTML_ERROR_BODY))
    assert await hass.config_entries.async_setup(unsynced_entry.entry_id)
    await hass.async_block_till_done()
    try:
        coordinator: UpdateCoordinator = unsynced_entry.runtime_data
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "999",
                ATTR_TIME: "07:30",
                ATTR_DAYS: ["Sun"],
                ATTR_QUANTITY: 45,
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DELETE_SCHEDULE,
            {ATTR_SCHEDULE_ID: "999"},
            blocking=True,
        )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_TIMER)) == 1
    finally:
        await hass.config_entries.async_unload(unsynced_entry.entry_id)
        await hass.async_block_till_done()


def test_services_yaml_and_translations_quantity_metadata() -> None:
    """services.yaml, strings.json, and translations/en.json match for quantity."""
    component_dir = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    services_yaml = yaml.safe_load((component_dir / "services.yaml").read_text())
    strings_json = json.loads((component_dir / "strings.json").read_text())
    en_json = json.loads((component_dir / "translations" / "en.json").read_text())

    for svc in (SERVICE_SET_SCHEDULE, SERVICE_EDIT_SCHEDULE):
        yaml_qty = services_yaml[svc]["fields"]["quantity"]
        strings_qty = strings_json["services"][svc]["fields"]["quantity"]
        en_qty = en_json["services"][svc]["fields"]["quantity"]

        assert "unit_of_measurement" not in yaml_qty["selector"]["number"]
        assert yaml_qty["name"] == strings_qty["name"] == en_qty["name"]
        assert (
            yaml_qty["description"]
            == strings_qty["description"]
            == en_qty["description"]
        )
        assert "1–6" in yaml_qty["description"]
        assert "37–71°C" in yaml_qty["description"]

    for svc in (SERVICE_SET_FIXED_SCHEDULE, SERVICE_EDIT_FIXED_SCHEDULE):
        yaml_fields = services_yaml[svc]["fields"]
        strings_fields = strings_json["services"][svc]["fields"]
        en_fields = en_json["services"][svc]["fields"]

        assert yaml_fields["temperature"]["selector"]["number"]["min"] == MIN_TEMP
        assert yaml_fields["temperature"]["selector"]["number"]["max"] == MAX_TEMP
        assert (
            yaml_fields["trigger_threshold"]["selector"]["number"]["min"]
            == MIN_TRIGGER_THRESHOLD
        )
        assert (
            yaml_fields["trigger_threshold"]["selector"]["number"]["max"]
            == MAX_TRIGGER_THRESHOLD
        )
        assert (
            yaml_fields[ATTR_PREHEAT_FOR_START_TIME]["name"]
            == "Preheat for start time"
        )
        assert (
            "Preheat for start time"
            in yaml_fields["target_time_only"]["description"]
        )
        for field_name in yaml_fields:
            assert (
                yaml_fields[field_name]["name"]
                == strings_fields[field_name]["name"]
                == en_fields[field_name]["name"]
            )
            assert (
                yaml_fields[field_name]["description"]
                == strings_fields[field_name]["description"]
                == en_fields[field_name]["description"]
            )

    yaml_del = services_yaml[SERVICE_DELETE_FIXED_SCHEDULE]["fields"]
    strings_del = strings_json["services"][SERVICE_DELETE_FIXED_SCHEDULE]["fields"]
    en_del = en_json["services"][SERVICE_DELETE_FIXED_SCHEDULE]["fields"]
    for field_name in yaml_del:
        assert (
            yaml_del[field_name]["name"]
            == strings_del[field_name]["name"]
            == en_del[field_name]["name"]
        )
        assert (
            yaml_del[field_name]["description"]
            == strings_del[field_name]["description"]
            == en_del[field_name]["description"]
        )


async def test_fixed_schedule_services_end_to_end(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    entity_registry: er.EntityRegistry,
) -> None:
    """set/edit/delete_fixed_schedule work with target_time_only and dt_time."""
    entry = await _setup_entry(
        hass, fake_dolphin_cloud, fixed_mode=True, fixed_timers=[]
    )
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_FIXED_TIMER, _done_ok())

        # 1. Range schedule with overnight window & dt_time inputs
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _fixed_timer_dict(
                            "201",
                            begin_time="22:00",
                            end_time="06:00",
                            day="Sun,Tue",
                            is_target_on_start="0",
                            trigger_threshold="0",
                            temperature=str(MIN_TEMP),
                        )
                    ]
                ),
            ),
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: dt_time(22, 0),
                ATTR_END_TIME: dt_time(6, 0),
                ATTR_DAYS: ["Sun", "Tue"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: MIN_TEMP,
                ATTR_TRIGGER_THRESHOLD: MIN_TRIGGER_THRESHOLD,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

        set_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)
        assert len(set_calls) == 1
        assert set_calls[0].data is not None
        assert set_calls[0].data["beginTime"] == "22:00"
        assert set_calls[0].data["endTime"] == "06:00"
        assert set_calls[0].data["day"] == "Sun,Tue"
        assert set_calls[0].data["isOnce"] == "0"
        assert set_calls[0].data["temperature"] == str(MIN_TEMP)
        assert set_calls[0].data["triggerThreshold"] == str(MIN_TRIGGER_THRESHOLD)
        assert set_calls[0].data["isTargetOnStart"] == "0"
        assert set_calls[0].data["appVersion"] == "3.8"
        assert set_calls[0].data["isTemperatureReduction"] == "0"
        assert set_calls[0].data["maxShowers"] == "0"
        entity_201 = entity_registry.async_get_entity_id(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.{DEVICE_ID_PRIMARY.lower()}{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201",
        )
        assert entity_201 is not None
        assert hass.states.get(entity_201) is not None

        # 2. target_time_only=True computes 23:59->00:00 and forces isTargetOnStart="1"
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: "23:59",
                ATTR_TARGET_TIME_ONLY: True,
                ATTR_IS_ONCE: True,
                ATTR_TEMPERATURE: MAX_TEMP,
                ATTR_TRIGGER_THRESHOLD: MAX_TRIGGER_THRESHOLD,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
            blocking=True,
        )
        set_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)
        assert len(set_calls) == 2
        assert set_calls[1].data is not None
        assert set_calls[1].data["beginTime"] == "23:59"
        assert set_calls[1].data["endTime"] == "00:00"
        assert set_calls[1].data["isOnce"] == "1"
        assert set_calls[1].data["day"] == ""
        assert set_calls[1].data["isTargetOnStart"] == "1"
        assert set_calls[1].data["temperature"] == str(MAX_TEMP)
        assert set_calls[1].data["triggerThreshold"] == str(MAX_TRIGGER_THRESHOLD)

        # 3. edit_fixed_schedule
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "07:00",
                ATTR_TARGET_TIME_ONLY: True,
                ATTR_DAYS: ["Mon", "Wed"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
            blocking=True,
        )
        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)
        assert len(edit_calls) == 1
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["ID"] == "201"
        assert edit_calls[0].data["beginTime"] == "07:00"
        assert edit_calls[0].data["endTime"] == "07:01"
        assert edit_calls[0].data["isTargetOnStart"] == "1"

        # 4. delete_fixed_schedule
        fake_dolphin_cloud.set_error(ENDPOINT_GET_FIXED_TIMERS, (200, json.dumps([])))
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DELETE_FIXED_SCHEDULE,
            {ATTR_SCHEDULE_ID: "201"},
            blocking=True,
        )
        await hass.async_block_till_done()
        delete_calls = fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_FIXED_TIMER)
        assert len(delete_calls) == 1
        assert delete_calls[0].data is not None
        assert delete_calls[0].data["ID"] == "201"
        assert coordinator.data[DEVICE_ID_PRIMARY].fixed_timers == {}
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_schedule_multi_device_and_api_failures(
    hass: HomeAssistant,
) -> None:
    """Multi-device selection and API failures raising HomeAssistantError."""
    cloud = FakeDolphinCloud(devices=make_multi_devices_payload())
    with patch.object(aiohttp.ClientSession, "request", new=cloud.request_context):
        entry = await _setup_entry(
            hass,
            cloud,
            fixed_mode=True,
            fixed_timers=[_fixed_timer_dict("201")],
        )
        try:
            with pytest.raises(ServiceValidationError, match="Multiple Dolphin"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_SET_FIXED_SCHEDULE,
                    {
                        ATTR_BEGIN_TIME: "07:00",
                        ATTR_END_TIME: "08:00",
                        ATTR_IS_ONCE: True,
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                    },
                    blocking=True,
                )

            cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_FIXED_SCHEDULE,
                {
                    ATTR_DEVICE_NAME: DEVICE_ID_SECONDARY,
                    ATTR_BEGIN_TIME: "07:00",
                    ATTR_END_TIME: "08:00",
                    ATTR_IS_ONCE: True,
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                },
                blocking=True,
            )
            calls = cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)
            assert len(calls) == 1
            assert calls[0].data is not None
            assert calls[0].data["deviceName"] == DEVICE_ID_SECONDARY

            # API failures raise HomeAssistantError
            cloud.set_error(ENDPOINT_SET_FIXED_TIMER, (500, HTML_ERROR_BODY))
            cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, (500, HTML_ERROR_BODY))
            cloud.set_error(ENDPOINT_DELETE_FIXED_TIMER, (500, HTML_ERROR_BODY))

            with pytest.raises(HomeAssistantError, match="Failed to set schedule"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_SET_FIXED_SCHEDULE,
                    {
                        ATTR_DEVICE_NAME: DEVICE_ID_PRIMARY,
                        ATTR_BEGIN_TIME: "07:00",
                        ATTR_END_TIME: "08:00",
                        ATTR_IS_ONCE: True,
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                    },
                    blocking=True,
                )
            with pytest.raises(HomeAssistantError, match="Failed to edit schedule"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_EDIT_FIXED_SCHEDULE,
                    {
                        ATTR_DEVICE_NAME: DEVICE_ID_PRIMARY,
                        ATTR_SCHEDULE_ID: "201",
                        ATTR_BEGIN_TIME: "07:00",
                        ATTR_END_TIME: "08:00",
                        ATTR_IS_ONCE: True,
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                    },
                    blocking=True,
                )
            with pytest.raises(HomeAssistantError, match="Failed to delete schedule"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_DELETE_FIXED_SCHEDULE,
                    {ATTR_DEVICE_NAME: DEVICE_ID_PRIMARY, ATTR_SCHEDULE_ID: "201"},
                    blocking=True,
                )
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


@pytest.mark.parametrize(
    "bad_payload",
    [
        # Temperature bounds / types
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: MIN_TEMP - 1,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: MAX_TEMP + 1,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: True,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50.5,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        # Trigger threshold bounds / types
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: MIN_TRIGGER_THRESHOLD - 1,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: MAX_TRIGGER_THRESHOLD + 1,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: False,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 2.5,
        },
        # Days required
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: [],
            ATTR_IS_ONCE: False,
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        # Missing end_time when target_time_only is False
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_TARGET_TIME_ONLY: False,
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "   ",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        # Equal begin_time / end_time (same minute)
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "07:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        {
            ATTR_BEGIN_TIME: "07:00:00",
            ATTR_END_TIME: "07:00:30",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
        },
        # Non-bool flags
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_END_TIME: "08:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
            ATTR_PREHEAT_FOR_START_TIME: "yes",
        },
        {
            ATTR_BEGIN_TIME: "07:00",
            ATTR_DAYS: ["Sun"],
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 4,
            ATTR_TARGET_TIME_ONLY: "true",
        },
    ],
)
async def test_fixed_schedule_validation_errors(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    bad_payload: dict[str, Any],
) -> None:
    """Invalid fixed schedule payloads raise ServiceValidationError cleanly."""
    entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        fixed_mode=True,
        fixed_timers=[_fixed_timer_dict("201")],
    )
    try:
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN, SERVICE_SET_FIXED_SCHEDULE, bad_payload, blocking=True
            )
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_EDIT_FIXED_SCHEDULE,
                {ATTR_SCHEDULE_ID: "201", **bad_payload},
                blocking=True,
            )
        assert fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER) == []
        assert fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER) == []
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_schedule_ownership_and_cross_mode_validation(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Ownership checks fixed_timers; cross-mode calls raise when settings_synced."""
    # 1. Fixed mode enabled: fixed ownership enforced, regular services blocked.
    fixed_entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_fixed_mode_guard",
        fixed_mode=True,
        fixed_timers=[_fixed_timer_dict("201")],
    )
    try:
        with pytest.raises(
            ServiceValidationError,
            match=f"Schedule 999 not found for device {DEVICE_ID_PRIMARY}",
        ):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_FIXED_SCHEDULE,
                {ATTR_SCHEDULE_ID: "999"},
                blocking=True,
            )

        for svc, payload in (
            (
                SERVICE_SET_SCHEDULE,
                {ATTR_TIME: "07:00", ATTR_DAYS: ["Sun"], ATTR_QUANTITY: 45},
            ),
            (
                SERVICE_EDIT_SCHEDULE,
                {
                    ATTR_SCHEDULE_ID: "101",
                    ATTR_TIME: "07:00",
                    ATTR_DAYS: ["Sun"],
                    ATTR_QUANTITY: 45,
                },
            ),
            (SERVICE_DELETE_SCHEDULE, {ATTR_SCHEDULE_ID: "101"}),
        ):
            with pytest.raises(
                ServiceValidationError,
                match=(
                    f"Device '{DEVICE_ID_PRIMARY}' is in "
                    "fixed-temperature schedule mode"
                ),
            ):
                await hass.services.async_call(DOMAIN, svc, payload, blocking=True)
    finally:
        await hass.config_entries.async_unload(fixed_entry.entry_id)
        await hass.async_block_till_done()

    # 2. Regular mode enabled: fixed services blocked.
    regular_entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_regular_mode_guard",
        fixed_mode=False,
        timers=[_timer_dict("101")],
    )
    try:
        for svc, payload in (
            (
                SERVICE_SET_FIXED_SCHEDULE,
                {
                    ATTR_BEGIN_TIME: "07:00",
                    ATTR_END_TIME: "08:00",
                    ATTR_DAYS: ["Sun"],
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                },
            ),
            (
                SERVICE_EDIT_FIXED_SCHEDULE,
                {
                    ATTR_SCHEDULE_ID: "201",
                    ATTR_BEGIN_TIME: "07:00",
                    ATTR_END_TIME: "08:00",
                    ATTR_DAYS: ["Sun"],
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                },
            ),
            (SERVICE_DELETE_FIXED_SCHEDULE, {ATTR_SCHEDULE_ID: "201"}),
        ):
            with pytest.raises(
                ServiceValidationError,
                match=(
                    "Fixed-temperature schedule mode is not enabled for device "
                    f"'{DEVICE_ID_PRIMARY}'"
                ),
            ):
                await hass.services.async_call(DOMAIN, svc, payload, blocking=True)
    finally:
        await hass.config_entries.async_unload(regular_entry.entry_id)
        await hass.async_block_till_done()

    # 3. Unsynced fixed timers & unsynced settings allow calls through to API.
    unsynced_entry = MockConfigEntry(
        domain=DOMAIN,
        title="unsynced_fixed@example.com",
        unique_id="unsynced_fixed@example.com",
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: True},
        entry_id="entry_fixed_unsynced",
    )
    unsynced_entry.add_to_hass(hass)
    fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
    fake_dolphin_cloud.set_error(ENDPOINT_GET_SETTINGS, (500, HTML_ERROR_BODY))
    fake_dolphin_cloud.set_error(ENDPOINT_GET_TIMERS, (500, HTML_ERROR_BODY))
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_FIXED_TIMERS,
        (200, json.dumps([_fixed_timer_dict("999")])),
    )
    fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
    fake_dolphin_cloud.set_error(ENDPOINT_DELETE_FIXED_TIMER, _done_ok())
    assert await hass.config_entries.async_setup(unsynced_entry.entry_id)
    await hass.async_block_till_done()
    try:
        coordinator: UpdateCoordinator = unsynced_entry.runtime_data
        assert DEVICE_ID_PRIMARY not in coordinator.settings_synced
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "999",
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "08:00",
                ATTR_IS_ONCE: True,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DELETE_FIXED_SCHEDULE,
            {ATTR_SCHEDULE_ID: "999"},
            blocking=True,
        )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)) == 1
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_FIXED_TIMER)) == 1
    finally:
        await hass.config_entries.async_unload(unsynced_entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_schedule_non_ascii_digits_raise_validation_error(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Non-ASCII digits in begin_time/end_time raise ServiceValidationError."""
    entry = await _setup_entry(
        hass, fake_dolphin_cloud, fixed_mode=True, fixed_timers=[]
    )
    try:
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_FIXED_SCHEDULE,
                {
                    ATTR_BEGIN_TIME: "٧:05",
                    ATTR_TARGET_TIME_ONLY: True,
                    ATTR_IS_ONCE: True,
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                },
                blocking=True,
            )
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_schedule_preheat_for_start_time_defaults_true_and_allows_false(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Verify preheat_for_start_time defaults to True and allows explicit False."""
    entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        fixed_mode=True,
        fixed_timers=[_fixed_timer_dict("201")],
    )
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())

        # Omitted preheat_for_start_time -> defaults to True ("1").
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "08:00",
                ATTR_IS_ONCE: True,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
            },
            blocking=True,
        )
        # Explicit False -> sends "0".
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "08:00",
                ATTR_IS_ONCE: True,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
            blocking=True,
        )
        set_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)
        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)
        assert len(set_calls) == 1
        assert set_calls[0].data is not None
        assert set_calls[0].data["isTargetOnStart"] == "1"
        assert len(edit_calls) == 1
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["isTargetOnStart"] == "0"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_schedule_services_optional_label_and_validation(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Optional label sends when non-empty, omits when blank, rejects non-str."""
    # 1. Regular mode: set_schedule and edit_schedule
    reg_entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_label_reg",
        fixed_mode=False,
        timers=[_timer_dict("101")],
    )
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_SET_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_TIMER, _done_ok())

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {
                ATTR_TIME: "07:30",
                ATTR_DAYS: ["Sun"],
                ATTR_QUANTITY: 45,
                ATTR_LABEL: "  Morning  ",
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_SCHEDULE,
            {
                ATTR_TIME: "08:00",
                ATTR_DAYS: ["Mon"],
                ATTR_QUANTITY: 50,
                ATTR_LABEL: "   ",
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "101",
                ATTR_TIME: "09:00",
                ATTR_DAYS: ["Tue"],
                ATTR_QUANTITY: 55,
                ATTR_LABEL: "  Evening ",
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "101",
                ATTR_TIME: "09:00",
                ATTR_DAYS: ["Tue"],
                ATTR_QUANTITY: 55,
                ATTR_LABEL: "",
            },
            blocking=True,
        )

        set_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)
        assert len(set_calls) == 2
        assert set_calls[0].data is not None
        assert set_calls[0].data["label"] == "Morning"
        assert set_calls[1].data is not None
        assert "label" not in set_calls[1].data

        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)
        assert len(edit_calls) == 2
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["label"] == "Evening"
        assert edit_calls[1].data is not None
        assert "label" not in edit_calls[1].data

        for bad_label in (123, True, ["Morning"]):
            with pytest.raises(ServiceValidationError, match="label must be a string"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_SET_SCHEDULE,
                    {
                        ATTR_TIME: "07:30",
                        ATTR_DAYS: ["Sun"],
                        ATTR_QUANTITY: 45,
                        ATTR_LABEL: bad_label,
                    },
                    blocking=True,
                )
            with pytest.raises(ServiceValidationError, match="label must be a string"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_EDIT_SCHEDULE,
                    {
                        ATTR_SCHEDULE_ID: "101",
                        ATTR_TIME: "07:30",
                        ATTR_DAYS: ["Sun"],
                        ATTR_QUANTITY: 45,
                        ATTR_LABEL: bad_label,
                    },
                    blocking=True,
                )

        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_SET_TIMER)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_TIMER)) == 2
    finally:
        await hass.config_entries.async_unload(reg_entry.entry_id)
        await hass.async_block_till_done()

    # 2. Fixed mode: set_fixed_schedule and edit_fixed_schedule
    fake_dolphin_cloud.clear_calls()
    fixed_entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_label_fixed",
        fixed_mode=True,
        fixed_timers=[_fixed_timer_dict("201")],
    )
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "08:30",
                ATTR_DAYS: ["Sun"],
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
                ATTR_LABEL: "  Shower  ",
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: "09:00",
                ATTR_END_TIME: "10:00",
                ATTR_DAYS: ["Mon"],
                ATTR_TEMPERATURE: 52,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_LABEL: None,
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "22:00",
                ATTR_END_TIME: "06:00",
                ATTR_DAYS: ["Fri"],
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 2,
                ATTR_LABEL: " Night ",
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "22:00",
                ATTR_END_TIME: "06:00",
                ATTR_DAYS: ["Fri"],
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 2,
            },
            blocking=True,
        )

        set_fixed_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)
        assert len(set_fixed_calls) == 2
        assert set_fixed_calls[0].data is not None
        assert set_fixed_calls[0].data["label"] == "Shower"
        assert set_fixed_calls[1].data is not None
        assert "label" not in set_fixed_calls[1].data

        edit_fixed_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)
        assert len(edit_fixed_calls) == 2
        assert edit_fixed_calls[0].data is not None
        assert edit_fixed_calls[0].data["label"] == "Night"
        assert edit_fixed_calls[1].data is not None
        assert "label" not in edit_fixed_calls[1].data

        for bad_label in (123, False, {"a": "b"}):
            with pytest.raises(ServiceValidationError, match="label must be a string"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_SET_FIXED_SCHEDULE,
                    {
                        ATTR_BEGIN_TIME: "07:00",
                        ATTR_END_TIME: "08:00",
                        ATTR_DAYS: ["Sun"],
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                        ATTR_LABEL: bad_label,
                    },
                    blocking=True,
                )
            with pytest.raises(ServiceValidationError, match="label must be a string"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_EDIT_FIXED_SCHEDULE,
                    {
                        ATTR_SCHEDULE_ID: "201",
                        ATTR_BEGIN_TIME: "07:00",
                        ATTR_END_TIME: "08:00",
                        ATTR_DAYS: ["Sun"],
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                        ATTR_LABEL: bad_label,
                    },
                    blocking=True,
                )

        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)) == 2
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)) == 2
    finally:
        await hass.config_entries.async_unload(fixed_entry.entry_id)
        await hass.async_block_till_done()


async def test_fixed_schedule_preserves_paid_fields_on_edit(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """edit_fixed_schedule preserves paid fields; set_fixed_schedule sends '0'."""
    # 1. Synced coordinator data preserves non-zero values without extra fetch.
    synced_entry = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_paid_synced",
        fixed_mode=True,
        fixed_timers=[
            _fixed_timer_dict(
                "201",
                is_temperature_reduction="1",
                max_showers="3",
            )
        ],
    )
    try:
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(ENDPOINT_SET_FIXED_TIMER, _done_ok())
        fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_FIXED_SCHEDULE,
            {
                ATTR_BEGIN_TIME: "07:00",
                ATTR_END_TIME: "08:00",
                ATTR_DAYS: ["Sun"],
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 4,
            },
            blocking=True,
        )
        set_calls = fake_dolphin_cloud.get_calls(ENDPOINT_SET_FIXED_TIMER)
        assert len(set_calls) == 1
        assert set_calls[0].data is not None
        assert set_calls[0].data["isTemperatureReduction"] == "0"
        assert set_calls[0].data["maxShowers"] == "0"

        fake_dolphin_cloud.clear_calls()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "07:30",
                ATTR_END_TIME: "09:30",
                ATTR_DAYS: ["Mon"],
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 3,
            },
            blocking=True,
        )
        call_paths = [call.path for call in fake_dolphin_cloud.calls]
        assert call_paths.index(ENDPOINT_EDIT_FIXED_TIMER) < call_paths.index(
            ENDPOINT_GET_FIXED_TIMERS
        )
        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)
        assert len(edit_calls) == 1
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["isTemperatureReduction"] == "1"
        assert edit_calls[0].data["maxShowers"] == "3"
    finally:
        await hass.config_entries.async_unload(synced_entry.entry_id)
        await hass.async_block_till_done()

    # 2. Unsynced timers: best-effort live fetch preserves non-zero values.
    unsynced_fetch_entry = MockConfigEntry(
        domain=DOMAIN,
        title="unsynced_paid_fetch@example.com",
        unique_id="unsynced_paid_fetch@example.com",
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: True},
        entry_id="entry_paid_unsynced_fetch",
    )
    unsynced_fetch_entry.add_to_hass(hass)
    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_SETTINGS,
        (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
    )
    fake_dolphin_cloud.set_error(ENDPOINT_GET_FIXED_TIMERS, (500, HTML_ERROR_BODY))
    fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
    assert await hass.config_entries.async_setup(unsynced_fetch_entry.entry_id)
    await hass.async_block_till_done()
    try:
        coordinator: UpdateCoordinator = unsynced_fetch_entry.runtime_data
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (
                200,
                json.dumps(
                    [
                        _fixed_timer_dict(
                            "201",
                            is_temperature_reduction="1",
                            max_showers="3",
                        )
                    ]
                ),
            ),
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_EDIT_FIXED_SCHEDULE,
            {
                ATTR_SCHEDULE_ID: "201",
                ATTR_BEGIN_TIME: "08:00",
                ATTR_END_TIME: "10:00",
                ATTR_DAYS: ["Tue"],
                ATTR_TEMPERATURE: 52,
                ATTR_TRIGGER_THRESHOLD: 2,
            },
            blocking=True,
        )
        call_paths = [call.path for call in fake_dolphin_cloud.calls]
        assert call_paths.index(ENDPOINT_GET_FIXED_TIMERS) < call_paths.index(
            ENDPOINT_EDIT_FIXED_TIMER
        )
        edit_calls = fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER)
        assert len(edit_calls) == 1
        assert edit_calls[0].data is not None
        assert edit_calls[0].data["isTemperatureReduction"] == "1"
        assert edit_calls[0].data["maxShowers"] == "3"
    finally:
        await hass.config_entries.async_unload(unsynced_fetch_entry.entry_id)
        await hass.async_block_till_done()

    # 3. Unsynced timers and fetch fails: fail closed without calling edit.
    unsynced_fail_entry = MockConfigEntry(
        domain=DOMAIN,
        title="unsynced_paid_fail@example.com",
        unique_id="unsynced_paid_fail@example.com",
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: True},
        entry_id="entry_paid_unsynced_fail",
    )
    unsynced_fail_entry.add_to_hass(hass)
    fake_dolphin_cloud.clear_calls()
    fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _login_ok())
    fake_dolphin_cloud.set_error(
        ENDPOINT_GET_SETTINGS,
        (200, json.dumps({"isFixedTemperatureEnabled": "1"})),
    )
    fake_dolphin_cloud.set_error(ENDPOINT_GET_FIXED_TIMERS, (500, HTML_ERROR_BODY))
    fake_dolphin_cloud.set_error(ENDPOINT_EDIT_FIXED_TIMER, _done_ok())
    assert await hass.config_entries.async_setup(unsynced_fail_entry.entry_id)
    await hass.async_block_till_done()
    try:
        coordinator = unsynced_fail_entry.runtime_data
        assert DEVICE_ID_PRIMARY not in coordinator.timers_synced

        fake_dolphin_cloud.clear_calls()
        with pytest.raises(HomeAssistantError, match="Failed to edit schedule"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_EDIT_FIXED_SCHEDULE,
                {
                    ATTR_SCHEDULE_ID: "201",
                    ATTR_BEGIN_TIME: "08:00",
                    ATTR_END_TIME: "10:00",
                    ATTR_DAYS: ["Tue"],
                    ATTR_TEMPERATURE: 52,
                    ATTR_TRIGGER_THRESHOLD: 2,
                },
                blocking=True,
            )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_FIXED_TIMERS)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER) == []

        # 4. Unsynced timers and fetch omits target schedule_id: fail closed.
        fake_dolphin_cloud.clear_calls()
        fake_dolphin_cloud.set_error(
            ENDPOINT_GET_FIXED_TIMERS,
            (200, json.dumps([_fixed_timer_dict("999")])),
        )
        with pytest.raises(HomeAssistantError, match="Failed to edit schedule"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_EDIT_FIXED_SCHEDULE,
                {
                    ATTR_SCHEDULE_ID: "201",
                    ATTR_BEGIN_TIME: "08:00",
                    ATTR_END_TIME: "10:00",
                    ATTR_DAYS: ["Tue"],
                    ATTR_TEMPERATURE: 52,
                    ATTR_TRIGGER_THRESHOLD: 2,
                },
                blocking=True,
            )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_GET_FIXED_TIMERS)) == 1
        assert fake_dolphin_cloud.get_calls(ENDPOINT_EDIT_FIXED_TIMER) == []
    finally:
        await hass.config_entries.async_unload(unsynced_fail_entry.entry_id)
        await hass.async_block_till_done()


async def test_service_schema_rejects_unknown_extra_fields(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Strict service schemas reject misspelled or unexpected extra arguments."""
    import voluptuous as vol

    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_SCHEDULE,
                {
                    ATTR_TIME: "07:30",
                    ATTR_DAYS: ["Sun"],
                    ATTR_QUANTITY: 40,
                    "typo_field": "oops",
                },
                blocking=True,
            )
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_SCHEDULE,
                {ATTR_SCHEDULE_ID: "101", "unexpected": True},
                blocking=True,
            )
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_service_default_device_prefers_native_enabled_entry(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Omitting device_name selects the sole native-enabled entry across accounts."""
    entry_no_native = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_no_native_default",
        username=TEST_USERNAME,
        enable_native_api=False,
    )
    fake_dolphin_cloud.valid_credentials["second@example.com"] = TEST_PASSWORD
    fake_dolphin_cloud.devices = make_devices_payload(
        [
            {
                "deviceName": DEVICE_ID_SECONDARY,
                "nickname": DEVICE_NICKNAME_SECONDARY,
            }
        ]
    )
    fake_dolphin_cloud.set_device_state(DEVICE_ID_SECONDARY)
    entry_native = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_native_default",
        username="second@example.com",
        enable_native_api=True,
        timers=[_timer_dict("101")],
    )
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_TIMER, _done_ok())
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DELETE_SCHEDULE,
            {ATTR_SCHEDULE_ID: "101"},
            blocking=True,
        )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_TIMER)) == 1
    finally:
        await hass.config_entries.async_unload(entry_native.entry_id)
        await hass.config_entries.async_unload(entry_no_native.entry_id)
        await hass.async_block_till_done()


async def test_service_native_auth_error_triggers_reauth(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """DolphinNativeAuthError in set/edit/delete triggers HA reauth."""
    from unittest.mock import patch

    from homeassistant.config_entries import SOURCE_REAUTH

    from custom_components.dolphin_boiler.API.dolphin_native import (
        DolphinNativeAuthError,
    )

    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        assert coordinator.native_api is not None
        with (
            patch.object(
                coordinator.native_api.timers,
                "delete",
                side_effect=DolphinNativeAuthError("expired"),
            ),
            pytest.raises(DolphinNativeAuthError),
        ):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_SCHEDULE,
                {ATTR_SCHEDULE_ID: "101"},
                blocking=True,
            )
        await hass.async_block_till_done()
        assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_service_refreshes_schedules_for_offline_device(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Schedule CRUD calls async_refresh_device_schedules for offline devices."""
    from unittest.mock import AsyncMock, patch

    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        coordinator: UpdateCoordinator = entry.runtime_data
        coordinator.data[DEVICE_ID_PRIMARY].online = False
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_TIMER, _done_ok())
        with patch.object(
            coordinator,
            "async_refresh_device_schedules",
            new_callable=AsyncMock,
        ) as mock_refresh:
            await hass.services.async_call(
                DOMAIN,
                SERVICE_DELETE_SCHEDULE,
                {ATTR_SCHEDULE_ID: "101"},
                blocking=True,
            )
        mock_refresh.assert_awaited_once_with(DEVICE_ID_PRIMARY)
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_service_explicit_device_name_prefers_native_enabled_entry(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Explicit device_name present on both entries prefers the native-enabled one."""
    entry_no_native = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_no_native_same_dev",
        username=TEST_USERNAME,
        enable_native_api=False,
    )
    fake_dolphin_cloud.valid_credentials["second@example.com"] = TEST_PASSWORD
    entry_native = await _setup_entry(
        hass,
        fake_dolphin_cloud,
        entry_id="entry_native_same_dev",
        username="second@example.com",
        enable_native_api=True,
        timers=[_timer_dict("101")],
    )
    try:
        fake_dolphin_cloud.set_error(ENDPOINT_DELETE_TIMER, _done_ok())
        await hass.services.async_call(
            DOMAIN,
            SERVICE_DELETE_SCHEDULE,
            {ATTR_SCHEDULE_ID: "101", ATTR_DEVICE_NAME: DEVICE_ID_PRIMARY},
            blocking=True,
        )
        assert len(fake_dolphin_cloud.get_calls(ENDPOINT_DELETE_TIMER)) == 1
    finally:
        await hass.config_entries.async_unload(entry_native.entry_id)
        await hass.config_entries.async_unload(entry_no_native.entry_id)
        await hass.async_block_till_done()
