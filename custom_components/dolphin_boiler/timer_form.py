"""Timer form defaults, formatting, validation, and schema builders."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time as dt_time
from typing import Any, NamedTuple

import voluptuous as vol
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

from .API.models import Timer
from .const import (
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TIME,
    DROP_SWITCH_COUNT,
    MAX_TEMP,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator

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


def _format_shower_count(count: int) -> str:
    """Return singular or plural shower count label."""
    return "1 Shower" if count == 1 else f"{count} Showers"


def _parse_shower_temp(raw_temp: Any) -> int | None:
    """Parse a whole-number temperature from int, float, or numeric string."""
    if isinstance(raw_temp, bool):
        return None
    if isinstance(raw_temp, int):
        return raw_temp
    if isinstance(raw_temp, float):
        return int(raw_temp) if raw_temp.is_integer() else None
    if isinstance(raw_temp, str):
        cleaned = raw_temp.strip()
        if not cleaned:
            return None
        try:
            return int(cleaned)
        except ValueError:
            try:
                parsed = float(cleaned)
            except ValueError:
                return None
            return int(parsed) if parsed.is_integer() else None
    return None


def format_schedule_target(
    quantity: int | None,
    shower_temperatures: list[dict[str, Any]] | None = None,
) -> str | None:
    """Format a schedule quantity as shower count or temperature in °C."""
    if quantity is None:
        return None
    if 1 <= quantity <= DROP_SWITCH_COUNT:
        return _format_shower_count(quantity)
    if isinstance(shower_temperatures, list):
        for index, item in enumerate(
            shower_temperatures[:DROP_SWITCH_COUNT], start=1
        ):
            if not isinstance(item, dict):
                continue
            parsed_temp = _parse_shower_temp(item.get("temp"))
            if parsed_temp is not None and parsed_temp == quantity:
                return _format_shower_count(index)
    return f"{quantity}°C"


def format_timer_label(
    coordinator: UpdateCoordinator,
    device_name: str,
    timer: Timer,
    *,
    include_device: bool,
) -> str:
    """Build a human-readable label for a timer option."""
    parts: list[str] = [format_timer_time(timer.time)]
    if timer.label:
        parts.append(timer.label)
    if timer.is_once:
        parts.append("Once")
    elif timer.days:
        parts.append(", ".join(timer.days))
    device_data = coordinator.data.get(device_name) if coordinator.data else None
    shower_temps = device_data.showerTemperature if device_data is not None else None
    target_label = format_schedule_target(timer.quantity, shower_temps)
    if target_label is not None:
        parts.append(target_label)
    summary = " — ".join(parts)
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
