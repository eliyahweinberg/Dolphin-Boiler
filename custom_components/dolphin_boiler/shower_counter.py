"""Pure shower portion calculation helpers and lookup tables for Dolphin boilers."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .const import (
    DEFAULT_SHOWER_BASE_TEMP,
    MAX_TEMP,
    MIN_SHOWER_COUNT,
    MIN_TEMP,
    SHOWER_COUNT_PRECISION,
    SHOWER_DROP_KEY,
    SHOWER_TEMP_KEY,
)

_SHOWER_STEP_SCALE = 10**SHOWER_COUNT_PRECISION
_MIN_LOOKUP_DEGREE = -50
_MAX_LOOKUP_DEGREE = 120
_MAX_LOOKUP_SHOWERS = 100


@dataclass(frozen=True, slots=True)
class ShowerPortionSegment:
    """Linear interpolation segment between two shower thresholds."""

    start_temp: float
    end_temp: float
    base_showers: int
    end_showers: int
    portion_per_degree: float


@dataclass(frozen=True, slots=True)
class ShowerPortionTable:
    """Pre-computed bidirectional lookup tables for temperatures and showers."""

    source_points: tuple[tuple[int, float], ...]
    min_temp: float
    max_temp: float
    max_showers: int
    segments: tuple[ShowerPortionSegment, ...]
    degrees_to_showers: Mapping[int, int | float]
    showers_to_degrees: Mapping[int | float, int]

    def get_showers(self, temperature: float | None) -> int | float | None:
        """Look up available showers for a boiler temperature using floor rounding."""
        if not _is_valid_number(temperature):
            return None
        assert temperature is not None
        if temperature >= self.max_temp:
            return self.max_showers
        if temperature < self.min_temp:
            return MIN_SHOWER_COUNT

        floored_temp = math.floor(temperature)
        if floored_temp < self.min_temp:
            return MIN_SHOWER_COUNT
        if floored_temp in self.degrees_to_showers:
            return self.degrees_to_showers[floored_temp]
        return _calculate_showers_from_segments(
            floored_temp,
            self.segments,
            self.min_temp,
            self.max_temp,
            self.max_showers,
        )

    def calculate(self, temperature: float | None) -> int | float | None:
        """Return available showers for a boiler temperature, or None if invalid."""
        return self.get_showers(temperature)

    def get_degrees(self, showers: float | None) -> int | None:
        """Look up the integer temperature in °C for a target shower count."""
        if not _is_valid_number(showers):
            return None
        assert showers is not None
        if showers <= MIN_SHOWER_COUNT:
            return self.showers_to_degrees[MIN_SHOWER_COUNT]
        if showers >= self.max_showers:
            return self.showers_to_degrees.get(self.max_showers, round(self.max_temp))
        key = _format_shower_count(showers)
        if key in self.showers_to_degrees:
            return self.showers_to_degrees[key]
        return _calculate_degrees_from_segments(
            key,
            self.segments,
            self.min_temp,
            self.max_temp,
            self.max_showers,
        )


def parse_shower_points(
    raw_showers: list[dict[str, Any]] | None,
) -> tuple[tuple[int, float], ...]:
    """Parse valid (drop, temp) pairs from API showerTemperature payloads."""
    if not isinstance(raw_showers, list):
        return ()

    points_by_drop: dict[int, float] = {}
    for idx, item in enumerate(raw_showers, start=1):
        if not isinstance(item, dict):
            continue
        temp = _parse_positive_float(item.get(SHOWER_TEMP_KEY))
        if temp is None:
            continue
        drop = _parse_positive_int(item.get(SHOWER_DROP_KEY))
        points_by_drop[drop if drop is not None else idx] = temp

    return tuple(sorted(points_by_drop.items()))


def _normalize_monotonic_points(
    points: tuple[tuple[int, float], ...],
) -> list[tuple[int, float]]:
    """Collapse duplicate or non-monotonic temperatures to strictly rising steps."""
    normalized: list[tuple[int, float]] = [points[0]]
    running_max = points[0][1]
    for drop, temp in points[1:]:
        if temp > running_max:
            normalized.append((drop, temp))
            running_max = temp
        else:
            normalized[-1] = (drop, running_max)
    return normalized


def build_shower_portion_table(
    points: tuple[tuple[int, float], ...],
) -> ShowerPortionTable | None:
    """Build a ShowerPortionTable with lookup maps from (drop, temp) points."""
    if not points:
        return None

    base_temp = _compute_base_temp(points)
    normalized = _normalize_monotonic_points(points)
    first_drop, first_temp = normalized[0]

    segments: list[ShowerPortionSegment] = []
    if first_temp > base_temp:
        segments.append(
            _make_segment(base_temp, first_temp, MIN_SHOWER_COUNT, first_drop)
        )

    for (start_drop, start_temp), (end_drop, end_temp) in zip(
        normalized,
        normalized[1:],
        strict=False,
    ):
        segments.append(_make_segment(start_temp, end_temp, start_drop, end_drop))

    segment_tuple = tuple(segments)
    max_showers, max_temp = normalized[-1]
    return ShowerPortionTable(
        source_points=points,
        min_temp=base_temp,
        max_temp=max_temp,
        max_showers=max_showers,
        segments=segment_tuple,
        degrees_to_showers=_build_degrees_to_showers_map(
            segment_tuple,
            base_temp,
            max_temp,
            max_showers,
        ),
        showers_to_degrees=_build_showers_to_degrees_map(
            segment_tuple,
            base_temp,
            max_temp,
            max_showers,
        ),
    )


def _is_valid_number(value: float | None) -> bool:
    """Return True if value is a finite non-boolean number."""
    return (
        value is not None
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _parse_positive_int(value: Any) -> int | None:
    """Parse a positive integer, rejecting booleans and non-positive values."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and value > 0:
            return int(value)
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            parsed = int(cleaned)
        except ValueError:
            return None
        return parsed if parsed > 0 else None
    return None


def _parse_positive_float(value: Any) -> float | None:
    """Parse a finite positive float, rejecting booleans and non-positive values."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            parsed = float(cleaned)
        except ValueError:
            return None
    else:
        return None

    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return parsed


def _format_shower_count(value: float) -> int | float:
    """Round shower count to configured precision, returning int for whole numbers."""
    rounded = round(value, SHOWER_COUNT_PRECISION)
    return int(rounded) if rounded.is_integer() else rounded


def _compute_base_temp(points: tuple[tuple[int, float], ...]) -> float:
    """Compute the 0-shower baseline temperature below the first shower point."""
    first_drop, first_temp = points[0]
    if len(points) >= 2 and points[1][1] > first_temp:
        drop_step = points[1][0] - first_drop
        if drop_step > 0:
            temp_per_drop = (points[1][1] - first_temp) / drop_step
            return first_temp - first_drop * temp_per_drop
    if len(points) == 1 and first_temp > DEFAULT_SHOWER_BASE_TEMP:
        return float(DEFAULT_SHOWER_BASE_TEMP)
    return first_temp


def _make_segment(
    start_temp: float,
    end_temp: float,
    base_showers: int,
    end_showers: int,
) -> ShowerPortionSegment:
    """Create a ShowerPortionSegment from boundary temperatures and shower counts."""
    return ShowerPortionSegment(
        start_temp=start_temp,
        end_temp=end_temp,
        base_showers=base_showers,
        end_showers=end_showers,
        portion_per_degree=(end_showers - base_showers) / (end_temp - start_temp),
    )


def _calculate_showers_from_segments(
    temperature: float,
    segments: tuple[ShowerPortionSegment, ...],
    min_temp: float,
    max_temp: float,
    max_showers: int,
) -> int | float:
    """Calculate shower count for a temperature from linear interpolation segments."""
    if temperature >= max_temp:
        return max_showers
    if temperature < min_temp:
        return MIN_SHOWER_COUNT

    for segment in segments:
        if segment.start_temp <= temperature <= segment.end_temp:
            if temperature == segment.end_temp:
                return segment.end_showers
            if temperature == segment.start_temp:
                return segment.base_showers
            raw = (
                segment.base_showers
                + (temperature - segment.start_temp) * segment.portion_per_degree
            )
            return _format_shower_count(raw)

    return MIN_SHOWER_COUNT


def _calculate_degrees_from_segments(
    showers: float,
    segments: tuple[ShowerPortionSegment, ...],
    min_temp: float,
    max_temp: float,
    max_showers: int,
) -> int:
    """Calculate rounded integer temperature for a shower count from segments."""
    if showers <= MIN_SHOWER_COUNT:
        return round(min_temp)
    if showers >= max_showers:
        return round(max_temp)

    for segment in segments:
        if segment.base_showers <= showers <= segment.end_showers:
            if showers == segment.base_showers:
                return round(segment.start_temp)
            if showers == segment.end_showers:
                return round(segment.end_temp)
            raw_temp = (
                segment.start_temp
                + (showers - segment.base_showers) / segment.portion_per_degree
            )
            return round(raw_temp)
        if showers < segment.base_showers:
            return round(segment.start_temp)

    return round(max_temp)


def _build_degrees_to_showers_map(
    segments: tuple[ShowerPortionSegment, ...],
    min_temp: float,
    max_temp: float,
    max_showers: int,
) -> Mapping[int, int | float]:
    """Pre-compute integer degree to shower count lookup map."""
    min_degree = max(_MIN_LOOKUP_DEGREE, min(MIN_TEMP, math.floor(min_temp)))
    max_degree = min(_MAX_LOOKUP_DEGREE, max(MAX_TEMP, math.ceil(max_temp)))
    return MappingProxyType(
        {
            degree: _calculate_showers_from_segments(
                degree,
                segments,
                min_temp,
                max_temp,
                max_showers,
            )
            for degree in range(min_degree, max_degree + 1)
        }
    )


def _build_showers_to_degrees_map(
    segments: tuple[ShowerPortionSegment, ...],
    min_temp: float,
    max_temp: float,
    max_showers: int,
) -> Mapping[int | float, int]:
    """Pre-compute shower count (at configured precision steps) to integer °C map."""
    start_step = MIN_SHOWER_COUNT * _SHOWER_STEP_SCALE
    end_step = min(max_showers, _MAX_LOOKUP_SHOWERS) * _SHOWER_STEP_SCALE
    return MappingProxyType(
        {
            (key := _format_shower_count(step / _SHOWER_STEP_SCALE)): (
                _calculate_degrees_from_segments(
                    key,
                    segments,
                    min_temp,
                    max_temp,
                    max_showers,
                )
            )
            for step in range(start_step, end_step + 1)
        }
    )
