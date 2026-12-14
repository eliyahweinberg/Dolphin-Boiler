"""Dolphin integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .API.dolphin import Dolphin, DolphinAuthError, DolphinError
from .API.dolphin_native import DolphinNative
from .config_flow import is_native_api_enabled
from .const import (
    DOMAIN,
    DROP_SWITCH_COUNT,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    PLATFORMS,
    TIMER_UNIQUE_ID_MARKERS,
)
from .coordinator import UpdateCoordinator, extract_entry_credentials
from .outage import get_outage_tracker
from .services import async_register_services, async_unregister_services

_NON_TIMER_SWITCH_SUFFIXES = (
    "_sabbath_mode",
    "_fixed_temperature",
    *(f"_drop{i}" for i in range(1, DROP_SWITCH_COUNT + 1)),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Dolphin from a config entry."""
    username, password = extract_entry_credentials(entry)

    dolphin = Dolphin(async_get_clientsession(hass))
    outage_tracker = get_outage_tracker(hass)
    coordinator = UpdateCoordinator(hass, entry, dolphin)
    try:
        await coordinator.async_ensure_user()
    except DolphinAuthError as err:
        raise ConfigEntryError(str(err)) from err
    except DolphinError as err:
        outage_tracker.mark_down(entry.entry_id, err)
        raise ConfigEntryNotReady(str(err)) from err

    try:
        native_api = await _async_create_native_client(hass, entry, username, password)
    except ConfigEntryNotReady as err:
        outage_tracker.mark_down(entry.entry_id, err)
        raise
    coordinator.native_api = native_api

    await coordinator.async_config_entry_first_refresh()

    try:
        await coordinator.async_fetch_energy_meters()
    except DolphinError as err:
        outage_tracker.mark_down(entry.entry_id, err)
        raise ConfigEntryNotReady(str(err)) from err
    outage_tracker.mark_up(entry.entry_id)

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


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up outage state when a Dolphin config entry is removed."""
    get_outage_tracker(hass).mark_up(entry.entry_id)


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
