"""Canonical and edge-case payloads for all Dolphin Cloud PHP endpoints."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

TEST_USERNAME = "user@example.com"
TEST_PASSWORD = "secret-password"
TEST_API_KEY = "test-api-key-12345"

DEVICE_ID_PRIMARY = "DOLPHIN_001"
DEVICE_NICKNAME_PRIMARY = "Master Boiler"
DEVICE_ID_SECONDARY = "DOLPHIN_002"
DEVICE_NICKNAME_SECONDARY = "Guest Boiler"
DEVICE_ID_NO_NICKNAME = "DOLPHIN_NO_NICK"

API_ENDPOINTS: dict[str, str] = {
    "get_api_key": "/HA/V1/getAPIkey.php",
    "get_devices": "/HA/V1/getDevices.php",
    "get_main_screen_data": "/HA/V1/getMainScreenData.php",
    "is_energy_meter": "/HA/V1/isEnergyMeter.php",
    "turn_on_manually": "/HA/V1/turnOnManually.php",
    "turn_off_manually": "/HA/V1/turnOffManually.php",
    "enable_shabbat": "/HA/V1/enableShabbat.php",
    "disable_shabbat": "/HA/V1/disableShabbat.php",
    "set_fixed_temperature": "/HA/V1/setFixedTemperature.php",
    "turn_off_fixed_temperature": "/HA/V1/turnOffFixedTemperature.php",
}

DEFAULT_SHOWER_TEMPERATURES: tuple[int, ...] = (38, 44, 50, 56, 62, 68)
DEFAULT_ESTIMATED_TARGET_TIME = "14:30"

HTML_ERROR_BODY = "<html><body><h1>502 Bad Gateway</h1></body></html>"
MALFORMED_JSON_BODY = "{not valid json"
AUTH_FAILED_BODY = "failed"


def make_shower_temperatures(
    temps: tuple[int, ...] | list[int] | None = None,
) -> list[dict[str, int]]:
    """Build a showerTemperature payload list."""
    values = DEFAULT_SHOWER_TEMPERATURES if temps is None else temps
    return [{"temp": temp} for temp in values]


def make_devices_payload(
    devices: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build a canonical getDevices.php JSON list payload."""
    if devices is not None:
        return deepcopy(devices)
    return [
        {
            "deviceName": DEVICE_ID_PRIMARY,
            "nickname": DEVICE_NICKNAME_PRIMARY,
        }
    ]


def make_multi_devices_payload() -> list[dict[str, Any]]:
    """Build a multi-device getDevices.php JSON list payload."""
    return [
        {
            "deviceName": DEVICE_ID_PRIMARY,
            "nickname": DEVICE_NICKNAME_PRIMARY,
        },
        {
            "deviceName": DEVICE_ID_SECONDARY,
            "nickname": DEVICE_NICKNAME_SECONDARY,
        },
    ]


def make_main_screen_data(**overrides: Any) -> dict[str, Any]:
    """Build a canonical getMainScreenData.php payload with optional overrides."""
    payload: dict[str, Any] = {
        "Power": "OFF",
        "Energy": 0,
        "Temperature": 42,
        "targetTemperature": 55,
        "showerTemperature": make_shower_temperatures(),
        "Shabbat": "OFF",
        "fixedTemperature": "OFF",
    }
    payload.update(deepcopy(overrides))
    return payload


def make_energy_meter_payload(enabled: bool | str | int = True) -> dict[str, Any]:
    """Build an isEnergyMeter.php payload."""
    if isinstance(enabled, bool):
        value: str | int = "1" if enabled else "0"
    else:
        value = enabled
    return {"isEnergyMeter": value}


def make_command_ok_payload() -> dict[str, str]:
    """Build a standard command acknowledgement payload."""
    return {"status": "ok"}


MAIN_SCREEN_HEATING: dict[str, Any] = make_main_screen_data(
    Power="ON",
    Energy=11.4,
    Temperature=48,
    targetTemperature=60,
    estimatedTargetTime=DEFAULT_ESTIMATED_TARGET_TIME,
)

MAIN_SCREEN_SHABBAT: dict[str, Any] = make_main_screen_data(
    Shabbat="ON",
)

MAIN_SCREEN_FIXED_TEMP: dict[str, Any] = make_main_screen_data(
    Power="ON",
    Energy=10.2,
    fixedTemperature="ON",
)

MAIN_SCREEN_FALSY_ZEROS: dict[str, Any] = make_main_screen_data(
    Energy=0.0,
    Temperature=0,
    targetTemperature=0,
)

MAIN_SCREEN_STRING_NUMBERS: dict[str, Any] = make_main_screen_data(
    Energy="9.25",
    Temperature="45.5",
    targetTemperature="60",
)

MAIN_SCREEN_INVALID_TYPES: dict[str, Any] = {
    "Power": "OFF",
    "Energy": "err",
    "Temperature": "N/A",
    "targetTemperature": True,
    "showerTemperature": "not-a-list",
    "Shabbat": "OFF",
    "fixedTemperature": "OFF",
}
