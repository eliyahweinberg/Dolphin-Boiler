from __future__ import annotations

import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)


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
            self.api = data
        elif isinstance(data, list):
            self.device = data


class Device:
    """Object holding all information of Dolphin device."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.power: bool = False
        self.energy: float = 0
        self.temperature: float | None = None
        self.targetTemperature: float | None = None
        self.showerTemperature: list[dict[str, Any]] | None = None
        self.shabbat: bool = False
        self.fixedTemperature: bool = False
        if data is not None:
            self.update_from_dict(data)

    def update_from_dict(self, data: dict[str, Any] | None) -> Device:
        """Return Device object from Dolphin API response."""
        if not isinstance(data, dict):
            return self

        if _power := data.get("Power"):
            self.power = _power == "ON"

        if _energy := data.get("Energy"):
            self.energy = _energy
        else:
            self.energy = 0

        if _temperature := data.get("Temperature"):
            self.temperature = _temperature if _temperature > 0 else None

        if _targetTemperature := data.get("targetTemperature"):
            self.targetTemperature = _targetTemperature if _targetTemperature > 0 else 20

        if _showerTemperature := data.get("showerTemperature"):
            self.showerTemperature = _showerTemperature

        if _shabbat := data.get("Shabbat"):
            self.shabbat = _shabbat == "ON"

        if _fixedTemperature := data.get("fixedTemperature"):
            self.fixedTemperature = _fixedTemperature == "ON"

        return self
