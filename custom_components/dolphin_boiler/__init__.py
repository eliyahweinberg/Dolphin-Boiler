"""Dolphin integration."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .API.dolphin import Dolphin, User
from .const import API_AUTH_FAILED, CONF_PASSWORD, CONF_USERNAME, DOMAIN, PLATFORMS
from .coordinator import UpdateCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    if not isinstance(username, str) or not isinstance(password, str):
        return False

    session = async_get_clientsession(hass)
    dolphin = Dolphin(session)
    user = User()
    user.email = username
    user = await dolphin.getAPIKey(user, password)
    if not user.api or user.api == API_AUTH_FAILED:
        raise ConfigEntryNotReady("Failed to authenticate with Dolphin API")
    try:
        user = await dolphin.getDevices(user)
    except Exception as err:
        raise ConfigEntryNotReady(
            f"Failed to fetch devices from Dolphin API: {err}"
        ) from err

    coordinator = UpdateCoordinator(hass, entry, dolphin, user)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    ent_reg = er.async_get(hass)
    for ent_entry in list(er.async_entries_for_config_entry(ent_reg, entry.entry_id)):
        if ent_entry.domain == Platform.CLIMATE:
            ent_reg.async_remove(ent_entry.entity_id)

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]
        raise

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload Dolphin config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]

    return unload_ok
