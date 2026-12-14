from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "dolphin_boiler"
MANUFACTURER = "Dolphin"
DEFAULT_DEVICE_NAME = "Dolphin"

CONF_USERNAME = "Username"
CONF_PASSWORD = "Password"
CONF_ENABLE_NATIVE_API = "enable_native_api"
CONF_ENABLE_SCHEDULE_LABEL = "enable_schedule_label"
CONF_SCHEDULE_LABEL_NAME = "schedule_label_name"

UPDATE_INTERVAL = timedelta(seconds=30)
OFFLINE_NOTIFY_AFTER = timedelta(minutes=2)
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SENSOR,
    Platform.WATER_HEATER,
]

BINARY_SENSOR_CONNECTIVITY_SUFFIX = "connectivity"
BINARY_SENSOR_CONNECTIVITY_NAME = "Cloud connection"

MIN_TEMP = 20
MAX_TEMP = 71
TARGET_TEMP_STEP = 1
DROP_SWITCH_COUNT = 6
MIN_TRIGGER_THRESHOLD = 0
MAX_TRIGGER_THRESHOLD = 20

SHOWER_TEMP_KEY = "temp"
SHOWER_DROP_KEY = "drop"
MIN_SHOWER_COUNT = 0
DEFAULT_SHOWER_BASE_TEMP = 32
SHOWER_COUNT_PRECISION = 1
SHOWER_SHORT_LABEL = "shw"
TITLE_TEMP_SEPARATOR = " · "
DEGREE_SYMBOL = "°"
UNIT_SHOWERS = "showers"
SHOWER_LABEL_SINGULAR = "Shower"
SHOWER_LABEL_PLURAL = "Showers"
SENSOR_AVAILABLE_SHOWERS_SUFFIX = "available_showers"
SENSOR_AVAILABLE_SHOWERS_NAME = "Available showers"
SENSOR_AVAILABLE_SHOWERS_ICON = "mdi:shower"

API_AUTH_FAILED = "failed"
ENERGY_METER_ENABLED = "1"
ENERGY_METER_DISABLED = "0"

ATTR_ESTIMATED_TARGET_TIME = "estimated_target_time"
SCHEDULE_UNIQUE_ID_MARKER = "_schedule_"
FIXED_SCHEDULE_UNIQUE_ID_MARKER = "_fixed_schedule_"
LEGACY_TIMER_UNIQUE_ID_MARKER = "_timer_"
TIMER_UNIQUE_ID_MARKERS = (
    SCHEDULE_UNIQUE_ID_MARKER,
    LEGACY_TIMER_UNIQUE_ID_MARKER,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
)
FIXED_TEMP_SCHEDULE_MODE_SUFFIX = "_fixed_temperature_schedule_mode"
SCHEDULE_LABEL_NAME = "Dolphin Boiler Schedule"
SCHEDULE_LABEL_ICON = "mdi:timer-outline"

SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_EDIT_SCHEDULE = "edit_schedule"
SERVICE_DELETE_SCHEDULE = "delete_schedule"
SERVICE_SET_FIXED_SCHEDULE = "set_fixed_schedule"
SERVICE_EDIT_FIXED_SCHEDULE = "edit_fixed_schedule"
SERVICE_DELETE_FIXED_SCHEDULE = "delete_fixed_schedule"
ATTR_SCHEDULE_ID = "schedule_id"
ATTR_DEVICE_NAME = "device_name"
ATTR_TIME = "time"
ATTR_BEGIN_TIME = "begin_time"
ATTR_END_TIME = "end_time"
ATTR_TARGET_TIME_ONLY = "target_time_only"
ATTR_DAYS = "days"
ATTR_IS_ONCE = "is_once"
ATTR_QUANTITY = "quantity"
ATTR_TEMPERATURE = "temperature"
ATTR_TRIGGER_THRESHOLD = "trigger_threshold"
ATTR_PREHEAT_FOR_START_TIME = "preheat_for_start_time"
ATTR_LABEL = "label"
VALID_TIMER_DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
SCHEDULE_DAYS_DAILY = "Daily"
SCHEDULE_DAYS_ONCE = "Once"
SCHEDULE_DAYS_RANGE_MIN_LENGTH = 3
SCHEDULE_DAYS_RANGE_SEPARATOR = "-"
SCHEDULE_DAYS_LIST_SEPARATOR = ", "
