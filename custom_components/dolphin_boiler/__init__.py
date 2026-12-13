"""Dolphin integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .API.dolphin import Dolphin, User
from .API.dolphin_native import DolphinNative
from .config_flow import is_native_api_enabled
from .const import (
    API_AUTH_FAILED,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    DROP_SWITCH_COUNT,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    PLATFORMS,
    TIMER_UNIQUE_ID_MARKERS,
)
from .coordinator import UpdateCoordinator
from .services import async_register_services, async_unregister_services

_NON_TIMER_SWITCH_SUFFIXES = (
    "_sabbath_mode",
    "_fixed_temperature",
    *(f"_drop{i}" for i in range(1, DROP_SWITCH_COUNT + 1)),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Dolphin from a config entry."""
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    if not isinstance(username, str) or not isinstance(password, str):
        return False

    dolphin, user = await _async_create_dolphin_client(hass, username, password)
    native_api = await _async_create_native_client(hass, entry, username, password)
    coordinator = UpdateCoordinator(
        hass,
        entry,
        dolphin,
        user,
        native_api=native_api,
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    if native_api is None:
        _remove_stale_timer_entities(hass, entry, coordinator)

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]
        raise

    async_register_services(hass)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload Dolphin config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]
            async_unregister_services(hass)

    return unload_ok


def _is_timer_switch_unique_id(
    unique_id: str,
    timer_prefixes: tuple[str, ...],
) -> bool:
    """Return True if a switch entity unique_id identifies a native-API switch."""
    if timer_prefixes:
        return unique_id.startswith(timer_prefixes)
    return (
        any(marker in unique_id for marker in TIMER_UNIQUE_ID_MARKERS)
        or unique_id.endswith(FIXED_TEMP_SCHEDULE_MODE_SUFFIX)
    ) and not unique_id.endswith(_NON_TIMER_SWITCH_SUFFIXES)


async def _async_create_dolphin_client(
    hass: HomeAssistant,
    username: str,
    password: str,
) -> tuple[Dolphin, User]:
    """Authenticate legacy Dolphin client and fetch user devices."""
    dolphin = Dolphin(async_get_clientsession(hass))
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
    return dolphin, user


async def _async_create_native_client(
    hass: HomeAssistant,
    entry: ConfigEntry,
    username: str,
    password: str,
) -> DolphinNative | None:
    """Create and authenticate DolphinNative client when native API is enabled."""
    if not is_native_api_enabled(entry):
        return None
    native_api = DolphinNative(async_get_clientsession(hass), username, password)
    if not await native_api.login():
        raise ConfigEntryNotReady("Failed to authenticate with Dolphin native API")
    return native_api


def _remove_stale_timer_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: UpdateCoordinator,
) -> None:
    """Remove orphaned native-API switch registry entries when disabled."""
    ent_reg = er.async_get(hass)
    devices = tuple(coordinator.data or ())
    timer_prefixes = (
        *(
            f"{Platform.SWITCH}.{dev.lower()}{marker}"
            for dev in devices
            for marker in TIMER_UNIQUE_ID_MARKERS
        ),
        *(
            f"{Platform.SWITCH}.{dev.lower()}{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
            for dev in devices
        ),
    )
    for ent_entry in list(
        er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    ):
        if ent_entry.domain == Platform.SWITCH and _is_timer_switch_unique_id(
            ent_entry.unique_id,
            timer_prefixes,
        ):
            ent_reg.async_remove(ent_entry.entity_id)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload Dolphin config entry when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)
