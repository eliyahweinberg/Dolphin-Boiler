"""Regular schedule handler, form defaults, schema, and validation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

import voluptuous as vol
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TimeSelector,
)

from ..API.dolphin import Device
from ..API.dolphin_native import DolphinNative
from ..API.models import Timer
from ..API.timer_api import RegularTimerApi
from ..const import (
    ATTR_DAYS,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_QUANTITY,
    ATTR_TIME,
    DROP_SWITCH_COUNT,
    MAX_TEMP,
)
from ..shower_counter import ShowerPortionTable
from .base import (
    BaseScheduleHandler,
    build_days_and_once_fields,
    build_label_field,
    parse_form_days,
    parse_form_label,
    parse_int_in_range,
    validate_form_days_and_once,
    validate_form_time,
    validate_service_days_and_once,
    validate_service_int_in_range,
    validate_service_label,
    validate_service_time,
)
from .formatting import (
    DEFAULT_TIMER_TIME,
    assemble_schedule_summary,
    format_timer_time,
    normalize_selector_time,
)

_DEFAULT_TIMER_QUANTITY = 55


class ValidatedTimerInput(NamedTuple):
    """Validated regular timer form and service values."""

    time: str
    days: list[str]
    is_once: bool
    quantity: int
    label: str = ""


@dataclass(slots=True)
class TimerFormDefaults:
    """Form default values shared across add and edit timer steps."""

    time: Any
    days: Any
    is_once: bool
    quantity: Any
    label: str = ""

    @classmethod
    def default(cls) -> TimerFormDefaults:
        """Return defaults for creating a new timer."""
        return cls(
            time=DEFAULT_TIMER_TIME,
            days=[],
            is_once=False,
            quantity=_DEFAULT_TIMER_QUANTITY,
            label="",
        )

    @classmethod
    def from_timer(cls, timer: Timer) -> TimerFormDefaults:
        """Return defaults populated from an existing Timer."""
        parsed_quantity = parse_int_in_range(timer.quantity, 1, MAX_TEMP)
        return cls(
            time=normalize_selector_time(timer.time),
            days=parse_form_days(timer.days),
            is_once=timer.is_once,
            quantity=(
                parsed_quantity
                if parsed_quantity is not None
                else _DEFAULT_TIMER_QUANTITY
            ),
            label=parse_form_label(timer.label),
        )

    def with_user_input(self, user_input: Mapping[str, Any]) -> TimerFormDefaults:
        """Return updated defaults preserving previously submitted values."""
        raw_days = user_input.get(ATTR_DAYS)
        return TimerFormDefaults(
            time=user_input.get(ATTR_TIME, self.time),
            days=raw_days if isinstance(raw_days, list) else [],
            is_once=bool(user_input.get(ATTR_IS_ONCE, False)),
            quantity=user_input.get(ATTR_QUANTITY, self.quantity),
            label=parse_form_label(user_input.get(ATTR_LABEL)),
        )


class RegularScheduleHandler(
    BaseScheduleHandler[Timer, TimerFormDefaults, ValidatedTimerInput]
):
    """Schedule handler for regular Dolphin boiler timers."""

    mode_key = "regular"
    is_fixed = False
    add_step_id = "add_schedule"
    edit_details_step_id = "edit_schedule_details"
    mode_mismatch_error = (
        "Device '{device_name}' is in fixed-temperature schedule mode; "
        "use fixed schedule services"
    )

    def get_timers(self, device: Device) -> dict[str, Timer]:
        """Return regular timers on a device."""
        return device.timers

    def set_timers(self, device: Device, timers: dict[str, Timer]) -> None:
        """Set regular timers on a device and clear fixed timers."""
        device.timers = timers
        device.fixed_timers = {}

    def format_summary(
        self,
        timer: Timer,
        shower_table: ShowerPortionTable | None,
        *,
        temperature_unit: str = UnitOfTemperature.CELSIUS,
        short_showers: bool = False,
        fallback: str = "",
    ) -> str:
        """Format a regular schedule summary."""
        time_label = format_timer_time(timer.time) if timer.time.strip() else ""
        degrees, showers = _resolve_schedule_degrees_and_showers(
            timer.quantity,
            shower_table,
        )
        return assemble_schedule_summary(
            time_label=time_label,
            degrees=degrees,
            showers=showers,
            days=timer.days,
            is_once=timer.is_once,
            temperature_unit=temperature_unit,
            short_showers=short_showers,
            fallback=fallback,
            label=timer.label,
        )

    def default_form_values(self) -> TimerFormDefaults:
        """Return default form values for adding a regular schedule."""
        return TimerFormDefaults.default()

    def form_values_from_timer(self, timer: Timer) -> TimerFormDefaults:
        """Return form defaults populated from an existing Timer."""
        return TimerFormDefaults.from_timer(timer)

    def build_fields_schema(self, defaults: TimerFormDefaults) -> dict[Any, Any]:
        """Return voluptuous schema fields shared by add and edit timer forms."""
        return {
            vol.Required(ATTR_TIME, default=defaults.time): TimeSelector(),
            **build_days_and_once_fields(defaults.days, defaults.is_once),
            vol.Required(ATTR_QUANTITY, default=defaults.quantity): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=MAX_TEMP,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                )
            ),
            **build_label_field(defaults.label),
        }

    def validate_form_input(
        self,
        user_input: Mapping[str, Any],
    ) -> ValidatedTimerInput | str:
        """Validate timer form fields; return ValidatedTimerInput or error key."""
        time_str = validate_form_time(user_input.get(ATTR_TIME))
        if time_str is None:
            return "invalid_time"

        days_result = validate_form_days_and_once(user_input)
        if isinstance(days_result, str):
            return days_result
        days, is_once = days_result

        quantity = parse_int_in_range(user_input.get(ATTR_QUANTITY), 1, MAX_TEMP)
        if quantity is None:
            return "invalid_quantity"

        label = parse_form_label(user_input.get(ATTR_LABEL))
        return ValidatedTimerInput(time_str, days, is_once, quantity, label)

    def validate_service_input(
        self,
        data: Mapping[str, Any],
    ) -> ValidatedTimerInput:
        """Validate regular schedule fields for set_schedule and edit_schedule."""
        time_str = validate_service_time(data.get(ATTR_TIME))
        days, is_once = validate_service_days_and_once(data)
        quantity = validate_service_int_in_range(
            data.get(ATTR_QUANTITY),
            field_name=ATTR_QUANTITY,
            min_val=1,
            max_val=MAX_TEMP,
        )
        label = validate_service_label(data.get(ATTR_LABEL))
        return ValidatedTimerInput(
            time=time_str,
            days=days,
            is_once=is_once,
            quantity=quantity,
            label=label,
        )

    def get_timer_api(self, native_api: DolphinNative) -> RegularTimerApi:
        """Return the regular timer API client."""
        return native_api.timers

    async def async_create(
        self,
        native_api: DolphinNative,
        device_name: str,
        payload: ValidatedTimerInput,
    ) -> bool:
        """Create a regular timer via the native API."""
        return await native_api.timers.set(device_name, *payload)

    async def async_update(
        self,
        native_api: DolphinNative,
        schedule_id: str,
        device_name: str,
        payload: ValidatedTimerInput,
        existing: Timer | None = None,
    ) -> bool:
        """Update a regular timer via the native API."""
        return await native_api.timers.edit(schedule_id, device_name, *payload)


REGULAR_SCHEDULE = RegularScheduleHandler()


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
