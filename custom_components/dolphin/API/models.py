from __future__ import annotations

import logging
from typing import Any

from ..const import API_AUTH_FAILED, MIN_TEMP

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


def _to_float(value: Any) -> float | None:
    """Convert int, float, or numeric string to float, or None on invalid input."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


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
        self.power: bool = False
        self._energy: float = 0
        self._temperature: float | None = None
        self._targetTemperature: float | None = None
        self.showerTemperature: list[dict[str, Any]] | None = None
        self.shabbat: bool = False
        self.fixedTemperature: bool = False
        self.estimatedTargetTime: str | None = None
        if data is not None:
            self.update_from_dict(data)

    @property
    def energy(self) -> float:
        """Return device energy consumption."""
        return self._energy

    @energy.setter
    def energy(self, value: Any) -> None:
        parsed = _to_float(value)
        self._energy = parsed if parsed is not None else 0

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
        self._targetTemperature = (
            parsed if parsed is not None and parsed > 0 else MIN_TEMP
        )

    def update_from_dict(self, data: dict[str, Any] | None) -> Device:
        """Return Device object from Dolphin API response."""
        if not isinstance(data, dict):
            return self

        if _power := data.get(API_KEY_POWER):
            self.power = _power == API_STATE_ON

        if API_KEY_ENERGY in data:
            self.energy = data[API_KEY_ENERGY]
        if API_KEY_TEMPERATURE in data:
            self.temperature = data[API_KEY_TEMPERATURE]
        if API_KEY_TARGET_TEMPERATURE in data:
            self.targetTemperature = data[API_KEY_TARGET_TEMPERATURE]

        _shower_temperature = data.get(API_KEY_SHOWER_TEMPERATURE)
        if isinstance(_shower_temperature, list):
            self.showerTemperature = _shower_temperature

        if _shabbat := data.get(API_KEY_SHABBAT):
            self.shabbat = _shabbat == API_STATE_ON

        if _fixed_temperature := data.get(API_KEY_FIXED_TEMPERATURE):
            self.fixedTemperature = _fixed_temperature == API_STATE_ON

        if API_KEY_ESTIMATED_TARGET_TIME in data:
            raw_est = data[API_KEY_ESTIMATED_TARGET_TIME]
            if isinstance(raw_est, str):
                stripped = raw_est.strip()
                self.estimatedTargetTime = stripped if stripped else None
            else:
                self.estimatedTargetTime = None
        elif not self.power:
            self.estimatedTargetTime = None

        return self
