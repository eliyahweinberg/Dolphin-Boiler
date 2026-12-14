"""Cloud outage tracking and persistent notification management."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, OFFLINE_NOTIFY_AFTER

_OUTAGE_TRACKER_KEY: HassKey[OutageTracker] = HassKey(f"{DOMAIN}_outage_tracker")


class OutageTracker:
    """Track cloud outage durations and manage persistent notifications."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the outage tracker."""
        self._hass = hass
        self._down_since: dict[str, datetime] = {}

    def mark_down(self, entry_id: str, err: Exception) -> None:
        """Record an outage start time and notify once threshold is reached."""
        now = dt_util.utcnow()
        since = self._down_since.setdefault(entry_id, now)
        if now - since < OFFLINE_NOTIFY_AFTER:
            return

        local_since = dt_util.as_local(since).strftime("%Y-%m-%d %H:%M:%S")
        message = (
            f"Unable to reach Dolphin cloud since {local_since}. "
            f"Last error: {err}"
        )
        persistent_notification.async_create(
            self._hass,
            message,
            title="Dolphin unavailable",
            notification_id=self._notification_id(entry_id),
        )

    def mark_up(self, entry_id: str) -> None:
        """Clear outage state for an entry and dismiss any active notification."""
        if self._down_since.pop(entry_id, None) is not None:
            persistent_notification.async_dismiss(
                self._hass,
                self._notification_id(entry_id),
            )

    def _notification_id(self, entry_id: str) -> str:
        """Build the persistent notification ID for a config entry."""
        return f"{DOMAIN}_{entry_id}_offline"


def get_outage_tracker(hass: HomeAssistant) -> OutageTracker:
    """Return the Home Assistant-wide OutageTracker singleton."""
    if (tracker := hass.data.get(_OUTAGE_TRACKER_KEY)) is None:
        tracker = OutageTracker(hass)
        hass.data[_OUTAGE_TRACKER_KEY] = tracker
    return tracker
