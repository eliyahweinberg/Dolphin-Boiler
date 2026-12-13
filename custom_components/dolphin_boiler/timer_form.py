"""Timer form defaults, formatting, validation, and schema builders."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import time as dt_time
from typing import Any, NamedTuple

import voluptuous as vol
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TimeSelector,
)
from homeassistant.util.unit_conversion import TemperatureConverter

from .API.models import FixedTemperatureTimer, Timer
from .const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TARGET_TIME_ONLY,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    DEGREE_SYMBOL,
    DROP_SWITCH_COUNT,
    MAX_TEMP,
    MAX_TRIGGER_THRESHOLD,
    MIN_TEMP,
    MIN_TRIGGER_THRESHOLD,
    SCHEDULE_DAYS_DAILY,
    SCHEDULE_DAYS_LIST_SEPARATOR,
    SCHEDULE_DAYS_ONCE,
    SCHEDULE_DAYS_RANGE_MIN_LENGTH,
    SCHEDULE_DAYS_RANGE_SEPARATOR,
    SHOWER_LABEL_PLURAL,
    SHOWER_LABEL_SINGULAR,
    SHOWER_SHORT_LABEL,
    TITLE_TEMP_SEPARATOR,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator
from .shower_counter import ShowerPortionTable

_DEFAULT_TIMER_TIME = "07:00:00"
_DEFAULT_TIMER_QUANTITY = 55
_DEFAULT_FIXED_TEMPERATURE = 50
_TIMER_KEY_SEPARATOR = "\x1f"
_TIME_SEPARATOR = ":"
_TIME_RANGE_SEPARATOR = "-"
_MINUTES_PER_HOUR = 60
_HOURS_PER_DAY = 24
_MINUTES_PER_DAY = _HOURS_PER_DAY * _MINUTES_PER_HOUR
_STRICT_TIME_PATTERN = re.compile(
    r"^(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$"
)
_FLEXIBLE_TIME_PATTERN = re.compile(
    r"^(?:[0-9]|[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$"
)
_VALID_DAYS_BY_LOWER = {day.lower(): day for day in VALID_TIMER_DAYS}
_DAY_INDEX_BY_LOWER = {day.lower(): idx for idx, day in enumerate(VALID_TIMER_DAYS)}


class TimerChoice(NamedTuple):
    """Selectable timer entry for edit and delete dropdowns."""

    key: str
    device_name: str
    timer_id: str
    label: str
    is_fixed: bool = False


class ValidatedTimerInput(NamedTuple):
    """Validated timer form values."""

    time: str
    days: list[str]
    is_once: bool
    quantity: int


class ValidatedFixedTimerInput(NamedTuple):
    """Validated fixed-temperature timer form values."""

    begin_time: str
    end_time: str
    days: list[str]
    is_once: bool
    temperature: int
    trigger_threshold: int
    preheat_for_start_time: bool


@dataclass
class TimerFormDefaults:
    """Form default values shared across add and edit timer steps."""

    time: Any
    days: Any
    is_once: bool
    quantity: Any

    @classmethod
    def default(cls) -> TimerFormDefaults:
        """Return defaults for creating a new timer."""
        return cls(
            time=_DEFAULT_TIMER_TIME,
            days=[],
            is_once=False,
            quantity=_DEFAULT_TIMER_QUANTITY,
        )

    @classmethod
    def from_timer(cls, timer: Timer) -> TimerFormDefaults:
        """Return defaults populated from an existing Timer."""
        parsed_quantity = _parse_int_in_range(timer.quantity, 1, MAX_TEMP)
        return cls(
            time=normalize_selector_time(timer.time),
            days=_parse_days_input(timer.days),
            is_once=timer.is_once,
            quantity=(
                parsed_quantity
                if parsed_quantity is not None
                else _DEFAULT_TIMER_QUANTITY
            ),
        )

    def with_user_input(self, user_input: Mapping[str, Any]) -> TimerFormDefaults:
        """Return updated defaults preserving previously submitted values."""
        raw_days = user_input.get(ATTR_DAYS)
        return TimerFormDefaults(
            time=user_input.get(ATTR_TIME, self.time),
            days=raw_days if isinstance(raw_days, list) else [],
            is_once=bool(user_input.get(ATTR_IS_ONCE, False)),
            quantity=user_input.get(ATTR_QUANTITY, self.quantity),
        )


@dataclass
class FixedTimerFormDefaults:
    """Form default values shared across add and edit fixed-temperature timer steps."""

    begin_time: Any
    end_time: Any
    target_time_only: bool
    days: Any
    is_once: bool
    temperature: Any
    trigger_threshold: Any
    preheat_for_start_time: bool

    @classmethod
    def default(cls) -> FixedTimerFormDefaults:
        """Return defaults for creating a new fixed-temperature timer."""
        return cls(
            begin_time=_DEFAULT_TIMER_TIME,
            end_time=vol.UNDEFINED,
            target_time_only=False,
            days=[],
            is_once=False,
            temperature=_DEFAULT_FIXED_TEMPERATURE,
            trigger_threshold=MIN_TRIGGER_THRESHOLD,
            preheat_for_start_time=True,
        )

    @classmethod
    def from_timer(cls, timer: FixedTemperatureTimer) -> FixedTimerFormDefaults:
        """Return defaults populated from an existing FixedTemperatureTimer."""
        target_only = (
            is_one_minute_window(timer.begin_time, timer.end_time)
            and timer.is_target_on_start
        )
        parsed_temp = _parse_int_in_range(timer.temperature, MIN_TEMP, MAX_TEMP)
        parsed_threshold = _parse_int_in_range(
            timer.trigger_threshold, MIN_TRIGGER_THRESHOLD, MAX_TRIGGER_THRESHOLD
        )
        end_time: Any = (
            vol.UNDEFINED if target_only else normalize_selector_time(timer.end_time)
        )
        return cls(
            begin_time=normalize_selector_time(timer.begin_time),
            end_time=end_time,
            target_time_only=target_only,
            days=_parse_days_input(timer.days),
            is_once=timer.is_once,
            temperature=(
                parsed_temp if parsed_temp is not None else _DEFAULT_FIXED_TEMPERATURE
            ),
            trigger_threshold=(
                parsed_threshold
                if parsed_threshold is not None
                else MIN_TRIGGER_THRESHOLD
            ),
            preheat_for_start_time=timer.is_target_on_start,
        )

    def with_user_input(
        self, user_input: Mapping[str, Any]
    ) -> FixedTimerFormDefaults:
        """Return updated defaults preserving previously submitted values."""
        raw_days = user_input.get(ATTR_DAYS)
        raw_end = user_input.get(ATTR_END_TIME)
        end_time: Any = (
            vol.UNDEFINED
            if raw_end is None or (isinstance(raw_end, str) and not raw_end.strip())
            else raw_end
        )
        return FixedTimerFormDefaults(
            begin_time=user_input.get(ATTR_BEGIN_TIME, self.begin_time),
            end_time=end_time,
            target_time_only=bool(user_input.get(ATTR_TARGET_TIME_ONLY, False)),
            days=raw_days if isinstance(raw_days, list) else [],
            is_once=bool(user_input.get(ATTR_IS_ONCE, False)),
            temperature=user_input.get(ATTR_TEMPERATURE, self.temperature),
            trigger_threshold=user_input.get(
                ATTR_TRIGGER_THRESHOLD, self.trigger_threshold
            ),
            preheat_for_start_time=bool(
                user_input.get(ATTR_PREHEAT_FOR_START_TIME, True)
            ),
        )


def _parse_flexible_time_parts(raw_time: Any) -> tuple[int, int, int] | None:
    """Parse H:MM / HH:MM / H:MM:SS / HH:MM:SS into (hour, minute, second)."""
    if not isinstance(raw_time, str):
        return None
    cleaned = raw_time.strip()
    if not _FLEXIBLE_TIME_PATTERN.fullmatch(cleaned):
        return None
    parts = cleaned.split(_TIME_SEPARATOR)
    hour = int(parts[0])
    minute = int(parts[1])
    second = int(parts[2]) if len(parts) == 3 else 0
    return hour, minute, second


def normalize_selector_time(raw_time: str) -> str:
    """Normalize a stored timer time string to HH:MM:SS for TimeSelector."""
    parsed = _parse_flexible_time_parts(raw_time)
    if parsed is None:
        return _DEFAULT_TIMER_TIME
    hour, minute, second = parsed
    return f"{hour:02d}:{minute:02d}:{second:02d}"


def add_one_minute(time_str: str) -> str:
    """Add one minute to H:MM / HH:MM / HH:MM:SS, wrapping 23:59 to 00:00."""
    parsed = _parse_flexible_time_parts(time_str)
    if parsed is None:
        raise ValueError(f"Invalid time string: {time_str!r}")
    hour, minute, _ = parsed
    total_minutes = (hour * _MINUTES_PER_HOUR + minute + 1) % _MINUTES_PER_DAY
    next_hour, next_minute = divmod(total_minutes, _MINUTES_PER_HOUR)
    return f"{next_hour:02d}:{next_minute:02d}"


def is_one_minute_window(begin_time: str, end_time: str) -> bool:
    """Return True iff both times parse cleanly and end_time is begin_time + 1 min."""
    if _parse_flexible_time_parts(begin_time) is None:
        return False
    end_parsed = _parse_flexible_time_parts(end_time)
    if end_parsed is None:
        return False
    end_hhmm = f"{end_parsed[0]:02d}:{end_parsed[1]:02d}"
    return end_hhmm == add_one_minute(begin_time)


def format_timer_time(raw_time: str) -> str:
    """Format a timer time string as HH:MM for human-readable labels."""
    cleaned = raw_time.strip()
    parts = cleaned.split(_TIME_SEPARATOR)
    if len(parts) in (2, 3) and parts[0].isascii() and parts[0].isdigit():
        return f"{parts[0].zfill(2)}:{parts[1]}"
    return cleaned or "--:--"


def format_temperature_display(
    celsius_temp: int | float,
    temperature_unit: str = UnitOfTemperature.CELSIUS,
) -> str:
    """Format a Celsius temperature in HA's unit using only the degree symbol."""
    if temperature_unit == UnitOfTemperature.FAHRENHEIT:
        converted = round(
            TemperatureConverter.convert(
                float(celsius_temp),
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            )
        )
        return f"{converted}{DEGREE_SYMBOL}"
    display_temp: int | float = (
        int(celsius_temp)
        if isinstance(celsius_temp, float) and celsius_temp.is_integer()
        else celsius_temp
    )
    return f"{display_temp}{DEGREE_SYMBOL}"


def format_shower_label(count: int | float, *, short: bool = False) -> str:
    """Format a shower count with noun (e.g. '1.3 Showers' or '1.3shw')."""
    if short:
        return f"{count}{SHOWER_SHORT_LABEL}"
    noun = SHOWER_LABEL_SINGULAR if count == 1 else SHOWER_LABEL_PLURAL
    return f"{count} {noun}"


def _resolve_schedule_degrees_and_showers(
    quantity: int | None,
    shower_table: ShowerPortionTable | None,
) -> tuple[int | None, int | float | None]:
    """Resolve a schedule quantity to both Celsius degrees and shower count."""
    if quantity is None:
        return None, None
    if 1 <= quantity <= DROP_SWITCH_COUNT:
        degrees = (
            shower_table.get_degrees(quantity) if shower_table is not None else None
        )
        return degrees, quantity
    showers = shower_table.get_showers(quantity) if shower_table is not None else None
    return quantity, showers


def _ordered_day_indices(days: Sequence[str]) -> list[int]:
    """Return sorted unique canonical weekday indices for valid day names."""
    indices = {
        idx
        for day in days
        if (idx := _DAY_INDEX_BY_LOWER.get(day.strip().lower())) is not None
    }
    return sorted(indices)


def _group_consecutive_indices(indices: list[int]) -> list[tuple[int, int]]:
    """Group sorted weekday indices into contiguous (start, end) runs."""
    if not indices:
        return []
    groups: list[tuple[int, int]] = []
    start = end = indices[0]
    for idx in indices[1:]:
        if idx == end + 1:
            end = idx
        else:
            groups.append((start, end))
            start = end = idx
    groups.append((start, end))
    return groups


def _format_day_run(start_idx: int, end_idx: int) -> str:
    """Format a contiguous weekday run as a range (3+) or ', '-separated list."""
    run_length = end_idx - start_idx + 1
    if run_length >= SCHEDULE_DAYS_RANGE_MIN_LENGTH:
        return (
            f"{VALID_TIMER_DAYS[start_idx]}"
            f"{SCHEDULE_DAYS_RANGE_SEPARATOR}"
            f"{VALID_TIMER_DAYS[end_idx]}"
        )
    return SCHEDULE_DAYS_LIST_SEPARATOR.join(
        VALID_TIMER_DAYS[idx] for idx in range(start_idx, end_idx + 1)
    )


def format_schedule_days(days: Sequence[str], *, is_once: bool) -> str:
    """Format schedule days into a compact 3-letter summary

    (e.g. 'Sun-Thu', 'Fri, Sat').
    """
    if is_once:
        return SCHEDULE_DAYS_ONCE
    indices = _ordered_day_indices(days)
    if not indices:
        return ""
    if len(indices) == len(VALID_TIMER_DAYS):
        return SCHEDULE_DAYS_DAILY
    groups = _group_consecutive_indices(indices)
    return SCHEDULE_DAYS_LIST_SEPARATOR.join(
        _format_day_run(start_idx, end_idx) for start_idx, end_idx in groups
    )


def _assemble_schedule_summary(
    *,
    time_label: str,
    degrees: int | None,
    showers: int | float | None,
    days: Sequence[str],
    is_once: bool,
    temperature_unit: str,
    short_showers: bool,
    fallback: str,
) -> str:
    """Assemble '<time> <showers> <days> · <temp>°' from resolved schedule parts."""
    days_label = format_schedule_days(days, is_once=is_once)

    main_parts: list[str] = []
    if time_label:
        main_parts.append(time_label)
    if showers is not None:
        main_parts.append(format_shower_label(showers, short=short_showers))
    if days_label:
        main_parts.append(days_label)

    main_text = " ".join(main_parts)
    temp_text = (
        format_temperature_display(degrees, temperature_unit)
        if degrees is not None
        else ""
    )

    if main_text and temp_text:
        return f"{main_text}{TITLE_TEMP_SEPARATOR}{temp_text}"
    return main_text or temp_text or fallback


def _format_fixed_timer_time(begin_time: str, end_time: str) -> str:
    """Format fixed-timer begin/end times as HH:MM or HH:MM-HH:MM."""
    has_begin = bool(begin_time.strip())
    has_end = bool(end_time.strip())
    if has_begin and has_end:
        if is_one_minute_window(begin_time, end_time):
            return format_timer_time(begin_time)
        return (
            f"{format_timer_time(begin_time)}"
            f"{_TIME_RANGE_SEPARATOR}"
            f"{format_timer_time(end_time)}"
        )
    if has_begin:
        return format_timer_time(begin_time)
    if has_end:
        return format_timer_time(end_time)
    return ""


def format_schedule_summary(
    timer: Timer,
    shower_table: ShowerPortionTable | None,
    *,
    temperature_unit: str = UnitOfTemperature.CELSIUS,
    short_showers: bool = False,
    fallback: str = "",
) -> str:
    """Format a schedule summary as '<time> <showers> <days> · <temp>°'."""
    time_label = format_timer_time(timer.time) if timer.time.strip() else ""
    degrees, showers = _resolve_schedule_degrees_and_showers(
        timer.quantity, shower_table
    )
    return _assemble_schedule_summary(
        time_label=time_label,
        degrees=degrees,
        showers=showers,
        days=timer.days,
        is_once=timer.is_once,
        temperature_unit=temperature_unit,
        short_showers=short_showers,
        fallback=fallback,
    )


def format_fixed_schedule_summary(
    timer: FixedTemperatureTimer,
    shower_table: ShowerPortionTable | None,
    *,
    temperature_unit: str = UnitOfTemperature.CELSIUS,
    short_showers: bool = False,
    fallback: str = "",
) -> str:
    """Format fixed-temp schedule summary as '<time> <showers> <days> · <temp>°'."""
    time_label = _format_fixed_timer_time(timer.begin_time, timer.end_time)
    degrees = timer.temperature
    showers = (
        shower_table.get_showers(degrees)
        if degrees is not None and shower_table is not None
        else None
    )
    return _assemble_schedule_summary(
        time_label=time_label,
        degrees=degrees,
        showers=showers,
        days=timer.days,
        is_once=timer.is_once,
        temperature_unit=temperature_unit,
        short_showers=short_showers,
        fallback=fallback,
    )


def format_timer_label(
    coordinator: UpdateCoordinator,
    device_name: str,
    timer: Timer | FixedTemperatureTimer,
    *,
    include_device: bool,
) -> str:
    """Build a human-readable label for a timer dropdown option."""
    temperature_unit = coordinator.hass.config.units.temperature_unit
    shower_table = coordinator.get_shower_portion_table(device_name)
    if isinstance(timer, FixedTemperatureTimer):
        summary = format_fixed_schedule_summary(
            timer,
            shower_table,
            temperature_unit=temperature_unit,
            short_showers=False,
            fallback="--:--",
        )
    else:
        summary = format_schedule_summary(
            timer,
            shower_table,
            temperature_unit=temperature_unit,
            short_showers=False,
            fallback="--:--",
        )
    if include_device:
        return f"{coordinator.get_device_name(device_name)} ({device_name}): {summary}"
    return summary


def collect_timer_choices(coordinator: UpdateCoordinator) -> list[TimerChoice]:
    """Collect TimerChoice entries for active-mode timers across devices."""
    if not coordinator.data:
        return []
    include_device = len(coordinator.data) > 1
    choices: list[TimerChoice] = []
    for device_name, device in coordinator.data.items():
        is_fixed = device.is_fixed_temperature_enabled
        timers: Mapping[str, Timer | FixedTemperatureTimer] = (
            device.fixed_timers if is_fixed else device.timers
        )
        for timer_id, timer in timers.items():
            mode_prefix = "fixed" if is_fixed else "regular"
            key = (
                f"{mode_prefix}{_TIMER_KEY_SEPARATOR}"
                f"{device_name}{_TIMER_KEY_SEPARATOR}{timer_id}"
            )
            label = format_timer_label(
                coordinator,
                device_name,
                timer,
                include_device=include_device,
            )
            choices.append(
                TimerChoice(key, device_name, timer_id, label, is_fixed=is_fixed)
            )
    return choices


def resolve_timer_choice(
    choices: list[TimerChoice], user_input: Mapping[str, Any]
) -> TimerChoice | None:
    """Resolve a submitted timer choice key to its TimerChoice entry."""
    selected_key = user_input.get(ATTR_SCHEDULE_ID)
    if not isinstance(selected_key, str):
        return None
    for choice in choices:
        if choice.key == selected_key:
            return choice
    return None


def _validate_time_input(raw_time: Any) -> str | None:
    """Validate HH:MM or HH:MM:SS time input (00-23, 00-59, ASCII digits)."""
    if isinstance(raw_time, dt_time):
        return raw_time.strftime("%H:%M:%S")
    if not isinstance(raw_time, str):
        return None
    cleaned = raw_time.strip()
    if not _STRICT_TIME_PATTERN.fullmatch(cleaned):
        return None
    return cleaned


def _parse_days_input(raw_days: Any) -> list[str]:
    """Normalize and deduplicate valid timer weekday names from form input."""
    days: list[str] = []
    if not isinstance(raw_days, list):
        return days
    for day in raw_days:
        if isinstance(day, str):
            normalized = _VALID_DAYS_BY_LOWER.get(day.strip().lower())
            if normalized is not None and normalized not in days:
                days.append(normalized)
    return days


def _parse_int_in_range(
    raw_value: Any, min_value: int, max_value: int
) -> int | None:
    """Validate an integer (excluding bools) within [min_value, max_value]."""
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, float) and raw_value.is_integer():
        value = int(raw_value)
    elif isinstance(raw_value, int):
        value = raw_value
    else:
        return None
    return value if min_value <= value <= max_value else None


def _validate_days_and_once(
    user_input: Mapping[str, Any],
) -> tuple[list[str], bool] | str:
    """Validate schedule days and is_once flag, returning error key on failure."""
    days = _parse_days_input(user_input.get(ATTR_DAYS, []))
    is_once = bool(user_input.get(ATTR_IS_ONCE, False))
    if not is_once and not days:
        return "days_required"
    return days, is_once


def validate_timer_input(
    user_input: Mapping[str, Any],
) -> ValidatedTimerInput | str:
    """Validate timer form fields; return ValidatedTimerInput or error key."""
    time_str = _validate_time_input(user_input.get(ATTR_TIME))
    if time_str is None:
        return "invalid_time"

    days_result = _validate_days_and_once(user_input)
    if isinstance(days_result, str):
        return days_result
    days, is_once = days_result

    quantity = _parse_int_in_range(user_input.get(ATTR_QUANTITY), 1, MAX_TEMP)
    if quantity is None:
        return "invalid_quantity"

    return ValidatedTimerInput(time_str, days, is_once, quantity)


def _validate_fixed_timer_window(
    user_input: Mapping[str, Any], begin_time: str
) -> tuple[str, bool] | str:
    """Validate target_time_only, end_time, and preheat_for_start_time for fixed timers."""
    if bool(user_input.get(ATTR_TARGET_TIME_ONLY, False)):
        return add_one_minute(begin_time), True

    raw_end = user_input.get(ATTR_END_TIME)
    if raw_end is None or (isinstance(raw_end, str) and not raw_end.strip()):
        return "end_time_required"
    validated_end = _validate_time_input(raw_end)
    if validated_end is None:
        return "invalid_end_time"
    begin_parts = _parse_flexible_time_parts(begin_time)
    end_parts = _parse_flexible_time_parts(validated_end)
    if (
        begin_parts is not None
        and end_parts is not None
        and begin_parts[:2] == end_parts[:2]
    ):
        return "same_begin_end_time"
    return validated_end, bool(user_input.get(ATTR_PREHEAT_FOR_START_TIME, True))


def validate_fixed_timer_input(
    user_input: Mapping[str, Any],
) -> ValidatedFixedTimerInput | str:
    """Validate fixed-temperature timer form fields or return an error key."""
    begin_time = _validate_time_input(user_input.get(ATTR_BEGIN_TIME))
    if begin_time is None:
        return "invalid_begin_time"

    window_result = _validate_fixed_timer_window(user_input, begin_time)
    if isinstance(window_result, str):
        return window_result
    end_time, preheat_for_start_time = window_result

    days_result = _validate_days_and_once(user_input)
    if isinstance(days_result, str):
        return days_result
    days, is_once = days_result

    temperature = _parse_int_in_range(
        user_input.get(ATTR_TEMPERATURE), MIN_TEMP, MAX_TEMP
    )
    if temperature is None:
        return "invalid_temperature"

    trigger_threshold = _parse_int_in_range(
        user_input.get(ATTR_TRIGGER_THRESHOLD),
        MIN_TRIGGER_THRESHOLD,
        MAX_TRIGGER_THRESHOLD,
    )
    if trigger_threshold is None:
        return "invalid_trigger_threshold"

    return ValidatedFixedTimerInput(
        begin_time,
        end_time,
        days,
        is_once,
        temperature,
        trigger_threshold,
        preheat_for_start_time,
    )


def _build_days_and_once_fields(days: Any, is_once: bool) -> dict[Any, Any]:
    """Return shared days and run-once voluptuous schema fields."""
    return {
        vol.Optional(ATTR_DAYS, default=days): SelectSelector(
            SelectSelectorConfig(
                options=list(VALID_TIMER_DAYS),
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        ),
        vol.Optional(ATTR_IS_ONCE, default=is_once): BooleanSelector(),
    }


def _build_device_select_selector(
    coordinator: UpdateCoordinator, device_names: list[str]
) -> SelectSelector:
    """Return a dropdown SelectSelector for choosing a Dolphin device."""
    device_options = [
        SelectOptionDict(
            value=dev,
            label=f"{coordinator.get_device_name(dev)} ({dev})",
        )
        for dev in device_names
    ]
    return SelectSelector(
        SelectSelectorConfig(
            options=device_options,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def _build_add_schema_with_optional_device(
    coordinator: UpdateCoordinator,
    device_names: list[str],
    default_device: str,
    timer_fields: dict[Any, Any],
) -> vol.Schema:
    """Prepend a device selector when multiple devices share the add form."""
    fields: dict[Any, Any] = {}
    if len(device_names) > 1:
        fields[vol.Required(ATTR_DEVICE_NAME, default=default_device)] = (
            _build_device_select_selector(coordinator, device_names)
        )
    fields.update(timer_fields)
    return vol.Schema(fields)


def build_timer_fields_schema(defaults: TimerFormDefaults) -> dict[Any, Any]:
    """Return voluptuous schema fields shared by add and edit timer forms."""
    return {
        vol.Required(ATTR_TIME, default=defaults.time): TimeSelector(),
        **_build_days_and_once_fields(defaults.days, defaults.is_once),
        vol.Required(ATTR_QUANTITY, default=defaults.quantity): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=MAX_TEMP,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
    }


def build_fixed_timer_fields_schema(
    defaults: FixedTimerFormDefaults,
) -> dict[Any, Any]:
    """Return voluptuous schema fields shared by add and edit fixed-temp forms."""
    return {
        vol.Required(ATTR_BEGIN_TIME, default=defaults.begin_time): TimeSelector(),
        vol.Optional(ATTR_END_TIME, default=defaults.end_time): TimeSelector(),
        vol.Optional(
            ATTR_TARGET_TIME_ONLY, default=defaults.target_time_only
        ): BooleanSelector(),
        **_build_days_and_once_fields(defaults.days, defaults.is_once),
        vol.Required(ATTR_TEMPERATURE, default=defaults.temperature): NumberSelector(
            NumberSelectorConfig(
                min=MIN_TEMP,
                max=MAX_TEMP,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(
            ATTR_TRIGGER_THRESHOLD, default=defaults.trigger_threshold
        ): NumberSelector(
            NumberSelectorConfig(
                min=MIN_TRIGGER_THRESHOLD,
                max=MAX_TRIGGER_THRESHOLD,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Optional(
            ATTR_PREHEAT_FOR_START_TIME, default=defaults.preheat_for_start_time
        ): BooleanSelector(),
    }


def build_add_timer_schema(
    coordinator: UpdateCoordinator,
    device_names: list[str],
    default_device: str,
    defaults: TimerFormDefaults,
) -> vol.Schema:
    """Build voluptuous schema for the add_timer form."""
    return _build_add_schema_with_optional_device(
        coordinator, device_names, default_device, build_timer_fields_schema(defaults)
    )


def build_add_fixed_timer_schema(
    coordinator: UpdateCoordinator,
    device_names: list[str],
    default_device: str,
    defaults: FixedTimerFormDefaults,
) -> vol.Schema:
    """Build voluptuous schema for the add_fixed_schedule form."""
    return _build_add_schema_with_optional_device(
        coordinator,
        device_names,
        default_device,
        build_fixed_timer_fields_schema(defaults),
    )


def build_device_select_schema(
    coordinator: UpdateCoordinator,
    device_names: list[str],
    *,
    default: Any = vol.UNDEFINED,
) -> vol.Schema:
    """Build voluptuous schema for selecting a device before adding a schedule."""
    return vol.Schema(
        {
            vol.Required(ATTR_DEVICE_NAME, default=default): (
                _build_device_select_selector(coordinator, device_names)
            )
        }
    )


def build_timer_select_schema(
    choices: list[TimerChoice],
    *,
    default: Any = vol.UNDEFINED,
) -> vol.Schema:
    """Build voluptuous schema for selecting an existing timer."""
    options = [
        SelectOptionDict(value=choice.key, label=choice.label) for choice in choices
    ]
    return vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE_ID, default=default): SelectSelector(
                SelectSelectorConfig(
                    options=options,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )
