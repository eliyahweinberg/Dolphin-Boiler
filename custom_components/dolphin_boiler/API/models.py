from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

from ..const import (
    API_AUTH_FAILED,
    DROP_SWITCH_COUNT,
    MAX_TEMP,
    MIN_TEMP,
    MIN_TRIGGER_THRESHOLD,
    SHOWER_DROP_KEY,
    SHOWER_TEMP_KEY,
)

_LOGGER = logging.getLogger(__name__)

API_STATE_ON = "ON"
API_KEY_POWER = "Power"
API_KEY_ENERGY = "Energy"
API_KEY_TEMPERATURE = "Temperature"
API_KEY_TARGET_TEMPERATURE = "targetTemperature"
API_KEY_SHOWER_TEMPERATURE = "showerTemperature"
API_KEY_SHABBAT = "Shabbat"
API_KEY_FIXED_TEMPERATURE = "fixedTemperature"
API_KEY_ESTIMATED_TARGET_TIME = "estimatedTargetTime"

TIMER_KEY_ID = "ID"
TIMER_KEY_IS_ACTIVE = "isActive"
TIMER_KEY_TIME = "time"
TIMER_KEY_BEGIN_TIME = "beginTime"
TIMER_KEY_END_TIME = "endTime"
TIMER_KEY_DAY = "day"
TIMER_KEY_IS_ONCE = "isOnce"
TIMER_KEY_IS_TARGET_ON_START = "isTargetOnStart"
TIMER_KEY_IS_TEMPERATURE_REDUCTION = "isTemperatureReduction"
TIMER_KEY_MAX_SHOWERS = "maxShowers"
TIMER_KEY_TRIGGER_THRESHOLD = "triggerThreshold"
TIMER_KEY_TEMPERATURE = "temperature"
TIMER_KEY_QUANTITY = "quantity"
TIMER_KEY_LABEL = "label"
TIMER_BOOL_TRUE_VALUE = "1"
TIMER_ACTIVE_VALUE = TIMER_BOOL_TRUE_VALUE
TIMER_DEFAULT_PASSTHROUGH_VALUE = "0"
TIMER_DAY_SEPARATOR = ","


def parse_bool_flag(value: Any, true_value: str = TIMER_BOOL_TRUE_VALUE) -> bool:
    """Parse a Dolphin boolean API flag ('1', 1, or bool) into bool."""
    if isinstance(value, bool):
        return value
    return _to_scalar_str(value) == true_value


@dataclass
class BaseTimer:
    """Shared fields for Dolphin boiler timers."""

    id: str
    is_active: bool
    days: list[str]
    # Keyword-only so subclasses can declare required fields after BaseTimer.
    label: str = field(default="", kw_only=True)


@dataclass
class Timer(BaseTimer):
    """Object holding all information of a Dolphin boiler timer."""

    time: str
    quantity: int | None

    @property
    def is_once(self) -> bool:
        """Return True when the timer has no repeating days."""
        return len(self.days) == 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Timer | None:
        """Parse a Timer object from a Dolphin native API response dict."""
        common = _parse_common_timer_fields(data)
        if common is None:
            return None

        timer_id, is_active, days, label = common
        time_str = _to_scalar_str(data.get(TIMER_KEY_TIME))
        quantity = _to_int(data.get(TIMER_KEY_QUANTITY))

        return cls(
            id=timer_id,
            is_active=is_active,
            time=time_str,
            days=days,
            quantity=quantity,
            label=label,
        )


@dataclass
class FixedTemperatureTimer(BaseTimer):
    """Object holding all information of a Dolphin fixed-temperature timer."""

    begin_time: str
    end_time: str
    is_once: bool
    is_target_on_start: bool
    trigger_threshold: int
    temperature: int | None
    is_temperature_reduction: str = field(
        default=TIMER_DEFAULT_PASSTHROUGH_VALUE, kw_only=True
    )
    max_showers: str = field(
        default=TIMER_DEFAULT_PASSTHROUGH_VALUE, kw_only=True
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FixedTemperatureTimer | None:
        """Parse a FixedTemperatureTimer from a Dolphin native API response dict."""
        common = _parse_common_timer_fields(data)
        if common is None:
            return None

        timer_id, is_active, days, label = common
        begin_time = _to_scalar_str(data.get(TIMER_KEY_BEGIN_TIME))
        end_time = _to_scalar_str(data.get(TIMER_KEY_END_TIME))
        is_once = parse_bool_flag(data.get(TIMER_KEY_IS_ONCE, ""))
        is_target_on_start = parse_bool_flag(
            data.get(TIMER_KEY_IS_TARGET_ON_START, "")
        )
        parsed_threshold = _to_int(data.get(TIMER_KEY_TRIGGER_THRESHOLD))
        trigger_threshold = (
            parsed_threshold
            if parsed_threshold is not None
            else MIN_TRIGGER_THRESHOLD
        )
        temperature = _to_int(data.get(TIMER_KEY_TEMPERATURE))
        is_temperature_reduction = _to_passthrough_str(
            data.get(TIMER_KEY_IS_TEMPERATURE_REDUCTION)
        )
        max_showers = _to_passthrough_str(data.get(TIMER_KEY_MAX_SHOWERS))

        return cls(
            id=timer_id,
            is_active=is_active,
            begin_time=begin_time,
            end_time=end_time,
            days=days,
            is_once=is_once,
            is_target_on_start=is_target_on_start,
            trigger_threshold=trigger_threshold,
            temperature=temperature,
            label=label,
            is_temperature_reduction=is_temperature_reduction,
            max_showers=max_showers,
        )


class User:
    """Object holding all information of Dolphin user."""

    def __init__(
        self,
        data: dict[str, Any] | list[dict[str, Any]] | str | None = None,
    ) -> None:
        self.api: str | None = None
        self.email: str | None = None
        self.device: list[dict[str, Any]] = []
        self.update_from_dict(data)

    def update_from_dict(
        self,
        data: dict[str, Any] | list[dict[str, Any]] | str | None = None,
    ) -> None:
        if not data:
            return
        if isinstance(data, str):
            token = data.strip()
            if token and token != API_AUTH_FAILED and not token.startswith("<"):
                self.api = token
            else:
                self.api = API_AUTH_FAILED
        elif isinstance(data, list):
            self.device = [item for item in data if isinstance(item, dict)]


class Device:
    """Object holding all information of Dolphin device."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.online: bool = True
        self.power: bool = False
        self._energy: float | None = None
        self._temperature: float | None = None
        self._targetTemperature: float | None = None
        self.last_target: float | None = None
        self.showerTemperature: list[dict[str, Any]] | None = None
        self.shabbat: bool = False
        self.fixedTemperature: bool = False
        self.estimatedTargetTime: str | None = None
        self.timers: dict[str, Timer] = {}
        self.is_fixed_temperature_enabled: bool = False
        self.fixed_timers: dict[str, FixedTemperatureTimer] = {}
        if data is not None:
            self.update_from_dict(data)

    @property
    def energy(self) -> float | None:
        """Return device energy consumption."""
        return self._energy

    @energy.setter
    def energy(self, value: Any) -> None:
        self._energy = _to_float(value)

    @property
    def temperature(self) -> float | None:
        """Return current water temperature."""
        return self._temperature

    @temperature.setter
    def temperature(self, value: Any) -> None:
        parsed = _to_float(value)
        self._temperature = parsed if parsed is not None and parsed > 0 else None

    @property
    def targetTemperature(self) -> float | None:
        """Return target water temperature."""
        return self._targetTemperature

    @targetTemperature.setter
    def targetTemperature(self, value: Any) -> None:
        parsed = _to_float(value)
        if parsed is not None and parsed > 0:
            self._targetTemperature = parsed
            self.last_target = parsed
        else:
            self._targetTemperature = None

    def shower_temperature(self, showers: int) -> float | None:
        """Return the configured target temperature for a 1-based shower count."""
        if not self.showerTemperature or showers < 1:
            return None
        has_drop_keys = any(
            isinstance(item, dict) and SHOWER_DROP_KEY in item
            for item in self.showerTemperature
        )
        entry: Any = None
        if has_drop_keys:
            for item in self.showerTemperature:
                if not isinstance(item, dict):
                    continue
                drop_float = _to_float(item.get(SHOWER_DROP_KEY))
                if (
                    drop_float is not None
                    and drop_float > 0
                    and drop_float.is_integer()
                    and int(drop_float) == showers
                ):
                    entry = item
                    break
        elif len(self.showerTemperature) >= showers:
            entry = self.showerTemperature[showers - 1]
        if not isinstance(entry, dict):
            return None
        parsed = _to_float(entry.get(SHOWER_TEMP_KEY))
        if parsed is None or parsed <= 0:
            return None
        return int(parsed) if parsed.is_integer() else parsed

    def next_shower_temperature(self) -> float | None:
        """Return the lowest shower temperature strictly above the water temperature.

        Temperatures outside MIN_TEMP..MAX_TEMP are ignored. Returns None when
        the water temperature is unknown or no configured shower temperature
        is higher than it.
        """
        if self.temperature is None:
            return None
        candidates: list[float] = []
        for showers in range(1, DROP_SWITCH_COUNT + 1):
            candidate = self.shower_temperature(showers)
            if candidate is None:
                continue
            if candidate < MIN_TEMP or candidate > MAX_TEMP:
                continue
            if candidate <= self.temperature:
                continue
            candidates.append(candidate)
        return min(candidates) if candidates else None

    def update_from_dict(self, data: dict[str, Any] | None) -> Device:
        """Return Device object from Dolphin API response."""
        if not isinstance(data, dict) or not data:
            return self

        if API_KEY_POWER in data:
            self.power = data[API_KEY_POWER] == API_STATE_ON

        self.energy = data.get(API_KEY_ENERGY)
        if API_KEY_TEMPERATURE in data:
            self.temperature = data[API_KEY_TEMPERATURE]
        if API_KEY_TARGET_TEMPERATURE in data:
            self.targetTemperature = data[API_KEY_TARGET_TEMPERATURE]

        _shower_temperature = data.get(API_KEY_SHOWER_TEMPERATURE)
        if isinstance(_shower_temperature, list):
            self.showerTemperature = _shower_temperature

        self.shabbat = data.get(API_KEY_SHABBAT) == API_STATE_ON

        if API_KEY_FIXED_TEMPERATURE in data:
            self.fixedTemperature = data[API_KEY_FIXED_TEMPERATURE] == API_STATE_ON

        raw_est = data.get(API_KEY_ESTIMATED_TARGET_TIME)
        if isinstance(raw_est, str):
            stripped = raw_est.strip()
            self.estimatedTargetTime = stripped if stripped else None
        else:
            self.estimatedTargetTime = None

        return self


def _to_float(value: Any) -> float | None:
    """Convert numeric value or string to finite float, else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        parsed = float(value)
    elif isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
    else:
        return None
    return parsed if math.isfinite(parsed) else None


def _to_int(value: Any) -> int | None:
    """Convert int or numeric string to int, or None on invalid input."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _to_scalar_str(value: Any) -> str:
    """Convert str or non-bool int to stripped string, else empty string."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return ""
    return str(value).strip()


def _to_passthrough_str(
    value: Any,
    default: str = TIMER_DEFAULT_PASSTHROUGH_VALUE,
) -> str:
    """Convert an API passthrough scalar to string, falling back to default."""
    if isinstance(value, bool):
        return TIMER_BOOL_TRUE_VALUE if value else TIMER_DEFAULT_PASSTHROUGH_VALUE
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return str(int(value)) if value.is_integer() else str(value)
        return default
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else default
    return default


def _parse_timer_days(value: Any) -> list[str]:
    """Parse a comma-separated day string into stripped day tokens."""
    day_str = _to_scalar_str(value)
    return [d.strip() for d in day_str.split(TIMER_DAY_SEPARATOR) if d.strip()]


def _parse_common_timer_fields(data: Any) -> tuple[str, bool, list[str], str] | None:
    """Validate timer payload dict and return (id, is_active, days, label)."""
    if not isinstance(data, dict):
        return None

    timer_id = _to_scalar_str(data.get(TIMER_KEY_ID))
    if not timer_id:
        return None

    is_active = parse_bool_flag(
        data.get(TIMER_KEY_IS_ACTIVE, ""),
        true_value=TIMER_ACTIVE_VALUE,
    )
    days = _parse_timer_days(data.get(TIMER_KEY_DAY))
    label = _to_scalar_str(data.get(TIMER_KEY_LABEL))
    return timer_id, is_active, days, label
