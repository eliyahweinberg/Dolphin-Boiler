from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "dolphin"
CONF_USERNAME = "Username"
CONF_PASSWORD = "Password"
UPDATE_INTERVAL = timedelta(seconds=30)
PLATFORMS: list[Platform] = [Platform.SWITCH, Platform.SENSOR, Platform.CLIMATE]
