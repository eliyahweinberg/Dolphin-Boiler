"""Form schema, input validation, and option helpers for HA schedule labels."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from ..const import (
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_SCHEDULE_LABEL_NAME,
    SCHEDULE_LABEL_NAME,
)

ERROR_SCHEDULE_LABEL_REQUIRED = "schedule_label_required"


def resolve_schedule_label_name(options: Mapping[str, Any] | None) -> str:
    """Return the configured HA schedule label name, or the default."""
    if options is None:
        return SCHEDULE_LABEL_NAME
    raw = options.get(CONF_SCHEDULE_LABEL_NAME)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return SCHEDULE_LABEL_NAME


def build_schedule_label_option_schema() -> vol.Schema:
    """Build schema for the schedule label toggle step."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_ENABLE_SCHEDULE_LABEL,
                default=False,
            ): bool,
        }
    )


def build_schedule_label_schema(default_label: str) -> vol.Schema:
    """Build schema for the schedule label name step."""
    return vol.Schema(
        {
            vol.Required(
                CONF_SCHEDULE_LABEL_NAME,
                default=default_label,
            ): str,
        }
    )


def parse_schedule_label_input(
    user_input: Mapping[str, Any],
) -> tuple[str, str, dict[str, str]]:
    """Return (cleaned_label, raw_label, errors) for schedule label submission."""
    raw_label = str(user_input.get(CONF_SCHEDULE_LABEL_NAME, ""))
    cleaned_label = raw_label.strip()
    if cleaned_label:
        return cleaned_label, raw_label, {}
    return "", raw_label, {CONF_SCHEDULE_LABEL_NAME: ERROR_SCHEDULE_LABEL_REQUIRED}
