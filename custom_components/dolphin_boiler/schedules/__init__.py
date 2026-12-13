"""Schedule handlers, form defaults, and dropdown helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .base import (
    BaseScheduleHandler,
    TimerChoice,
    build_device_select_schema,
    build_timer_select_schema,
    resolve_timer_choice,
)
from .base import collect_timer_choices as _collect_timer_choices
from .fixed import (
    FIXED_SCHEDULE,
    FixedScheduleHandler,
    FixedTimerFormDefaults,
    ValidatedFixedTimerInput,
)
from .regular import (
    REGULAR_SCHEDULE,
    RegularScheduleHandler,
    TimerFormDefaults,
    ValidatedTimerInput,
)

if TYPE_CHECKING:
    from ..coordinator import UpdateCoordinator

ALL_SCHEDULE_HANDLERS: tuple[BaseScheduleHandler[Any, Any, Any], ...] = (
    REGULAR_SCHEDULE,
    FIXED_SCHEDULE,
)


def get_schedule_handler(is_fixed: bool) -> BaseScheduleHandler[Any, Any, Any]:
    """Return the schedule handler singleton for the requested schedule mode."""
    return FIXED_SCHEDULE if is_fixed else REGULAR_SCHEDULE


def collect_timer_choices(coordinator: UpdateCoordinator) -> list[TimerChoice]:
    """Collect TimerChoice entries for active-mode timers across devices."""
    return _collect_timer_choices(coordinator, get_schedule_handler)


__all__ = [
    "ALL_SCHEDULE_HANDLERS",
    "BaseScheduleHandler",
    "FIXED_SCHEDULE",
    "FixedScheduleHandler",
    "FixedTimerFormDefaults",
    "REGULAR_SCHEDULE",
    "RegularScheduleHandler",
    "TimerChoice",
    "TimerFormDefaults",
    "ValidatedFixedTimerInput",
    "ValidatedTimerInput",
    "build_device_select_schema",
    "build_timer_select_schema",
    "collect_timer_choices",
    "get_schedule_handler",
    "resolve_timer_choice",
]
