"""Base schedule handler contract and shared form/service helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import time as dt_time
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, Self

import voluptuous as vol
from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from ..API.dolphin import Device
from ..API.dolphin_native import DolphinNative
from ..API.models import BaseTimer
from ..API.timer_api import BaseTimerApi
from ..const import (
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_SCHEDULE_ID,
    VALID_TIMER_DAYS,
)
from ..shower_counter import ShowerPortionTable
from .formatting import parse_time

if TYPE_CHECKING:
    from ..coordinator import UpdateCoordinator

_TIMER_KEY_SEPARATOR = "\x1f"
_VALID_DAYS_BY_LOWER = {day.lower(): day for day in VALID_TIMER_DAYS}


class ScheduleFormDefaults(Protocol):
    """Protocol for form defaults objects supporting user input preservation."""

    def with_user_input(self, user_input: Mapping[str, Any]) -> Self:
        """Return updated defaults preserving previously submitted values."""
        ...


class TimerChoice(NamedTuple):
    """Selectable timer entry for edit and delete dropdowns."""

    key: str
    device_name: str
    timer_id: str
    label: str
    schedule: BaseScheduleHandler[Any, Any, Any]


class BaseScheduleHandler[
    TimerT: BaseTimer,
    DefaultsT: ScheduleFormDefaults,
    ValidatedT,
](ABC):
    """Strategy interface unifying regular and fixed-temperature schedules."""

    mode_key: str
    is_fixed: bool
    add_step_id: str
    edit_details_step_id: str
    mode_mismatch_error: str

    @abstractmethod
    def get_timers(self, device: Device) -> dict[str, TimerT]:
        """Return this mode's timer map on a device."""

    @abstractmethod
    def set_timers(self, device: Device, timers: dict[str, TimerT]) -> None:
        """Set this mode's active timer map and clear the inactive mode's map."""

    @abstractmethod
    def format_summary(
        self,
        timer: TimerT,
        shower_table: ShowerPortionTable | None,
        *,
        temperature_unit: str = UnitOfTemperature.CELSIUS,
        short_showers: bool = False,
        fallback: str = "",
    ) -> str:
        """Format summary as '<time> <showers> <days> · <temp>° [· <label>]'."""

    def format_label(
        self,
        coordinator: UpdateCoordinator,
        device_name: str,
        timer: TimerT,
        *,
        include_device: bool,
    ) -> str:
        """Build a human-readable label for a timer dropdown option."""
        temperature_unit = coordinator.hass.config.units.temperature_unit
        shower_table = coordinator.get_shower_portion_table(device_name)
        summary = self.format_summary(
            timer,
            shower_table,
            temperature_unit=temperature_unit,
            short_showers=False,
            fallback="--:--",
        )
        if include_device:
            return (
                f"{coordinator.get_device_name(device_name)} "
                f"({device_name}): {summary}"
            )
        return summary

    @abstractmethod
    def default_form_values(self) -> DefaultsT:
        """Return default form values for creating a new schedule."""

    @abstractmethod
    def form_values_from_timer(self, timer: TimerT) -> DefaultsT:
        """Return form default values populated from an existing timer."""

    @abstractmethod
    def build_fields_schema(self, defaults: DefaultsT) -> dict[Any, Any]:
        """Return voluptuous schema fields shared by add and edit forms."""

    def build_add_schema(
        self,
        coordinator: UpdateCoordinator,
        device_names: list[str],
        default_device: str,
        defaults: DefaultsT,
    ) -> vol.Schema:
        """Build voluptuous schema for adding a schedule, with optional device."""
        return _build_add_schema_with_optional_device(
            coordinator,
            device_names,
            default_device,
            self.build_fields_schema(defaults),
        )

    @abstractmethod
    def validate_form_input(self, user_input: Mapping[str, Any]) -> ValidatedT | str:
        """Validate form fields and return validated payload or error key."""

    @abstractmethod
    def validate_service_input(self, data: Mapping[str, Any]) -> ValidatedT:
        """Validate service call data and return validated payload."""

    def validate_device_mode(
        self,
        coordinator: UpdateCoordinator,
        device_name: str,
    ) -> None:
        """Ensure the device's synced schedule mode matches this handler."""
        if (
            device_name not in coordinator.settings_synced
            or not coordinator.data
            or device_name not in coordinator.data
        ):
            return
        fixed_enabled = coordinator.data[device_name].is_fixed_temperature_enabled
        if fixed_enabled != self.is_fixed:
            raise ServiceValidationError(
                self.mode_mismatch_error.format(device_name=device_name)
            )

    def validate_schedule_owned(
        self,
        coordinator: UpdateCoordinator,
        device_name: str,
        schedule_id: str,
    ) -> None:
        """Validate that schedule_id exists on device_name when timers are synced."""
        if (
            device_name in coordinator.timers_synced
            and coordinator.data
            and device_name in coordinator.data
        ):
            timers = self.get_timers(coordinator.data[device_name])
            if schedule_id not in timers:
                raise ServiceValidationError(
                    f"Schedule {schedule_id} not found for device {device_name}"
                )

    @abstractmethod
    def get_timer_api(self, native_api: DolphinNative) -> BaseTimerApi[TimerT]:
        """Return the BaseTimerApi sub-client for this schedule mode."""

    async def async_fetch(
        self,
        native_api: DolphinNative,
        device_name: str,
    ) -> list[TimerT] | None:
        """Fetch schedules for a device from the native API."""
        return await self.get_timer_api(native_api).get_all(device_name)

    @abstractmethod
    async def async_create(
        self,
        native_api: DolphinNative,
        device_name: str,
        payload: ValidatedT,
    ) -> bool:
        """Create a new schedule via the native API."""

    @abstractmethod
    async def async_update(
        self,
        native_api: DolphinNative,
        schedule_id: str,
        device_name: str,
        payload: ValidatedT,
        existing: TimerT | None = None,
    ) -> bool:
        """Update an existing schedule via the native API."""

    async def async_delete(
        self,
        native_api: DolphinNative,
        schedule_id: str,
    ) -> bool:
        """Delete an existing schedule via the native API."""
        return await self.get_timer_api(native_api).delete(schedule_id)

    async def async_toggle(
        self,
        native_api: DolphinNative,
        schedule_id: str,
        active: bool,
    ) -> bool:
        """Enable or disable an existing schedule via the native API."""
        timer_api = self.get_timer_api(native_api)
        if active:
            return await timer_api.enable(schedule_id)
        return await timer_api.disable(schedule_id)


def collect_timer_choices(
    coordinator: UpdateCoordinator,
    handler_resolver: Callable[[bool], BaseScheduleHandler[Any, Any, Any]],
) -> list[TimerChoice]:
    """Collect TimerChoice entries for active-mode timers across devices."""
    if not coordinator.data:
        return []
    include_device = len(coordinator.data) > 1
    choices: list[TimerChoice] = []
    for device_name, device in coordinator.data.items():
        handler = handler_resolver(device.is_fixed_temperature_enabled)
        timers = handler.get_timers(device)
        for timer_id, timer in timers.items():
            key = (
                f"{handler.mode_key}{_TIMER_KEY_SEPARATOR}"
                f"{device_name}{_TIMER_KEY_SEPARATOR}{timer_id}"
            )
            label = handler.format_label(
                coordinator,
                device_name,
                timer,
                include_device=include_device,
            )
            choices.append(
                TimerChoice(
                    key,
                    device_name,
                    timer_id,
                    label,
                    handler,
                )
            )
    return choices


def resolve_timer_choice(
    choices: list[TimerChoice],
    user_input: Mapping[str, Any],
) -> TimerChoice | None:
    """Resolve a submitted timer choice key to its TimerChoice entry."""
    selected_key = user_input.get(ATTR_SCHEDULE_ID)
    if not isinstance(selected_key, str):
        return None
    for choice in choices:
        if choice.key == selected_key:
            return choice
    return None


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


def build_days_and_once_fields(days: Any, is_once: bool) -> dict[Any, Any]:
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


def build_label_field(label: str) -> dict[Any, Any]:
    """Return optional schedule label voluptuous schema field."""
    return {
        vol.Optional(ATTR_LABEL, default=label): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT)
        ),
    }


def parse_form_label(raw_label: Any) -> str:
    """Normalize an optional schedule label from form input."""
    return raw_label.strip() if isinstance(raw_label, str) else ""


def parse_form_days(raw_days: Any) -> list[str]:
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


def parse_int_in_range(
    raw_value: Any,
    min_value: int,
    max_value: int,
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


def validate_form_time(raw_time: Any) -> str | None:
    """Validate HH:MM or HH:MM:SS time input (00-23, 00-59, ASCII digits)."""
    if isinstance(raw_time, dt_time):
        return raw_time.strftime("%H:%M:%S")
    if not isinstance(raw_time, str):
        return None
    cleaned = raw_time.strip()
    if parse_time(cleaned, allow_single_digit_hour=False) is None:
        return None
    return cleaned


def validate_form_days_and_once(
    user_input: Mapping[str, Any],
) -> tuple[list[str], bool] | str:
    """Validate schedule days and is_once flag, returning error key on failure."""
    days = parse_form_days(user_input.get(ATTR_DAYS, []))
    is_once = bool(user_input.get(ATTR_IS_ONCE, False))
    if not is_once and not days:
        return "days_required"
    return days, is_once


def validate_service_time(raw_time: Any) -> str:
    """Validate and normalize HH:MM or HH:MM:SS time input for services."""
    if isinstance(raw_time, dt_time):
        return raw_time.strftime("%H:%M:%S")
    if not isinstance(raw_time, str):
        raise ServiceValidationError(
            "Invalid time format; expected HH:MM or HH:MM:SS"
        )
    cleaned = raw_time.strip()
    parsed = parse_time(cleaned, allow_single_digit_hour=True)
    if parsed is None:
        raise ServiceValidationError(
            f"Invalid time '{raw_time}'; expected HH:MM or HH:MM:SS"
        )
    timespec = "seconds" if cleaned.count(":") == 2 else "minutes"
    return parsed.isoformat(timespec=timespec)


def validate_service_bool(
    raw_value: Any,
    *,
    field_name: str,
    default: bool = False,
) -> bool:
    """Validate an optional boolean flag for services."""
    value = default if raw_value is None else raw_value
    if not isinstance(value, bool):
        raise ServiceValidationError(f"{field_name} must be a boolean")
    return value


def validate_service_label(raw_label: Any) -> str:
    """Validate an optional schedule label for service calls."""
    if raw_label is None:
        return ""
    if not isinstance(raw_label, str):
        raise ServiceValidationError("label must be a string")
    return raw_label.strip()


def validate_service_int_in_range(
    raw_value: Any,
    *,
    field_name: str,
    min_val: int,
    max_val: int,
) -> int:
    """Validate an integer (excluding bools) within [min_val, max_val] for services."""
    value = parse_int_in_range(raw_value, min_val, max_val)
    if value is None:
        raise ServiceValidationError(
            f"{field_name} must be an integer between {min_val} and {max_val}"
        )
    return value


def validate_service_days_and_once(
    data: Mapping[str, Any],
) -> tuple[list[str], bool]:
    """Validate days and is_once fields shared across schedule services."""
    days = _validate_service_days(data.get(ATTR_DAYS))
    is_once = validate_service_bool(
        data.get(ATTR_IS_ONCE),
        field_name=ATTR_IS_ONCE,
    )
    if not is_once and not days:
        raise ServiceValidationError(
            "Specify at least one day or set is_once to true"
        )
    return days, is_once


def _build_device_select_selector(
    coordinator: UpdateCoordinator,
    device_names: list[str],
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


def _validate_service_days(raw_days: Any) -> list[str]:
    """Validate and normalize weekday abbreviations for services."""
    if raw_days is None:
        raw_day_items: list[Any] = []
    elif isinstance(raw_days, str):
        raw_day_items = [
            part.strip() for part in raw_days.split(",") if part.strip()
        ]
    elif isinstance(raw_days, list):
        raw_day_items = raw_days
    else:
        raise ServiceValidationError(
            "days must be a list or comma-separated string of weekday abbreviations"
        )

    days: list[str] = []
    for day in raw_day_items:
        if not isinstance(day, str):
            raise ServiceValidationError(
                f"Invalid day '{day}'; expected values from {VALID_TIMER_DAYS}"
            )
        normalized_day = _VALID_DAYS_BY_LOWER.get(day.strip().lower())
        if normalized_day is None:
            raise ServiceValidationError(
                f"Invalid day '{day}'; expected values from {VALID_TIMER_DAYS}"
            )
        if normalized_day not in days:
            days.append(normalized_day)
    return days
