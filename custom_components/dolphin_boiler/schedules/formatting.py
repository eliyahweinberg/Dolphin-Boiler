"""Pure formatting and time-parsing helpers for Dolphin boiler schedules."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.util.unit_conversion import TemperatureConverter

from ..const import (
    DEGREE_SYMBOL,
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

DEFAULT_TIMER_TIME = "07:00:00"

# Arbitrary calendar date used only to perform wrapping time arithmetic via datetime.
_ANCHOR_DATE = date(2000, 1, 1)
_ONE_MINUTE = timedelta(minutes=1)
_TIME_SEPARATOR = ":"
_DAY_INDEX_BY_LOWER = {day.lower(): idx for idx, day in enumerate(VALID_TIMER_DAYS)}


def parse_time(
    raw_time: Any,
    *,
    allow_single_digit_hour: bool = True,
) -> dt_time | None:
    """Parse H:MM / HH:MM / H:MM:SS / HH:MM:SS into a datetime.time or None."""
    if isinstance(raw_time, dt_time):
        return raw_time
    if not isinstance(raw_time, str):
        return None

    cleaned = raw_time.strip()
    if not cleaned.isascii():
        return None

    if (
        allow_single_digit_hour
        and len(cleaned) in (4, 7)
        and cleaned[1] == _TIME_SEPARATOR
        and cleaned[0].isdigit()
    ):
        normalized = f"0{cleaned}"
    else:
        normalized = cleaned

    if len(normalized) not in (5, 8) or normalized[2] != _TIME_SEPARATOR:
        return None
    if not (normalized[:2].isdigit() and normalized[3:5].isdigit()):
        return None
    # Reject 24:00 / 24:00:00 because dt_time.fromisoformat accepts ISO 8601 hour 24.
    if int(normalized[:2]) > 23:
        return None
    if len(normalized) == 8 and (
        normalized[5] != _TIME_SEPARATOR or not normalized[6:8].isdigit()
    ):
        return None

    try:
        return dt_time.fromisoformat(normalized)
    except ValueError:
        return None


def normalize_selector_time(raw_time: str) -> str:
    """Normalize a stored timer time string to HH:MM:SS for TimeSelector."""
    parsed = parse_time(raw_time)
    if parsed is None:
        return DEFAULT_TIMER_TIME
    return parsed.isoformat(timespec="seconds")


def add_one_minute(time_str: str) -> str:
    """Add one minute to H:MM / HH:MM / HH:MM:SS, wrapping 23:59 to 00:00."""
    parsed = parse_time(time_str)
    if parsed is None:
        raise ValueError(f"Invalid time string: {time_str!r}")
    return (
        (datetime.combine(_ANCHOR_DATE, parsed) + _ONE_MINUTE)
        .time()
        .isoformat(timespec="minutes")
    )


def is_one_minute_window(begin_time: str, end_time: str) -> bool:
    """Return True iff both times parse cleanly and end_time is begin_time + 1 min."""
    begin = parse_time(begin_time)
    end = parse_time(end_time)
    if begin is None or end is None:
        return False
    next_time = (datetime.combine(_ANCHOR_DATE, begin) + _ONE_MINUTE).time()
    return (end.hour, end.minute) == (next_time.hour, next_time.minute)


def format_timer_time(raw_time: str) -> str:
    """Format a timer time string as HH:MM for human-readable labels."""
    parsed = parse_time(raw_time)
    if parsed is not None:
        return parsed.isoformat(timespec="minutes")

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


def format_schedule_days(days: Sequence[str], *, is_once: bool) -> str:
    """Format schedule days into a compact 3-letter summary."""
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


def assemble_schedule_summary(
    *,
    time_label: str,
    degrees: int | None,
    showers: int | float | None,
    days: Sequence[str],
    is_once: bool,
    temperature_unit: str,
    short_showers: bool,
    fallback: str,
    label: str = "",
) -> str:
    """Assemble '<time> <showers> <days> · <temp>° [· <label>]' from schedule parts."""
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

    parts: list[str] = []
    if main_text:
        parts.append(main_text)
    if temp_text:
        parts.append(temp_text)
    cleaned_label = label.strip() if label else ""
    if cleaned_label:
        parts.append(cleaned_label)
    return TITLE_TEMP_SEPARATOR.join(parts) or fallback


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
