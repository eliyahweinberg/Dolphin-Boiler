"""Dolphin integration."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .API.dolphin import Dolphin, User
from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN, PLATFORMS
from .coordinator import UpdateCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    if not isinstance(username, str) or not isinstance(password, str):
        return False

    dolphin = Dolphin()
    try:
        user = User()
        user.email = username
        user = await dolphin.getAPIKey(user, password)
        if not user.api or user.api == "failed":
            raise ConfigEntryNotReady("Failed to authenticate with Dolphin API")
        user = await dolphin.getDevices(user)

        coordinator = UpdateCoordinator(hass, entry, dolphin, user)
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await dolphin.close()
        raise

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload Dolphin config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: UpdateCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.dolphin.close()
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]

    return unload_ok
