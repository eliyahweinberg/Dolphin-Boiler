"""Unit tests for Dolphin API data models (User, Device, Timer, numeric helpers)."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.dolphin_boiler.API.models import (
    TIMER_ACTIVE_VALUE,
    TIMER_DAY_SEPARATOR,
    TIMER_DEFAULT_PASSTHROUGH_VALUE,
    TIMER_KEY_BEGIN_TIME,
    TIMER_KEY_DAY,
    TIMER_KEY_END_TIME,
    TIMER_KEY_ID,
    TIMER_KEY_IS_ACTIVE,
    TIMER_KEY_IS_ONCE,
    TIMER_KEY_IS_TARGET_ON_START,
    TIMER_KEY_IS_TEMPERATURE_REDUCTION,
    TIMER_KEY_LABEL,
    TIMER_KEY_MAX_SHOWERS,
    TIMER_KEY_QUANTITY,
    TIMER_KEY_TEMPERATURE,
    TIMER_KEY_TIME,
    TIMER_KEY_TRIGGER_THRESHOLD,
    Device,
    FixedTemperatureTimer,
    Timer,
    User,
    _to_float,
    _to_int,
)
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
            float("nan"),
            float("inf"),
            float("-inf"),
            "nan",
            "inf",
            "-inf",
            [],
            {},
            object(),
        ],
    )
    def test_invalid_conversions_return_none(self, value: Any) -> None:
        assert _to_float(value) is None


class TestToInt:
    """Tests for the _to_int conversion helper."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (0, 0),
            (42, 42),
            (-5, -5),
            ("0", 0),
            ("45", 45),
            (" 30 ", 30),
        ],
    )
    def test_valid_conversions(self, value: Any, expected: int) -> None:
        result = _to_int(value)
        assert type(result) is int
        assert result == expected

    @pytest.mark.parametrize(
        "value",
        [
            True,
            False,
            None,
            "",
            "   ",
            "45.5",
            "N/A",
            45.5,
            [],
            {},
            object(),
        ],
    )
    def test_invalid_conversions_return_none(self, value: Any) -> None:
        assert _to_int(value) is None


class TestTimer:
    """Tests for the Timer dataclass and from_dict parser."""

    def test_from_dict_full_recurring_timer(self) -> None:
        timer = Timer.from_dict(
            {
                "ID": " 101 ",
                "isActive": "1",
                "time": " 07:30:00 ",
                "day": "1, 3 , 5",
                "quantity": "45",
                "label": " Morning Shower ",
            }
        )

        assert timer == Timer(
            id="101",
            is_active=True,
            time="07:30:00",
            days=["1", "3", "5"],
            quantity=45,
            label="Morning Shower",
        )
        assert timer is not None
        assert timer.is_once is False

    def test_from_dict_once_timer_and_defaults(self) -> None:
        timer = Timer.from_dict(
            {
                "ID": 42,
                "isActive": "0",
                "time": "18:00:00",
                "day": "",
                "quantity": 30,
            }
        )

        assert timer == Timer(
            id="42",
            is_active=False,
            time="18:00:00",
            days=[],
            quantity=30,
            label="",
        )
        assert timer is not None
        assert timer.is_once is True

    def test_from_dict_minimal_keys(self) -> None:
        timer = Timer.from_dict({"ID": "1"})
        assert timer == Timer(
            id="1",
            is_active=False,
            time="",
            days=[],
            quantity=None,
            label="",
        )
        assert timer is not None
        assert timer.is_once is True

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"ID": None, "time": "07:00:00"},
            {"ID": "", "time": "07:00:00"},
            {"ID": "   ", "time": "07:00:00"},
            {"ID": True, "time": "07:00:00"},
            {"ID": False, "time": "07:00:00"},
            {"ID": 1.5, "time": "07:00:00"},
            {"ID": ["1"], "time": "07:00:00"},
            {"ID": {"nested": "1"}, "time": "07:00:00"},
        ],
    )
    def test_from_dict_missing_or_invalid_id_returns_none(
        self, payload: dict[str, Any]
    ) -> None:
        assert Timer.from_dict(payload) is None

    def test_from_dict_non_dict_returns_none(self) -> None:
        assert Timer.from_dict("not-a-dict") is None  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("raw_active", "expected"),
        [
            ("1", True),
            (" 1 ", True),
            (1, True),
            (True, True),
            ("0", False),
            (0, False),
            (False, False),
            (None, False),
            ("", False),
            ("true", False),
            (["1"], False),
            ({"active": "1"}, False),
        ],
    )
    def test_from_dict_is_active_variants(
        self, raw_active: Any, expected: bool
    ) -> None:
        timer = Timer.from_dict({"ID": "1", "isActive": raw_active})
        assert timer is not None
        assert timer.is_active is expected

    @pytest.mark.parametrize(
        ("raw_day", "expected_days", "expected_once"),
        [
            ("", [], True),
            ("  , , ", [], True),
            (None, [], True),
            (True, [], True),
            (False, [], True),
            (["1", "2"], [], True),
            ({"day": "1"}, [], True),
            (1.5, [], True),
            ("Sun", ["Sun"], False),
            ("Sun, Mon , Tue", ["Sun", "Mon", "Tue"], False),
            (0, ["0"], False),
        ],
    )
    def test_from_dict_day_parsing_and_is_once(
        self, raw_day: Any, expected_days: list[str], expected_once: bool
    ) -> None:
        timer = Timer.from_dict({"ID": "1", "day": raw_day})
        assert timer is not None
        assert timer.days == expected_days
        assert timer.is_once is expected_once

    @pytest.mark.parametrize(
        ("raw_quantity", "expected"),
        [
            (60, 60),
            (0, 0),
            ("60", 60),
            (" 15 ", 15),
            (None, None),
            ("", None),
            ("abc", None),
            ("45.5", None),
            (45.5, None),
            (True, None),
            (False, None),
        ],
    )
    def test_from_dict_quantity_parsing(
        self, raw_quantity: Any, expected: int | None
    ) -> None:
        timer = Timer.from_dict({"ID": "1", "quantity": raw_quantity})
        assert timer is not None
        assert timer.quantity == expected

    @pytest.mark.parametrize(
        "bad_value",
        [None, True, False, 1.5, ["07:00"], {"v": "x"}, object()],
    )
    def test_from_dict_bool_or_non_scalar_time_and_label_normalize_to_empty(
        self, bad_value: Any
    ) -> None:
        timer = Timer.from_dict({"ID": "7", "time": bad_value, "label": bad_value})
        assert timer is not None
        assert timer.time == ""
        assert timer.label == ""

    def test_dataclass_default_label_and_is_once(self) -> None:
        once_timer = Timer(
            id="1", is_active=True, time="08:00:00", days=[], quantity=20
        )
        assert once_timer.label == ""
        assert once_timer.is_once is True

        recurring_timer = Timer(
            id="2", is_active=False, time="08:00:00", days=["1"], quantity=None
        )
        assert recurring_timer.is_once is False

    def test_timer_protocol_constants_and_from_dict_alignment(self) -> None:
        assert TIMER_KEY_ID == "ID"
        assert TIMER_KEY_IS_ACTIVE == "isActive"
        assert TIMER_KEY_TIME == "time"
        assert TIMER_KEY_DAY == "day"
        assert TIMER_KEY_QUANTITY == "quantity"
        assert TIMER_KEY_LABEL == "label"
        assert TIMER_ACTIVE_VALUE == "1"
        assert TIMER_DAY_SEPARATOR == ","

        payload = {
            TIMER_KEY_ID: "99",
            TIMER_KEY_IS_ACTIVE: TIMER_ACTIVE_VALUE,
            TIMER_KEY_TIME: "07:15:00",
            TIMER_KEY_DAY: f"Sun{TIMER_DAY_SEPARATOR}Tue",
            TIMER_KEY_QUANTITY: "40",
            TIMER_KEY_LABEL: "Morning",
        }
        assert Timer.from_dict(payload) == Timer(
            id="99",
            is_active=True,
            time="07:15:00",
            days=["Sun", "Tue"],
            quantity=40,
            label="Morning",
        )


class TestFixedTemperatureTimer:
    """Tests for FixedTemperatureTimer dataclass and from_dict parser."""

    def test_from_dict_full_recurring_timer(self) -> None:
        timer = FixedTemperatureTimer.from_dict(
            {
                "ID": " 201 ",
                "isActive": "1",
                "beginTime": " 07:00 ",
                "endTime": " 08:30 ",
                "day": "Sun, Tue , Thu",
                "isOnce": "0",
                "isTargetOnStart": "1",
                "triggerThreshold": "5",
                "temperature": "52",
                "label": " Morning Heat ",
            }
        )

        assert timer == FixedTemperatureTimer(
            id="201",
            is_active=True,
            begin_time="07:00",
            end_time="08:30",
            days=["Sun", "Tue", "Thu"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=5,
            temperature=52,
            label="Morning Heat",
        )

    def test_from_dict_is_once_preserves_seven_day_list(self) -> None:
        timer = FixedTemperatureTimer.from_dict(
            {
                "ID": 55,
                "isActive": "1",
                "beginTime": "06:30",
                "endTime": "06:31",
                "day": "Sun,Mon,Tue,Wed,Thu,Fri,Sat",
                "isOnce": "1",
                "isTargetOnStart": "1",
                "triggerThreshold": 0,
                "temperature": 50,
            }
        )

        assert timer is not None
        assert timer.id == "55"
        assert timer.is_once is True
        assert timer.days == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]

    def test_from_dict_minimal_keys(self) -> None:
        timer = FixedTemperatureTimer.from_dict({"ID": "9"})

        assert timer == FixedTemperatureTimer(
            id="9",
            is_active=False,
            begin_time="",
            end_time="",
            days=[],
            is_once=False,
            is_target_on_start=False,
            trigger_threshold=0,
            temperature=None,
            label="",
        )

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"ID": None, "beginTime": "07:00"},
            {"ID": "", "beginTime": "07:00"},
            {"ID": "   ", "beginTime": "07:00"},
            {"ID": True, "beginTime": "07:00"},
            {"ID": False, "beginTime": "07:00"},
            {"ID": 1.5, "beginTime": "07:00"},
            {"ID": ["1"], "beginTime": "07:00"},
            {"ID": {"nested": "1"}, "beginTime": "07:00"},
        ],
    )
    def test_from_dict_missing_or_invalid_id_returns_none(
        self, payload: dict[str, Any]
    ) -> None:
        assert FixedTemperatureTimer.from_dict(payload) is None

    def test_from_dict_non_dict_returns_none(self) -> None:
        assert FixedTemperatureTimer.from_dict("not-a-dict") is None  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("field", "attr", "raw_value", "expected"),
        [
            ("isActive", "is_active", "1", True),
            ("isActive", "is_active", " 1 ", True),
            ("isActive", "is_active", 1, True),
            ("isActive", "is_active", True, True),
            ("isActive", "is_active", "0", False),
            ("isActive", "is_active", 0, False),
            ("isActive", "is_active", False, False),
            ("isActive", "is_active", None, False),
            ("isActive", "is_active", "true", False),
            ("isTargetOnStart", "is_target_on_start", "1", True),
            ("isTargetOnStart", "is_target_on_start", 1, True),
            ("isTargetOnStart", "is_target_on_start", True, True),
            ("isTargetOnStart", "is_target_on_start", "0", False),
            ("isTargetOnStart", "is_target_on_start", 0, False),
            ("isTargetOnStart", "is_target_on_start", False, False),
            ("isTargetOnStart", "is_target_on_start", None, False),
            ("isTargetOnStart", "is_target_on_start", "yes", False),
            ("isOnce", "is_once", "1", True),
            ("isOnce", "is_once", True, True),
            ("isOnce", "is_once", "0", False),
            ("isOnce", "is_once", False, False),
            ("isOnce", "is_once", None, False),
        ],
    )
    def test_from_dict_boolean_flag_variants(
        self, field: str, attr: str, raw_value: Any, expected: bool
    ) -> None:
        timer = FixedTemperatureTimer.from_dict({"ID": "1", field: raw_value})
        assert timer is not None
        assert getattr(timer, attr) is expected

    @pytest.mark.parametrize(
        ("raw_threshold", "expected"),
        [
            (0, 0),
            (10, 10),
            ("15", 15),
            (" 20 ", 20),
            (None, 0),
            ("", 0),
            ("abc", 0),
            ("4.5", 0),
            (4.5, 0),
            (True, 0),
            (False, 0),
        ],
    )
    def test_from_dict_trigger_threshold_parsing_and_fallback(
        self, raw_threshold: Any, expected: int
    ) -> None:
        timer = FixedTemperatureTimer.from_dict(
            {"ID": "1", "triggerThreshold": raw_threshold}
        )
        assert timer is not None
        assert timer.trigger_threshold == expected

    @pytest.mark.parametrize(
        ("raw_temperature", "expected"),
        [
            (55, 55),
            (" 48 ", 48),
            (None, None),
            ("", None),
            ("abc", None),
            ("50.5", None),
            (50.5, None),
            (True, None),
            (False, None),
        ],
    )
    def test_from_dict_temperature_parsing(
        self, raw_temperature: Any, expected: int | None
    ) -> None:
        timer = FixedTemperatureTimer.from_dict(
            {"ID": "1", "temperature": raw_temperature}
        )
        assert timer is not None
        assert timer.temperature == expected

    def test_fixed_timer_defaults_for_passthrough_fields(self) -> None:
        timer = FixedTemperatureTimer(
            id="10",
            is_active=True,
            begin_time="07:00",
            end_time="08:00",
            days=["Sun"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=2,
            temperature=50,
        )
        assert timer.is_temperature_reduction == "0"
        assert timer.max_showers == "0"

    @pytest.mark.parametrize(
        ("field", "attr"),
        [
            ("isTemperatureReduction", "is_temperature_reduction"),
            ("maxShowers", "max_showers"),
        ],
    )
    @pytest.mark.parametrize(
        ("raw_value", "expected"),
        [
            ("0", "0"),
            ("1", "1"),
            (" 3 ", "3"),
            ("1.5", "1.5"),
            (0, "0"),
            (1, "1"),
            (4, "4"),
            (3.0, "3"),
            (1.5, "1.5"),
            (True, "1"),
            (False, "0"),
            (None, "0"),
            ("", "0"),
            ("   ", "0"),
            (float("nan"), "0"),
            (float("inf"), "0"),
            (float("-inf"), "0"),
            ([], "0"),
            ({}, "0"),
        ],
    )
    def test_from_dict_passthrough_field_parsing(
        self, field: str, attr: str, raw_value: Any, expected: str
    ) -> None:
        timer = FixedTemperatureTimer.from_dict({"ID": "1", field: raw_value})
        assert timer is not None
        value = getattr(timer, attr)
        assert type(value) is str
        assert value == expected

    def test_fixed_timer_protocol_constants(self) -> None:
        assert TIMER_KEY_BEGIN_TIME == "beginTime"
        assert TIMER_KEY_END_TIME == "endTime"
        assert TIMER_KEY_IS_ONCE == "isOnce"
        assert TIMER_KEY_IS_TARGET_ON_START == "isTargetOnStart"
        assert TIMER_KEY_IS_TEMPERATURE_REDUCTION == "isTemperatureReduction"
        assert TIMER_KEY_MAX_SHOWERS == "maxShowers"
        assert TIMER_KEY_TRIGGER_THRESHOLD == "triggerThreshold"
        assert TIMER_KEY_TEMPERATURE == "temperature"
        assert TIMER_DEFAULT_PASSTHROUGH_VALUE == "0"

        payload = {
            TIMER_KEY_ID: "300",
            TIMER_KEY_IS_ACTIVE: TIMER_ACTIVE_VALUE,
            TIMER_KEY_BEGIN_TIME: "08:00",
            TIMER_KEY_END_TIME: "09:00",
            TIMER_KEY_DAY: f"Mon{TIMER_DAY_SEPARATOR}Wed",
            TIMER_KEY_IS_ONCE: "0",
            TIMER_KEY_IS_TARGET_ON_START: "1",
            TIMER_KEY_IS_TEMPERATURE_REDUCTION: "1",
            TIMER_KEY_MAX_SHOWERS: "3",
            TIMER_KEY_TRIGGER_THRESHOLD: "3",
            TIMER_KEY_TEMPERATURE: "55",
            TIMER_KEY_LABEL: "Weekday",
        }
        assert FixedTemperatureTimer.from_dict(payload) == FixedTemperatureTimer(
            id="300",
            is_active=True,
            begin_time="08:00",
            end_time="09:00",
            days=["Mon", "Wed"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=3,
            temperature=55,
            label="Weekday",
            is_temperature_reduction="1",
            max_showers="3",
        )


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
        assert device.online is True
        assert device.power is False
        assert device.energy is None
        assert device.temperature is None
        assert device.targetTemperature is None
        assert device.last_target is None
        assert device.showerTemperature is None
        assert device.shabbat is False
        assert device.fixedTemperature is False
        assert device.estimatedTargetTime is None
        assert device.timers == {}
        assert device.is_fixed_temperature_enabled is False
        assert device.fixed_timers == {}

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
        assert device.timers == {}
        assert device.is_fixed_temperature_enabled is False
        assert device.fixed_timers == {}

    def test_timers_dict_is_isolated_per_device_and_preserved_on_update(self) -> None:
        first = Device()
        second = Device(make_main_screen_data())
        sample_timer = Timer(
            id="1", is_active=True, time="07:00:00", days=["1"], quantity=30
        )
        sample_fixed = FixedTemperatureTimer(
            id="f1",
            is_active=True,
            begin_time="07:00",
            end_time="08:00",
            days=["Sun"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=4,
            temperature=50,
        )
        first.timers["1"] = sample_timer
        first.fixed_timers["f1"] = sample_fixed
        first.is_fixed_temperature_enabled = True

        assert second.timers == {}
        assert second.fixed_timers == {}
        assert second.is_fixed_temperature_enabled is False
        first.update_from_dict(MAIN_SCREEN_HEATING)
        assert first.timers == {"1": sample_timer}
        assert first.fixed_timers == {"f1": sample_fixed}
        assert first.is_fixed_temperature_enabled is True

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
        assert device.last_target == 60.0
        assert device.energy == 11.4

        returned = device.update_from_dict(MAIN_SCREEN_FALSY_ZEROS)

        assert returned is device
        assert device.energy == 0.0
        assert device.temperature is None
        assert device.targetTemperature is None
        # last_target preserves the last valid positive target.
        assert device.last_target == 60.0

    def test_negative_temperature_and_target_clear_to_none(self) -> None:
        device = Device({"Temperature": -5, "targetTemperature": -10, "Energy": 0})
        assert device.temperature is None
        assert device.targetTemperature is None
        assert device.last_target is None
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
        assert device.energy is None
        assert device.temperature is None
        assert device.targetTemperature is None
        assert device.last_target == 55.0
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
        assert device.energy is None
        assert device.targetTemperature is None
        assert device.last_target == 60.0

    def test_explicit_none_boolean_flags_clear_to_false(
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

        assert device.power is False
        assert device.shabbat is False
        assert device.fixedTemperature is False
        assert device.energy is None

    def test_omitted_transient_fields_clear_on_non_empty_update(self) -> None:
        device = Device(
            {
                "Power": "ON",
                "Energy": 12.5,
                "Temperature": 47,
                "targetTemperature": 60,
                "Shabbat": "ON",
                "estimatedTargetTime": DEFAULT_ESTIMATED_TARGET_TIME,
            }
        )
        assert device.shabbat is True
        assert device.energy == 12.5
        assert device.estimatedTargetTime == DEFAULT_ESTIMATED_TARGET_TIME

        device.update_from_dict({"Power": "ON", "Temperature": 48})

        assert device.power is True
        assert device.temperature == 48.0
        assert device.shabbat is False
        assert device.energy is None
        assert device.estimatedTargetTime is None

    @pytest.mark.parametrize(
        "bad_num", [float("nan"), float("inf"), float("-inf"), "nan", "inf"]
    )
    def test_non_finite_numeric_fields_rejected(self, bad_num: Any) -> None:
        device = Device(
            {
                "Energy": bad_num,
                "Temperature": bad_num,
                "targetTemperature": bad_num,
            }
        )
        assert device.energy is None
        assert device.temperature is None
        assert device.targetTemperature is None
        assert device.last_target is None

    def test_shower_temperature_helper(self) -> None:
        device = Device()
        assert device.shower_temperature(1) is None

        device.showerTemperature = [
            {"temp": 40},
            {"temp": "46.0"},
            {"temp": 52.5},
            "not-a-dict",  # type: ignore[list-item]
            {"temp": float("nan")},
            {"other": 60},
            {"temp": 0},
            {"temp": -5},
        ]
        assert device.shower_temperature(0) is None
        assert device.shower_temperature(-1) is None
        assert device.shower_temperature(1) == 40
        assert type(device.shower_temperature(1)) is int
        assert device.shower_temperature(2) == 46
        assert type(device.shower_temperature(2)) is int
        assert device.shower_temperature(3) == 52.5
        assert device.shower_temperature(4) is None
        assert device.shower_temperature(5) is None
        assert device.shower_temperature(6) is None
        assert device.shower_temperature(7) is None
        assert device.shower_temperature(8) is None
        assert device.shower_temperature(9) is None

    def test_shower_temperature_matches_explicit_drop_keys(self) -> None:
        device = Device(
            {
                "showerTemperature": [
                    {"drop": 3, "temp": 52},
                    {"drop": 1.0, "temp": "40.0"},
                    {"drop": "4", "temp": 60.5},
                ]
            }
        )
        assert device.shower_temperature(1) == 40
        assert type(device.shower_temperature(1)) is int
        assert device.shower_temperature(2) is None
        assert device.shower_temperature(3) == 52
        assert device.shower_temperature(4) == 60.5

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

    def test_estimated_target_time_cleared_when_key_absent_even_while_power_on(
        self,
    ) -> None:
        device = Device(
            {"Power": "ON", "estimatedTargetTime": DEFAULT_ESTIMATED_TARGET_TIME}
        )
        device.update_from_dict({"Power": "ON", "Temperature": 50})
        assert device.power is True
        assert device.estimatedTargetTime is None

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


def _device_with_drops(
    water: float | None,
    drops: list[Any] | None,
) -> Device:
    """Build a Device with a water temperature and showerTemperature list."""
    device = Device()
    device.temperature = water
    device.showerTemperature = (
        None if drops is None else [{"temp": drop} for drop in drops]
    )
    return device


@pytest.mark.parametrize(
    ("water", "drops", "expected"),
    [
        (41, [41, 50, 56, 65], 50),
        (64, [41, 50, 56, 65], 65),
        (65, [41, 50, 56, 65], None),
        (30, [65, 41, 56, 50], 41),
        (70, [41, 50, 56, 65], None),
        (50, None, None),
        (None, [41, 50, 56, 65], None),
        (30, [10, 19, 72, 90], None),
        (30, [10, 72, 45], 45),
    ],
)
def test_next_shower_temperature(
    water: float | None,
    drops: list[Any] | None,
    expected: float | None,
) -> None:
    """Next shower temperature is the lowest valid drop strictly above water."""
    device = _device_with_drops(water, drops)
    assert device.next_shower_temperature() == expected


def test_next_shower_temperature_is_whole_number_type() -> None:
    """Integral temperatures stay int so they serialise as whole numbers."""
    device = _device_with_drops(41, [41.0, 50.0])
    result = device.next_shower_temperature()
    assert result == 50
    assert isinstance(result, int)
