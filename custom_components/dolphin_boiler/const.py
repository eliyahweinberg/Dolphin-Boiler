from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "dolphin_boiler"
MANUFACTURER = "Dolphin"
DEFAULT_DEVICE_NAME = "Dolphin"

CONF_USERNAME = "Username"
CONF_PASSWORD = "Password"
CONF_ENABLE_NATIVE_API = "enable_native_api"

UPDATE_INTERVAL = timedelta(seconds=30)
PLATFORMS: list[Platform] = [Platform.SWITCH, Platform.SENSOR, Platform.WATER_HEATER]

MIN_TEMP = 20
MAX_TEMP = 71
TARGET_TEMP_STEP = 1
DROP_SWITCH_COUNT = 6

SHOWER_TEMP_KEY = "temp"
SHOWER_DROP_KEY = "drop"
MIN_SHOWER_COUNT = 0
DEFAULT_SHOWER_BASE_TEMP = 32
SHOWER_COUNT_PRECISION = 1
UNIT_SHOWERS = "showers"
SENSOR_AVAILABLE_SHOWERS_SUFFIX = "available_showers"
SENSOR_AVAILABLE_SHOWERS_NAME = "Available showers"
SENSOR_AVAILABLE_SHOWERS_ICON = "mdi:shower"

API_AUTH_FAILED = "failed"
ENERGY_METER_ENABLED = "1"
ENERGY_METER_DISABLED = "0"

ATTR_ESTIMATED_TARGET_TIME = "estimated_target_time"
SCHEDULE_UNIQUE_ID_MARKER = "_schedule_"
LEGACY_TIMER_UNIQUE_ID_MARKER = "_timer_"

SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_EDIT_SCHEDULE = "edit_schedule"
SERVICE_DELETE_SCHEDULE = "delete_schedule"
ATTR_SCHEDULE_ID = "schedule_id"
ATTR_DEVICE_NAME = "device_name"
ATTR_TIME = "time"
ATTR_DAYS = "days"
ATTR_IS_ONCE = "is_once"
ATTR_QUANTITY = "quantity"
ATTR_LABEL = "label"
VALID_TIMER_DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
