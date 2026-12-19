"""Fixed-temperature schedule handler, form defaults, schema, and validation."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

import voluptuous as vol
from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TimeSelector,
)

from ..API.dolphin import Device
from ..API.dolphin_native import DolphinNative
from ..API.models import FixedTemperatureTimer
from ..API.timer_api import FixedTimerApi
from ..const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_TARGET_TIME_ONLY,
    ATTR_TEMPERATURE,
    ATTR_TRIGGER_THRESHOLD,
    MAX_TEMP,
    MAX_TRIGGER_THRESHOLD,
    MIN_TEMP,
    MIN_TRIGGER_THRESHOLD,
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
    validate_service_bool,
    validate_service_days_and_once,
    validate_service_int_in_range,
    validate_service_label,
    validate_service_time,
)
from .formatting import (
    DEFAULT_TIMER_TIME,
    add_one_minute,
    assemble_schedule_summary,
    format_timer_time,
    is_one_minute_window,
    normalize_selector_time,
    parse_time,
)

_LOGGER = logging.getLogger(__name__)
_DEFAULT_FIXED_TEMPERATURE = 50
_TIME_RANGE_SEPARATOR = "-"


class ValidatedFixedTimerInput(NamedTuple):
    """Validated fixed-temperature timer form and service values."""

    begin_time: str
    end_time: str
    days: list[str]
    is_once: bool
    temperature: int
    trigger_threshold: int
    preheat_for_start_time: bool
    label: str = ""


@dataclass(slots=True)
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
    label: str = ""

    @classmethod
    def default(cls) -> FixedTimerFormDefaults:
        """Return defaults for creating a new fixed-temperature timer."""
        return cls(
            begin_time=DEFAULT_TIMER_TIME,
            end_time=vol.UNDEFINED,
            target_time_only=False,
            days=[],
            is_once=False,
            temperature=_DEFAULT_FIXED_TEMPERATURE,
            trigger_threshold=MIN_TRIGGER_THRESHOLD,
            preheat_for_start_time=True,
            label="",
        )

    @classmethod
    def from_timer(cls, timer: FixedTemperatureTimer) -> FixedTimerFormDefaults:
        """Return defaults populated from an existing FixedTemperatureTimer."""
        target_only = (
            is_one_minute_window(timer.begin_time, timer.end_time)
            and timer.is_target_on_start
        )
        parsed_temp = parse_int_in_range(timer.temperature, MIN_TEMP, MAX_TEMP)
        parsed_threshold = parse_int_in_range(
            timer.trigger_threshold,
            MIN_TRIGGER_THRESHOLD,
            MAX_TRIGGER_THRESHOLD,
        )
        end_time: Any = (
            vol.UNDEFINED if target_only else normalize_selector_time(timer.end_time)
        )
        return cls(
            begin_time=normalize_selector_time(timer.begin_time),
            end_time=end_time,
            target_time_only=target_only,
            days=parse_form_days(timer.days),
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
            label=parse_form_label(timer.label),
        )

    def with_user_input(
        self,
        user_input: Mapping[str, Any],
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
                ATTR_TRIGGER_THRESHOLD,
                self.trigger_threshold,
            ),
            preheat_for_start_time=bool(
                user_input.get(ATTR_PREHEAT_FOR_START_TIME, True)
            ),
            label=parse_form_label(user_input.get(ATTR_LABEL)),
        )


class FixedScheduleHandler(
    BaseScheduleHandler[
        FixedTemperatureTimer,
        FixedTimerFormDefaults,
        ValidatedFixedTimerInput,
    ]
):
    """Schedule handler for fixed-temperature Dolphin boiler timers."""

    mode_key = "fixed"
    is_fixed = True
    add_step_id = "add_fixed_schedule"
    edit_details_step_id = "edit_fixed_schedule_details"
    mode_mismatch_error = (
        "Fixed-temperature schedule mode is not enabled for device '{device_name}'"
    )

    def get_timers(self, device: Device) -> dict[str, FixedTemperatureTimer]:
        """Return fixed-temperature timers on a device."""
        return device.fixed_timers

    def set_timers(
        self,
        device: Device,
        timers: dict[str, FixedTemperatureTimer],
    ) -> None:
        """Set fixed-temperature timers on a device and clear regular timers."""
        device.fixed_timers = timers
        device.timers = {}

    def format_summary(
        self,
        timer: FixedTemperatureTimer,
        shower_table: ShowerPortionTable | None,
        *,
        temperature_unit: str = UnitOfTemperature.CELSIUS,
        short_showers: bool = False,
        fallback: str = "",
    ) -> str:
        """Format a fixed-temperature schedule summary."""
        time_label = _format_fixed_timer_time(timer.begin_time, timer.end_time)
        degrees = timer.temperature
        showers = (
            shower_table.get_showers(degrees)
            if degrees is not None and shower_table is not None
            else None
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

    def default_form_values(self) -> FixedTimerFormDefaults:
        """Return default form values for adding a fixed-temperature schedule."""
        return FixedTimerFormDefaults.default()

    def form_values_from_timer(
        self,
        timer: FixedTemperatureTimer,
    ) -> FixedTimerFormDefaults:
        """Return form defaults populated from an existing FixedTemperatureTimer."""
        return FixedTimerFormDefaults.from_timer(timer)

    def build_fields_schema(self, defaults: FixedTimerFormDefaults) -> dict[Any, Any]:
        """Return voluptuous schema fields shared by add and edit fixed-temp forms."""
        return {
            vol.Required(ATTR_BEGIN_TIME, default=defaults.begin_time): TimeSelector(),
            vol.Optional(ATTR_END_TIME, default=defaults.end_time): TimeSelector(),
            vol.Optional(
                ATTR_TARGET_TIME_ONLY,
                default=defaults.target_time_only,
            ): BooleanSelector(),
            **build_days_and_once_fields(defaults.days, defaults.is_once),
            vol.Required(
                ATTR_TEMPERATURE,
                default=defaults.temperature,
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_TEMP,
                    max=MAX_TEMP,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                ATTR_TRIGGER_THRESHOLD,
                default=defaults.trigger_threshold,
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_TRIGGER_THRESHOLD,
                    max=MAX_TRIGGER_THRESHOLD,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                ATTR_PREHEAT_FOR_START_TIME,
                default=defaults.preheat_for_start_time,
            ): BooleanSelector(),
            **build_label_field(defaults.label),
        }

    def validate_form_input(
        self,
        user_input: Mapping[str, Any],
    ) -> ValidatedFixedTimerInput | str:
        """Validate fixed-temperature timer form fields or return an error key."""
        begin_time = validate_form_time(user_input.get(ATTR_BEGIN_TIME))
        if begin_time is None:
            return "invalid_begin_time"

        window_result = _validate_fixed_form_window(user_input, begin_time)
        if isinstance(window_result, str):
            return window_result
        end_time, preheat_for_start_time = window_result

        days_result = validate_form_days_and_once(user_input)
        if isinstance(days_result, str):
            return days_result
        days, is_once = days_result

        temperature = parse_int_in_range(
            user_input.get(ATTR_TEMPERATURE),
            MIN_TEMP,
            MAX_TEMP,
        )
        if temperature is None:
            return "invalid_temperature"

        trigger_threshold = parse_int_in_range(
            user_input.get(ATTR_TRIGGER_THRESHOLD),
            MIN_TRIGGER_THRESHOLD,
            MAX_TRIGGER_THRESHOLD,
        )
        if trigger_threshold is None:
            return "invalid_trigger_threshold"

        label = parse_form_label(user_input.get(ATTR_LABEL))
        return ValidatedFixedTimerInput(
            begin_time,
            end_time,
            days,
            is_once,
            temperature,
            trigger_threshold,
            preheat_for_start_time,
            label,
        )

    def validate_service_input(
        self,
        data: Mapping[str, Any],
    ) -> ValidatedFixedTimerInput:
        """Validate fixed-temperature schedule fields for service calls."""
        begin_time = validate_service_time(data.get(ATTR_BEGIN_TIME))
        end_time, preheat_for_start_time = _validate_fixed_service_window(
            data,
            begin_time,
        )
        days, is_once = validate_service_days_and_once(data)
        temperature = validate_service_int_in_range(
            data.get(ATTR_TEMPERATURE),
            field_name=ATTR_TEMPERATURE,
            min_val=MIN_TEMP,
            max_val=MAX_TEMP,
        )
        trigger_threshold = validate_service_int_in_range(
            data.get(ATTR_TRIGGER_THRESHOLD),
            field_name=ATTR_TRIGGER_THRESHOLD,
            min_val=MIN_TRIGGER_THRESHOLD,
            max_val=MAX_TRIGGER_THRESHOLD,
        )
        label = validate_service_label(data.get(ATTR_LABEL))
        return ValidatedFixedTimerInput(
            begin_time=begin_time,
            end_time=end_time,
            days=days,
            is_once=is_once,
            temperature=temperature,
            trigger_threshold=trigger_threshold,
            preheat_for_start_time=preheat_for_start_time,
            label=label,
        )

    def get_timer_api(self, native_api: DolphinNative) -> FixedTimerApi:
        """Return the fixed-temperature timer API client."""
        return native_api.fixed_timers

    async def async_create(
        self,
        native_api: DolphinNative,
        device_name: str,
        payload: ValidatedFixedTimerInput,
    ) -> bool:
        """Create a fixed-temperature timer via the native API."""
        return await native_api.fixed_timers.set(device_name, *payload)

    async def async_update(
        self,
        native_api: DolphinNative,
        schedule_id: str,
        device_name: str,
        payload: ValidatedFixedTimerInput,
        existing: FixedTemperatureTimer | None = None,
    ) -> bool:
        """Update a fixed-temperature timer via the native API."""
        if existing is None:
            fetched = await self.async_fetch(native_api, device_name)
            if fetched is not None:
                existing = next(
                    (timer for timer in fetched if timer.id == schedule_id),
                    None,
                )
        if existing is None:
            _LOGGER.warning(
                "Cannot edit fixed-temperature schedule '%s' for device '%s' "
                "without existing schedule data",
                schedule_id,
                device_name,
            )
            return False
        return await native_api.fixed_timers.edit(
            schedule_id,
            device_name,
            *payload,
            is_temperature_reduction=existing.is_temperature_reduction,
            max_showers=existing.max_showers,
        )


FIXED_SCHEDULE = FixedScheduleHandler()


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


def _validate_fixed_form_window(
    user_input: Mapping[str, Any],
    begin_time: str,
) -> tuple[str, bool] | str:
    """Validate target_time_only, end_time, and preheat_for_start_time."""
    if bool(user_input.get(ATTR_TARGET_TIME_ONLY, False)):
        return add_one_minute(begin_time), True

    raw_end = user_input.get(ATTR_END_TIME)
    if raw_end is None or (isinstance(raw_end, str) and not raw_end.strip()):
        return "end_time_required"
    validated_end = validate_form_time(raw_end)
    if validated_end is None:
        return "invalid_end_time"
    begin_parsed = parse_time(begin_time)
    end_parsed = parse_time(validated_end)
    if (
        begin_parsed is not None
        and end_parsed is not None
        and (begin_parsed.hour, begin_parsed.minute)
        == (end_parsed.hour, end_parsed.minute)
    ):
        return "same_begin_end_time"
    return validated_end, bool(user_input.get(ATTR_PREHEAT_FOR_START_TIME, True))


def _validate_fixed_service_window(
    data: Mapping[str, Any],
    begin_time: str,
) -> tuple[str, bool]:
    """Validate target_time_only, end_time, and preheat_for_start_time for services."""
    target_time_only = validate_service_bool(
        data.get(ATTR_TARGET_TIME_ONLY),
        field_name=ATTR_TARGET_TIME_ONLY,
    )
    preheat_for_start_time = validate_service_bool(
        data.get(ATTR_PREHEAT_FOR_START_TIME),
        field_name=ATTR_PREHEAT_FOR_START_TIME,
        default=True,
    )
    if target_time_only:
        return add_one_minute(begin_time), True

    raw_end_time = data.get(ATTR_END_TIME)
    if raw_end_time is None or (
        isinstance(raw_end_time, str) and not raw_end_time.strip()
    ):
        raise ServiceValidationError(
            "end_time is required when target_time_only is false"
        )
    end_time = validate_service_time(raw_end_time)
    if format_timer_time(begin_time) == format_timer_time(end_time):
        raise ServiceValidationError(
            "begin_time and end_time must not be the same minute"
        )
    return end_time, preheat_for_start_time
