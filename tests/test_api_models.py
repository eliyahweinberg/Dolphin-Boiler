"""Unit tests for Dolphin API data models (User, Device, _to_float)."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.dolphin_boiler.API.models import Device, User, _to_float
from tests.fixtures.api_responses import (
    DEFAULT_ESTIMATED_TARGET_TIME,
    DEVICE_ID_PRIMARY,
    DEVICE_NICKNAME_PRIMARY,
    HTML_ERROR_BODY,
    MAIN_SCREEN_FALSY_ZEROS,
    MAIN_SCREEN_FIXED_TEMP,
    MAIN_SCREEN_HEATING,
    MAIN_SCREEN_INVALID_TYPES,
    MAIN_SCREEN_SHABBAT,
    MAIN_SCREEN_STRING_NUMBERS,
    TEST_API_KEY,
    make_devices_payload,
    make_main_screen_data,
    make_shower_temperatures,
)


class TestToFloat:
    """Tests for the _to_float conversion helper."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (0, 0.0),
            (42, 42.0),
            (-5, -5.0),
            (0.0, 0.0),
            (3.14, 3.14),
            ("0", 0.0),
            ("45.5", 45.5),
            (" -12.25 ", -12.25),
        ],
    )
    def test_valid_conversions(self, value: Any, expected: float) -> None:
        result = _to_float(value)
        assert isinstance(result, float)
        assert result == expected

    @pytest.mark.parametrize(
        "value",
        [
            True,
            False,
            None,
            "",
            "   ",
            "N/A",
            "err",
            [],
            {},
            object(),
        ],
    )
    def test_invalid_conversions_return_none(self, value: Any) -> None:
        assert _to_float(value) is None


class TestUser:
    """Tests for User model initialization and parsing."""

    def test_defaults_when_initialized_empty(self) -> None:
        user = User()
        assert user.api is None
        assert user.email is None
        assert user.device == []

    @pytest.mark.parametrize("empty_input", [None, "", [], {}])
    def test_empty_or_falsy_input_is_ignored(self, empty_input: Any) -> None:
        user = User(TEST_API_KEY)
        user.device = make_devices_payload()

        user.update_from_dict(empty_input)

        assert user.api == TEST_API_KEY
        assert len(user.device) == 1

    def test_string_token_is_stripped_and_stored(self) -> None:
        user = User(f"  {TEST_API_KEY}\r\n")
        assert user.api == TEST_API_KEY

    @pytest.mark.parametrize(
        "bad_token",
        [
            "failed",
            "  failed\n",
            "   ",
            "\t\n",
            HTML_ERROR_BODY,
            "  <!DOCTYPE html><html>Error</html>",
            "<br /><b>Warning</b>",
        ],
    )
    def test_invalid_or_html_token_sets_failed(self, bad_token: str) -> None:
        user = User(bad_token)
        assert user.api == "failed"

    def test_list_payload_populates_devices_and_filters_non_dicts(self) -> None:
        raw_devices: list[Any] = [
            {"deviceName": DEVICE_ID_PRIMARY, "nickname": DEVICE_NICKNAME_PRIMARY},
            "unexpected-string",
            123,
            None,
            ["nested-list"],
            {"deviceName": "DOLPHIN_002"},
        ]
        user = User(raw_devices)
        assert user.device == [
            {"deviceName": DEVICE_ID_PRIMARY, "nickname": DEVICE_NICKNAME_PRIMARY},
            {"deviceName": "DOLPHIN_002"},
        ]

    def test_non_empty_dict_input_is_no_op(self) -> None:
        user = User(TEST_API_KEY)
        user.update_from_dict({"unexpected": "mapping"})
        assert user.api == TEST_API_KEY
        assert user.device == []


class TestDevice:
    """Tests for Device model initialization and update_from_dict parsing."""

    def test_defaults_when_initialized_without_data(self) -> None:
        device = Device()
        assert device.power is False
        assert device.energy == 0
        assert device.temperature is None
        assert device.targetTemperature is None
        assert device.showerTemperature is None
        assert device.shabbat is False
        assert device.fixedTemperature is False
        assert device.estimatedTargetTime is None

    def test_canonical_payload_parsing(self) -> None:
        payload = make_main_screen_data()
        device = Device(payload)

        assert device.power is False
        assert device.energy == 0.0
        assert device.temperature == 42.0
        assert device.targetTemperature == 55.0
        assert device.showerTemperature == make_shower_temperatures()
        assert device.shabbat is False
        assert device.fixedTemperature is False
        assert device.estimatedTargetTime is None

    def test_heating_shabbat_and_fixed_temperature_flags(self) -> None:
        heating = Device(MAIN_SCREEN_HEATING)
        assert heating.power is True
        assert heating.energy == 11.4
        assert heating.temperature == 48.0
        assert heating.targetTemperature == 60.0
        assert heating.estimatedTargetTime == DEFAULT_ESTIMATED_TARGET_TIME

        shabbat = Device(MAIN_SCREEN_SHABBAT)
        assert shabbat.shabbat is True
        assert shabbat.power is False

        fixed = Device(MAIN_SCREEN_FIXED_TEMP)
        assert fixed.fixedTemperature is True
        assert fixed.power is True
        assert fixed.energy == 10.2

    def test_falsy_zero_values_override_existing_readings(self) -> None:
        device = Device(MAIN_SCREEN_HEATING)
        assert device.temperature == 48.0
        assert device.targetTemperature == 60.0
        assert device.energy == 11.4

        returned = device.update_from_dict(MAIN_SCREEN_FALSY_ZEROS)

        assert returned is device
        assert device.energy == 0.0
        assert device.temperature is None
        assert device.targetTemperature == 20

    def test_negative_temperature_and_target_clamp_properly(self) -> None:
        device = Device({"Temperature": -5, "targetTemperature": -10, "Energy": 0})
        assert device.temperature is None
        assert device.targetTemperature == 20
        assert device.energy == 0.0

    def test_string_numeric_values_are_parsed_to_float(self) -> None:
        device = Device(MAIN_SCREEN_STRING_NUMBERS)
        assert device.energy == 9.25
        assert device.temperature == 45.5
        assert device.targetTemperature == 60.0

    def test_invalid_types_fall_back_safely(self) -> None:
        initial_showers = make_shower_temperatures()
        device = Device(make_main_screen_data())
        assert device.showerTemperature == initial_showers

        device.update_from_dict(MAIN_SCREEN_INVALID_TYPES)

        assert device.power is False
        assert device.energy == 0
        assert device.temperature is None
        assert device.targetTemperature == 20
        # Non-list showerTemperature preserves previous value
        assert device.showerTemperature == initial_showers
        assert device.shabbat is False
        assert device.fixedTemperature is False

    @pytest.mark.parametrize("invalid_payload", [None, "not-a-dict", [1, 2], 42])
    def test_non_dict_update_returns_self_unchanged(
        self, invalid_payload: Any
    ) -> None:
        device = Device(MAIN_SCREEN_HEATING)
        result = device.update_from_dict(invalid_payload)

        assert result is device
        assert device.power is True
        assert device.energy == 11.4
        assert device.temperature == 48.0
        assert device.targetTemperature == 60.0

    def test_partial_dict_preserves_omitted_flags_and_readings(
        self,
    ) -> None:
        device = Device(MAIN_SCREEN_FIXED_TEMP)
        device.shabbat = True
        original_showers = device.showerTemperature

        device.update_from_dict({})

        assert device.power is True
        assert device.energy == 10.2
        assert device.temperature == 42.0
        assert device.targetTemperature == 55.0
        assert device.showerTemperature == original_showers
        assert device.shabbat is True
        assert device.fixedTemperature is True

    def test_explicit_none_readings_clear_or_clamp_fields(self) -> None:
        device = Device(MAIN_SCREEN_HEATING)
        assert device.energy == 11.4
        assert device.temperature == 48.0
        assert device.targetTemperature == 60.0

        device.update_from_dict(
            {
                "Temperature": None,
                "Energy": None,
                "targetTemperature": None,
            }
        )

        assert device.temperature is None
        assert device.energy == 0
        assert device.targetTemperature == 20

    def test_explicit_none_boolean_flags_do_not_overwrite_existing_values(
        self,
    ) -> None:
        device = Device(
            {
                "Power": "ON",
                "Shabbat": "ON",
                "fixedTemperature": "ON",
            }
        )
        device.update_from_dict(
            {
                "Power": None,
                "Shabbat": None,
                "fixedTemperature": None,
                "Energy": True,
            }
        )

        assert device.power is True
        assert device.shabbat is True
        assert device.fixedTemperature is True
        assert device.energy == 0

    def test_estimated_target_time_valid_and_whitespace_stripped(self) -> None:
        device = Device({"Power": "ON", "estimatedTargetTime": "  15:45 \n"})
        assert device.estimatedTargetTime == "15:45"

    @pytest.mark.parametrize("raw_value", ["", "   ", "\t\n", None, 123, True, []])
    def test_estimated_target_time_invalid_or_empty_normalizes_to_none(
        self, raw_value: Any
    ) -> None:
        device = Device(
            {"Power": "ON", "estimatedTargetTime": DEFAULT_ESTIMATED_TARGET_TIME}
        )
        assert device.estimatedTargetTime == DEFAULT_ESTIMATED_TARGET_TIME

        device.update_from_dict({"estimatedTargetTime": raw_value})
        assert device.estimatedTargetTime is None

    def test_estimated_target_time_preserved_on_partial_update_while_power_on(
        self,
    ) -> None:
        device = Device(
            {"Power": "ON", "estimatedTargetTime": DEFAULT_ESTIMATED_TARGET_TIME}
        )
        device.update_from_dict({"Temperature": 50})
        assert device.power is True
        assert device.estimatedTargetTime == DEFAULT_ESTIMATED_TARGET_TIME

    def test_estimated_target_time_cleared_when_power_off_and_key_absent(
        self,
    ) -> None:
        device = Device(
            {"Power": "ON", "estimatedTargetTime": DEFAULT_ESTIMATED_TARGET_TIME}
        )
        assert device.estimatedTargetTime == DEFAULT_ESTIMATED_TARGET_TIME

        device.update_from_dict({"Power": "OFF"})
        assert device.power is False
        assert device.estimatedTargetTime is None
