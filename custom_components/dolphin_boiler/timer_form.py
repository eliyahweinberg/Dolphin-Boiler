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

from .API.models import Timer
from .const import (
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TIME,
    DEGREE_SYMBOL,
    DROP_SWITCH_COUNT,
    MAX_TEMP,
    SCHEDULE_DAYS_DAILY,
    SCHEDULE_DAYS_LIST_SEPARATOR,
    SCHEDULE_DAYS_ONCE,
    SCHEDULE_DAYS_RANGE_MIN_LENGTH,
    SCHEDULE_DAYS_RANGE_SEPARATOR,
    SHOWER_LABEL_PLURAL,
    SHOWER_LABEL_SINGULAR,
    SHOWER_TARGET_SUFFIX,
    TIMER_DAY_SHORT_NAMES,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator
from .shower_counter import ShowerPortionTable

_DEFAULT_TIMER_TIME = "07:00:00"
_DEFAULT_TIMER_QUANTITY = 55
_TIMER_KEY_SEPARATOR = "\x1f"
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


class ValidatedTimerInput(NamedTuple):
    """Validated timer form values."""

    time: str
    days: list[str]
    is_once: bool
    quantity: int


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
        quantity: Any = (
            timer.quantity
            if timer.quantity is not None and 1 <= timer.quantity <= MAX_TEMP
            else _DEFAULT_TIMER_QUANTITY
        )
        return cls(
            time=normalize_selector_time(timer.time),
            days=_parse_days_input(timer.days),
            is_once=timer.is_once,
            quantity=quantity,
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


def normalize_selector_time(raw_time: str) -> str:
    """Normalize a stored timer time string to HH:MM:SS for TimeSelector."""
    cleaned = raw_time.strip()
    if not _FLEXIBLE_TIME_PATTERN.fullmatch(cleaned):
        return _DEFAULT_TIMER_TIME
    parts = cleaned.split(":")
    hour = parts[0].zfill(2)
    minute = parts[1]
    second = parts[2] if len(parts) == 3 else "00"
    return f"{hour}:{minute}:{second}"


def format_timer_time(raw_time: str) -> str:
    """Format a timer time string as HH:MM for human-readable labels."""
    cleaned = raw_time.strip()
    parts = cleaned.split(":")
    if len(parts) in (2, 3) and parts[0].isascii() and parts[0].isdigit():
        return f"{parts[0].zfill(2)}:{parts[1]}"
    return cleaned or "--:--"


def format_temperature_display(
    celsius_temp: int | float | None,
    temperature_unit: str = UnitOfTemperature.CELSIUS,
) -> str:
    """Format a Celsius temperature in HA's unit using only the degree symbol."""
    if celsius_temp is None:
        return f"None{DEGREE_SYMBOL}"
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


def format_shower_multiplier(count: int | float) -> str:
    """Format a shower count with the compact multiplier suffix (e.g. '2x', '1.3x')."""
    return f"{count}{SHOWER_TARGET_SUFFIX}"


def format_shower_label(count: int | float) -> str:
    """Format a shower count with noun and multiplier (e.g. '1.3 Showers (1.3x)')."""
    noun = SHOWER_LABEL_SINGULAR if count == 1 else SHOWER_LABEL_PLURAL
    return f"{count} {noun} ({format_shower_multiplier(count)})"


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


def format_schedule_target(
    quantity: int | None,
    shower_table: ShowerPortionTable | None = None,
    *,
    temperature_unit: str = UnitOfTemperature.CELSIUS,
) -> str | None:
    """Format a schedule quantity as showers, or degrees if the table is missing."""
    degrees, showers = _resolve_schedule_degrees_and_showers(quantity, shower_table)
    if showers is not None:
        return format_shower_multiplier(showers)
    if degrees is not None:
        return format_temperature_display(degrees, temperature_unit)
    return None


def _short_day_by_index(day_index: int) -> str:
    """Return the 2-letter abbreviation for a canonical day index."""
    return TIMER_DAY_SHORT_NAMES[VALID_TIMER_DAYS[day_index]]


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
    """Format a contiguous weekday run as a range (3+) or '/'-separated list."""
    run_length = end_idx - start_idx + 1
    if run_length >= SCHEDULE_DAYS_RANGE_MIN_LENGTH:
        return (
            f"{_short_day_by_index(start_idx)}"
            f"{SCHEDULE_DAYS_RANGE_SEPARATOR}"
            f"{_short_day_by_index(end_idx)}"
        )
    return SCHEDULE_DAYS_LIST_SEPARATOR.join(
        _short_day_by_index(idx) for idx in range(start_idx, end_idx + 1)
    )


def format_schedule_days(days: Sequence[str], *, is_once: bool) -> str:
    """Format schedule days into a compact 2-letter summary (e.g. 'Su-Th', 'Fr/Sa')."""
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


def format_timer_label(
    coordinator: UpdateCoordinator,
    device_name: str,
    timer: Timer,
    *,
    include_device: bool,
) -> str:
    """Build a human-readable label for a timer dropdown option."""
    time_label = format_timer_time(timer.time)
    temperature_unit = coordinator.hass.config.units.temperature_unit
    shower_table = coordinator.get_shower_portion_table(device_name)
    degrees, showers = _resolve_schedule_degrees_and_showers(
        timer.quantity, shower_table
    )

    detail_parts: list[str] = []
    if degrees is not None:
        detail_parts.append(format_temperature_display(degrees, temperature_unit))
    if showers is not None:
        detail_parts.append(format_shower_label(showers))
    days_label = format_schedule_days(timer.days, is_once=timer.is_once)
    if days_label:
        detail_parts.append(days_label)

    details = " ".join(detail_parts)
    summary = f"{time_label} - {details}" if details else time_label
    if timer.label:
        summary = f"{summary} - {timer.label}"
    if include_device:
        return f"{coordinator.get_device_name(device_name)} ({device_name}): {summary}"
    return summary


def collect_timer_choices(coordinator: UpdateCoordinator) -> list[TimerChoice]:
    """Collect TimerChoice entries for all timers across coordinator devices."""
    if not coordinator.data:
        return []
    include_device = len(coordinator.data) > 1
    choices: list[TimerChoice] = []
    for device_name, device in coordinator.data.items():
        for timer_id, timer in device.timers.items():
            key = f"{device_name}{_TIMER_KEY_SEPARATOR}{timer_id}"
            label = format_timer_label(
                coordinator,
                device_name,
                timer,
                include_device=include_device,
            )
            choices.append(TimerChoice(key, device_name, timer_id, label))
    return choices


def resolve_timer_choice(
    choices: list[TimerChoice], user_input: Mapping[str, Any]
) -> tuple[str, str] | None:
    """Resolve a submitted timer choice key to (device_name, timer_id)."""
    selected_key = user_input.get(ATTR_SCHEDULE_ID)
    if not isinstance(selected_key, str):
        return None
    for choice in choices:
        if choice.key == selected_key:
            return choice.device_name, choice.timer_id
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


def _parse_quantity_input(raw_quantity: Any) -> int | None:
    """Validate integer timer quantity within 1..MAX_TEMP (excluding bools)."""
    if isinstance(raw_quantity, bool):
        return None
    if isinstance(raw_quantity, float) and raw_quantity.is_integer():
        quantity = int(raw_quantity)
    elif isinstance(raw_quantity, int):
        quantity = raw_quantity
    else:
        return None
    return quantity if 1 <= quantity <= MAX_TEMP else None


def validate_timer_input(
    user_input: Mapping[str, Any],
) -> ValidatedTimerInput | str:
    """Validate timer form fields; return ValidatedTimerInput or error key."""
    time_str = _validate_time_input(user_input.get(ATTR_TIME))
    if time_str is None:
        return "invalid_time"

    days = _parse_days_input(user_input.get(ATTR_DAYS, []))
    is_once = bool(user_input.get(ATTR_IS_ONCE, False))
    if not is_once and not days:
        return "days_required"

    quantity = _parse_quantity_input(user_input.get(ATTR_QUANTITY))
    if quantity is None:
        return "invalid_quantity"

    return ValidatedTimerInput(time_str, days, is_once, quantity)


def build_timer_fields_schema(defaults: TimerFormDefaults) -> dict[Any, Any]:
    """Return voluptuous schema fields shared by add and edit timer forms."""
    return {
        vol.Required(ATTR_TIME, default=defaults.time): TimeSelector(),
        vol.Optional(ATTR_DAYS, default=defaults.days): SelectSelector(
            SelectSelectorConfig(
                options=list(VALID_TIMER_DAYS),
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        ),
        vol.Optional(ATTR_IS_ONCE, default=defaults.is_once): BooleanSelector(),
        vol.Required(ATTR_QUANTITY, default=defaults.quantity): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=MAX_TEMP,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
    }


def build_add_timer_schema(
    coordinator: UpdateCoordinator,
    device_names: list[str],
    default_device: str,
    defaults: TimerFormDefaults,
) -> vol.Schema:
    """Build voluptuous schema for the add_timer form."""
    fields: dict[Any, Any] = {}
    if len(device_names) > 1:
        device_options = [
            SelectOptionDict(
                value=dev,
                label=f"{coordinator.get_device_name(dev)} ({dev})",
            )
            for dev in device_names
        ]
        fields[vol.Required(ATTR_DEVICE_NAME, default=default_device)] = SelectSelector(
            SelectSelectorConfig(
                options=device_options,
                mode=SelectSelectorMode.DROPDOWN,
            )
        )
    fields.update(build_timer_fields_schema(defaults))
    return vol.Schema(fields)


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
