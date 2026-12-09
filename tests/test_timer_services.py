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
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import service as ha_service
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin_boiler.API.dolphin_native import (
    ENDPOINT_DELETE_TIMER,
    ENDPOINT_EDIT_TIMER,
    ENDPOINT_GET_TIMERS,
    ENDPOINT_LOGIN,
    ENDPOINT_SET_TIMER,
)
from custom_components.dolphin_boiler.const import (
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TIME,
    CONF_ENABLE_NATIVE_API,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    MAX_TEMP,
    SCHEDULE_UNIQUE_ID_MARKER,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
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


async def _setup_entry(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
    *,
    entry_id: str = "dolphin_services_entry",
    username: str = TEST_USERNAME,
    enable_native_api: bool = True,
    timers: list[dict[str, Any]] | None = None,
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
            ENDPOINT_GET_TIMERS,
            (200, json.dumps([_timer_dict()] if timers is None else timers)),
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_services_registered_described_and_removed_on_last_unload(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """Register services, expose YAML descriptions, and unregister on last unload."""
    fake_dolphin_cloud.valid_credentials["user1@example.com"] = TEST_PASSWORD
    fake_dolphin_cloud.valid_credentials["user2@example.com"] = TEST_PASSWORD
    entry1 = await _setup_entry(
        hass, fake_dolphin_cloud, entry_id="entry_1", username="user1@example.com"
    )
    entry2 = await _setup_entry(
        hass, fake_dolphin_cloud, entry_id="entry_2", username="user2@example.com"
    )

    for svc in (SERVICE_SET_SCHEDULE, SERVICE_EDIT_SCHEDULE, SERVICE_DELETE_SCHEDULE):
        assert hass.services.has_service(DOMAIN, svc)

    descriptions = await ha_service.async_get_all_descriptions(hass)
    assert DOMAIN in descriptions
    assert set(descriptions[DOMAIN]) >= {
        SERVICE_SET_SCHEDULE,
        SERVICE_EDIT_SCHEDULE,
        SERVICE_DELETE_SCHEDULE,
    }

    # Unloading first entry preserves domain services while second entry remains.
    assert await hass.config_entries.async_unload(entry1.entry_id)
    await hass.async_block_till_done()
    for svc in (SERVICE_SET_SCHEDULE, SERVICE_EDIT_SCHEDULE, SERVICE_DELETE_SCHEDULE):
        assert hass.services.has_service(DOMAIN, svc)

    # Unloading last entry removes all domain schedule services.
    assert await hass.config_entries.async_unload(entry2.entry_id)
    await hass.async_block_till_done()
    for svc in (SERVICE_SET_SCHEDULE, SERVICE_EDIT_SCHEDULE, SERVICE_DELETE_SCHEDULE):
        assert not hass.services.has_service(DOMAIN, svc)


async def test_set_timer_recurring_once_and_refreshes_entities(
    hass: HomeAssistant,
    fake_dolphin_cloud: FakeDolphinCloud,
) -> None:
    """set_timer validates payload, calls native API, refreshes, and adds entity."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[])
    try:
        coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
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
        assert (
            hass.states.get(
                f"switch.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}201"
            )
            is not None
        )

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
        assert (
            hass.states.get(
                f"switch.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}202"
            )
            is not None
        )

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
) -> None:
    """edit_timer and delete_timer invoke native API endpoints and refresh."""
    entry = await _setup_entry(hass, fake_dolphin_cloud, timers=[_timer_dict("101")])
    try:
        coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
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
            hass.states.get(
                f"switch.{DEVICE_ID_PRIMARY.lower()}{SCHEDULE_UNIQUE_ID_MARKER}101"
            )
            is None
        )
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
            coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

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
        coordinator: UpdateCoordinator = hass.data[DOMAIN][unsynced_entry.entry_id]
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
