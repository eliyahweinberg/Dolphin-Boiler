from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "dolphin_boiler"
MANUFACTURER = "Dolphin"
DEFAULT_DEVICE_NAME = "Dolphin"

CONF_USERNAME = "Username"
CONF_PASSWORD = "Password"

UPDATE_INTERVAL = timedelta(seconds=30)
PLATFORMS: list[Platform] = [Platform.SWITCH, Platform.SENSOR, Platform.WATER_HEATER]

MIN_TEMP = 20
MAX_TEMP = 71
TARGET_TEMP_STEP = 1
DROP_SWITCH_COUNT = 6

API_AUTH_FAILED = "failed"
ENERGY_METER_ENABLED = "1"
ENERGY_METER_DISABLED = "0"

ATTR_ESTIMATED_TARGET_TIME = "estimated_target_time"
