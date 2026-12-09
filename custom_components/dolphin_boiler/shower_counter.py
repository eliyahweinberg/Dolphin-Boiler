"""Pure shower portion calculation helpers for Dolphin boiler temperatures."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .const import (
    DEFAULT_SHOWER_BASE_TEMP,
    MIN_SHOWER_COUNT,
    SHOWER_COUNT_PRECISION,
    SHOWER_DROP_KEY,
    SHOWER_TEMP_KEY,
)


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
    """Pre-computed lookup and interpolation table for available showers."""

    source_points: tuple[tuple[int, float], ...]
    min_temp: float
    max_temp: float
    max_showers: int
    segments: tuple[ShowerPortionSegment, ...]

    def calculate(self, temperature: float | None) -> int | float | None:
        """Return available showers for a boiler temperature, or None if invalid."""
        if (
            temperature is None
            or isinstance(temperature, bool)
            or not math.isfinite(temperature)
        ):
            return None
        if temperature >= self.max_temp:
            return self.max_showers
        if temperature < self.min_temp:
            return MIN_SHOWER_COUNT

        for segment in self.segments:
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
    first_temp = points[0][1]
    if len(points) >= 2 and points[1][1] > first_temp:
        return first_temp - (points[1][1] - first_temp)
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


def build_shower_portion_table(
    points: tuple[tuple[int, float], ...],
) -> ShowerPortionTable | None:
    """Build a ShowerPortionTable from sorted (drop, temp) points."""
    if not points:
        return None

    first_drop, first_temp = points[0]
    base_temp = _compute_base_temp(points)

    segments: list[ShowerPortionSegment] = []
    if first_temp > base_temp:
        segments.append(
            _make_segment(base_temp, first_temp, MIN_SHOWER_COUNT, first_drop)
        )

    for (start_drop, start_temp), (end_drop, end_temp) in zip(
        points, points[1:], strict=False
    ):
        if end_temp > start_temp:
            segments.append(
                _make_segment(start_temp, end_temp, start_drop, end_drop)
            )

    max_showers, max_temp = points[-1]
    return ShowerPortionTable(
        source_points=points,
        min_temp=base_temp,
        max_temp=max_temp,
        max_showers=max_showers,
        segments=tuple(segments),
    )
