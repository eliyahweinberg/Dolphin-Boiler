"""Unit tests for the Dolphin shower portion counter module."""

from __future__ import annotations

import math
from typing import Any

import pytest

from custom_components.dolphin_boiler.const import (
    DEFAULT_SHOWER_BASE_TEMP,
    MAX_TEMP,
    MIN_TEMP,
)
from custom_components.dolphin_boiler.shower_counter import (
    build_shower_portion_table,
    parse_shower_points,
)


class TestParseShowerPoints:
    """Tests for parse_shower_points."""

    def test_parses_explicit_drop_and_temp(self) -> None:
        raw: list[dict[str, Any]] = [
            {"drop": 2, "temp": 44},
            {"drop": 1, "temp": 38},
            {"drop": 3, "temp": 50},
        ]
        assert parse_shower_points(raw) == ((1, 38.0), (2, 44.0), (3, 50.0))

    def test_falls_back_to_one_based_index_when_drop_missing(self) -> None:
        raw: list[dict[str, Any]] = [
            {"temp": 38},
            {"temp": 44},
            {"drop": None, "temp": 50},
        ]
        assert parse_shower_points(raw) == ((1, 38.0), (2, 44.0), (3, 50.0))

    def test_parses_numeric_strings_and_floats(self) -> None:
        raw: list[dict[str, Any]] = [
            {"drop": "1", "temp": "38.5"},
            {"drop": 2.0, "temp": " 44 "},
            {"temp": 50.25},
        ]
        assert parse_shower_points(raw) == ((1, 38.5), (2, 44.0), (3, 50.25))

    def test_keeps_more_than_six_entries(self) -> None:
        raw: list[dict[str, Any]] = [
            {"drop": i, "temp": 32 + i * 6} for i in range(1, 9)
        ]
        parsed = parse_shower_points(raw)
        assert len(parsed) == 8
        assert parsed[-1] == (8, 80.0)

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            [],
            [{"temp": None}],
            [{"temp": True}],
            [{"temp": False}],
            [{"temp": float("nan")}],
            [{"temp": float("inf")}],
            [{"temp": float("-inf")}],
            [{"temp": "nan"}],
            [{"temp": "inf"}],
            [{"temp": 0}],
            [{"temp": 0.0}],
            [{"temp": -10}],
            [{"temp": "-5"}],
            [{"temp": ""}],
            [{"temp": "not-a-number"}],
            [{}],
        ],
    )
    def test_rejects_invalid_and_empty_entries(
        self, raw: list[dict[str, Any]] | None
    ) -> None:
        assert parse_shower_points(raw) == ()

    def test_filters_invalid_items_and_preserves_valid_indices(self) -> None:
        raw: list[Any] = [
            {"temp": 38},
            "not-a-dict",
            {"temp": True},
            {"drop": True, "temp": 44},
            {"drop": -1, "temp": 50},
            {"temp": "bad"},
            {"drop": 7, "temp": 74},
        ]
        assert parse_shower_points(raw) == (
            (1, 38.0),
            (4, 44.0),
            (5, 50.0),
            (7, 74.0),
        )


class TestShowerPortionTable:
    """Tests for build_shower_portion_table and ShowerPortionTable.calculate."""

    def test_empty_points_returns_none(self) -> None:
        assert build_shower_portion_table(()) is None

    @pytest.mark.parametrize(
        ("temp", "expected"),
        [
            (38, 1),
            (44, 2),
            (50, 3),
            (56, 4),
            (62, 5),
            (68, 6),
        ],
    )
    def test_exact_temperature_matches_return_int(
        self, temp: float, expected: int
    ) -> None:
        table = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 50.0), (4, 56.0), (5, 62.0), (6, 68.0))
        )
        assert table is not None
        result = table.calculate(temp)
        assert result == expected
        assert type(result) is int

    @pytest.mark.parametrize(
        ("temp", "expected"),
        [
            (40, 1.3),
            (41, 1.5),
            (35, 0.5),
        ],
    )
    def test_canonical_fractional_interpolation(
        self, temp: float, expected: float
    ) -> None:
        table = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 50.0), (4, 56.0), (5, 62.0), (6, 68.0))
        )
        assert table is not None
        result = table.calculate(temp)
        assert result == expected
        assert type(result) is float

    @pytest.mark.parametrize(
        ("temp", "expected", "expected_type"),
        [
            (34, 0.2, float),
            (41, 1, int),
            (45.5, 1.4, float),
            (53, 2.5, float),
            (65, 4, int),
        ],
    )
    def test_live_like_uneven_intervals(
        self, temp: float, expected: int | float, expected_type: type[int | float]
    ) -> None:
        table = build_shower_portion_table(
            ((1, 41.0), (2, 50.0), (3, 56.0), (4, 65.0))
        )
        assert table is not None
        result = table.calculate(temp)
        assert result == expected
        assert type(result) is expected_type

    def test_below_one_shower_uses_first_step_interval(self) -> None:
        table = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 50.0), (4, 56.0), (5, 62.0), (6, 68.0))
        )
        assert table is not None
        assert table.min_temp == 32.0
        assert table.calculate(35) == 0.5

        at_min = table.calculate(32)
        assert at_min == 0
        assert type(at_min) is int

        below_min = table.calculate(20)
        assert below_min == 0
        assert type(below_min) is int

    def test_single_shower_above_default_base_temp(self) -> None:
        assert DEFAULT_SHOWER_BASE_TEMP == 32
        table = build_shower_portion_table(((1, 42.0),))
        assert table is not None
        assert table.min_temp == 32.0

        mid = table.calculate(37)
        assert mid == 0.5
        assert type(mid) is float

        for temp, expected in ((32, 0), (25, 0), (42, 1), (50, 1)):
            result = table.calculate(temp)
            assert result == expected
            assert type(result) is int

    @pytest.mark.parametrize("first_temp", [30.0, 32.0])
    def test_single_shower_at_or_below_default_base_temp(
        self, first_temp: float
    ) -> None:
        table = build_shower_portion_table(((1, first_temp),))
        assert table is not None
        assert table.min_temp == first_temp
        assert table.segments == ()

        below = table.calculate(first_temp - 1)
        assert below == 0
        assert type(below) is int

        exact = table.calculate(first_temp)
        assert exact == 1
        assert type(exact) is int

        above = table.calculate(first_temp + 5)
        assert above == 1
        assert type(above) is int

    def test_above_max_temp_caps_at_six_or_higher_api_count(self) -> None:
        table_six = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 50.0), (4, 56.0), (5, 62.0), (6, 68.0))
        )
        assert table_six is not None
        assert table_six.max_showers == 6
        capped_six = table_six.calculate(75)
        assert capped_six == 6
        assert type(capped_six) is int

        table_eight = build_shower_portion_table(
            tuple((i, float(32 + i * 6)) for i in range(1, 9))
        )
        assert table_eight is not None
        assert table_eight.max_showers == 8
        assert table_eight.calculate(74) == 7
        capped_eight = table_eight.calculate(85)
        assert capped_eight == 8
        assert type(capped_eight) is int

    def test_fewer_than_six_entries_supported(self) -> None:
        table = build_shower_portion_table(((1, 40.0), (2, 50.0)))
        assert table is not None
        assert table.min_temp == 30.0
        assert table.max_showers == 2
        assert table.calculate(35) == 0.5
        assert table.calculate(45) == 1.5
        assert table.calculate(60) == 2

    def test_duplicate_and_non_ascending_temperatures(self) -> None:
        dup_start = build_shower_portion_table(((1, 38.0), (2, 38.0), (3, 44.0)))
        assert dup_start is not None
        assert dup_start.min_temp == 38.0
        assert dup_start.calculate(37) == 0
        assert dup_start.calculate(38) == 2
        assert dup_start.calculate(41) == 2.5
        assert dup_start.calculate(44) == 3

        non_asc = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 40.0), (4, 50.0))
        )
        assert non_asc is not None
        assert non_asc.calculate(41) == 2
        assert non_asc.calculate(45) == 3.2

        strictly_desc = build_shower_portion_table(((1, 50.0), (2, 44.0)))
        assert strictly_desc is not None
        assert strictly_desc.segments == ()
        assert strictly_desc.max_temp == 50.0
        assert strictly_desc.calculate(40) == 0
        assert strictly_desc.calculate(45) == 0
        assert strictly_desc.calculate(50) == 2

    def test_base_temp_scales_by_drop_step(self) -> None:
        table = build_shower_portion_table(((2, 40.0), (4, 52.0)))
        assert table is not None
        # drop_step=2, temp_per_drop=6 -> base_temp = 40 - 2*6 = 28.0
        assert table.min_temp == 28.0
        assert table.calculate(34) == 1
        assert table.calculate(46) == 3

    def test_lookup_maps_bounded_on_extreme_inputs(self) -> None:
        table = build_shower_portion_table(((1, -200.0), (500, 500.0)))
        assert table is not None
        assert min(table.degrees_to_showers) >= -50
        assert max(table.degrees_to_showers) <= 120
        assert len(table.showers_to_degrees) <= 1001
        assert table.get_showers(200) is not None
        assert table.get_degrees(250) is not None
        assert table.get_degrees(500) == 500

    @pytest.mark.parametrize(
        "temp", [None, True, False, float("nan"), math.inf, -math.inf]
    )
    def test_invalid_temperatures_return_none(self, temp: float | None) -> None:
        table = build_shower_portion_table(((1, 38.0), (2, 44.0)))
        assert table is not None
        assert table.calculate(temp) is None

    @pytest.mark.parametrize(
        ("temp", "expected", "expected_type"),
        [
            (32.3, 0, int),
            (40.7, 0.9, float),
            (41.9, 1, int),
        ],
    )
    def test_fractional_temperatures_floor_to_whole_degree_lookup(
        self,
        temp: float,
        expected: int | float,
        expected_type: type[int | float],
    ) -> None:
        table = build_shower_portion_table(((1, 41.0), (2, 50.0)))
        assert table is not None
        result = table.get_showers(temp)
        assert result == expected
        assert type(result) is expected_type


class TestBidirectionalLookupMaps:
    """Tests for pre-computed degrees_to_showers and showers_to_degrees maps."""

    def test_degrees_to_showers_map_covers_system_bounds_and_is_immutable(
        self,
    ) -> None:
        table = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 50.0), (4, 56.0), (5, 62.0), (6, 68.0))
        )
        assert table is not None
        assert MIN_TEMP in table.degrees_to_showers
        assert MAX_TEMP in table.degrees_to_showers
        assert table.degrees_to_showers[MIN_TEMP] == 0
        assert table.degrees_to_showers[38] == 1
        assert table.degrees_to_showers[40] == 1.3
        assert table.degrees_to_showers[68] == 6
        assert table.degrees_to_showers[MAX_TEMP] == 6

        with pytest.raises(TypeError):
            table.degrees_to_showers[40] = 99  # type: ignore[index]

    def test_showers_to_degrees_map_covers_all_tenth_steps_and_is_immutable(
        self,
    ) -> None:
        table = build_shower_portion_table(
            ((1, 38.0), (2, 44.0), (3, 50.0), (4, 56.0), (5, 62.0), (6, 68.0))
        )
        assert table is not None
        # 0.0 through 6.0 in 0.1 steps -> 61 entries.
        assert len(table.showers_to_degrees) == 61
        assert table.get_degrees(0) == 32
        assert table.get_degrees(0.5) == 35
        assert table.get_degrees(1) == 38
        assert table.get_degrees(1.3) == 40
        assert table.get_degrees(1.5) == 41
        assert table.get_degrees(2) == 44
        assert table.get_degrees(6) == 68
        # Clamping outside bounds.
        assert table.get_degrees(-1) == 32
        assert table.get_degrees(10) == 68

        with pytest.raises(TypeError):
            table.showers_to_degrees[1] = 99  # type: ignore[index]

    @pytest.mark.parametrize(
        "showers", [None, True, False, float("nan"), math.inf, -math.inf]
    )
    def test_get_degrees_invalid_inputs_return_none(
        self, showers: float | None
    ) -> None:
        table = build_shower_portion_table(((1, 38.0), (2, 44.0)))
        assert table is not None
        assert table.get_degrees(showers) is None

    def test_get_degrees_handles_duplicate_and_descending_temperatures(self) -> None:
        dup = build_shower_portion_table(((1, 38.0), (2, 38.0), (3, 44.0)))
        assert dup is not None
        assert dup.get_degrees(0) == 38
        assert dup.get_degrees(1) == 38
        assert dup.get_degrees(2) == 38
        assert dup.get_degrees(2.5) == 41
        assert dup.get_degrees(3) == 44

        desc = build_shower_portion_table(((1, 50.0), (2, 44.0)))
        assert desc is not None
        assert desc.get_degrees(0) == 50
        assert desc.get_degrees(1) == 50
        assert desc.get_degrees(2) == 50

    def test_degrees_to_showers_extends_above_max_temp(self) -> None:
        table = build_shower_portion_table(
            tuple((i, float(32 + i * 6)) for i in range(1, 9))
        )
        assert table is not None
        assert table.max_temp == 80.0
        assert table.max_temp > MAX_TEMP
        assert 80 in table.degrees_to_showers
        assert table.degrees_to_showers[80] == 8
        assert table.degrees_to_showers[74] == 7

    def test_degrees_to_showers_extends_below_min_temp(self) -> None:
        table = build_shower_portion_table(((1, 20.0), (2, 25.0)))
        assert table is not None
        assert table.min_temp == 15.0
        assert table.min_temp < MIN_TEMP
        assert 15 in table.degrees_to_showers
        assert table.degrees_to_showers[15] == 0
        assert table.degrees_to_showers[18] == 0.6
