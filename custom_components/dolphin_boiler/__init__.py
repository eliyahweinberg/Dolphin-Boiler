"""Dolphin integration."""

from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .API.dolphin import Dolphin, DolphinError, DolphinLoginError
from .API.dolphin_native import DolphinNative, DolphinNativeAuthError
from .config_flow import is_native_api_enabled
from .const import (
    CONF_USERNAME,
    DOMAIN,
    DROP_SWITCH_COUNT,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    PLATFORMS,
    TIMER_UNIQUE_ID_MARKERS,
)
from .coordinator import (
    DolphinConfigEntry,
    UpdateCoordinator,
    build_cloud_device_info,
    extract_entry_credentials,
)
from .outage import get_outage_tracker
from .services import async_register_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)

_NON_TIMER_SWITCH_SUFFIXES = (
    "_sabbath_mode",
    "_fixed_temperature",
    *(f"_drop{i}" for i in range(1, DROP_SWITCH_COUNT + 1)),
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Dolphin domain-level services."""
    async_register_services(hass)
    return True


async def async_migrate_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
) -> bool:
    """Migrate legacy config entries to normalized account unique_id."""
    if entry.minor_version < 2:
        raw_username = entry.data.get(CONF_USERNAME)
        if isinstance(raw_username, str) and raw_username.strip():
            account = raw_username.strip().lower()
            existing = hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, account
            )
            if existing is None or existing.entry_id == entry.entry_id:
                hass.config_entries.async_update_entry(
                    entry, unique_id=account, minor_version=2
                )
            else:
                _LOGGER.warning(
                    "Skipping unique_id migration for entry %s: "
                    "another Dolphin entry already uses %s",
                    entry.entry_id,
                    account,
                )
                hass.config_entries.async_update_entry(entry, minor_version=2)
        else:
            hass.config_entries.async_update_entry(entry, minor_version=2)
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
) -> bool:
    """Set up Dolphin from a config entry."""
    username, password = extract_entry_credentials(entry)

    dolphin = Dolphin(async_get_clientsession(hass))
    outage_tracker = get_outage_tracker(hass)
    coordinator = UpdateCoordinator(hass, entry, dolphin)
    try:
        await coordinator.async_ensure_user()
    except DolphinLoginError as err:
        outage_tracker.mark_up(entry.entry_id)
        raise ConfigEntryAuthFailed(str(err)) from err
    except DolphinError as err:
        outage_tracker.mark_down(entry.entry_id, err, title=entry.title)
        raise ConfigEntryNotReady(str(err)) from err

    try:
        native_api = await _async_create_native_client(hass, entry, username, password)
    except ConfigEntryAuthFailed:
        outage_tracker.mark_up(entry.entry_id)
        raise
    except ConfigEntryNotReady as err:
        outage_tracker.mark_down(entry.entry_id, err, title=entry.title)
        raise
    coordinator.native_api = native_api

    await coordinator.async_config_entry_first_refresh()

    try:
        await coordinator.async_fetch_energy_meters()
    except DolphinLoginError as err:
        outage_tracker.mark_up(entry.entry_id)
        raise ConfigEntryAuthFailed(str(err)) from err
    except DolphinError as err:
        outage_tracker.mark_down(entry.entry_id, err, title=entry.title)
        raise ConfigEntryNotReady(str(err)) from err
    outage_tracker.mark_up(entry.entry_id)

    entry.runtime_data = coordinator
    if native_api is None:
        _remove_stale_timer_entities(hass, entry)

    hub_device = dr.async_get(hass).async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=build_cloud_device_info(entry),
    )
    coordinator.cloud_device_id = hub_device.id

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
) -> bool:
    """Unload Dolphin config entry."""
    get_outage_tracker(hass).mark_up(entry.entry_id)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
) -> None:
    """Clean up outage state when a Dolphin config entry is removed."""
    get_outage_tracker(hass).mark_up(entry.entry_id)


def _is_timer_switch_unique_id(unique_id: str) -> bool:
    """Return True if a switch entity unique_id identifies a native-API switch."""
    return (
        any(marker in unique_id for marker in TIMER_UNIQUE_ID_MARKERS)
        or unique_id.endswith(FIXED_TEMP_SCHEDULE_MODE_SUFFIX)
    ) and not unique_id.endswith(_NON_TIMER_SWITCH_SUFFIXES)


async def _async_create_native_client(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    username: str,
    password: str,
) -> DolphinNative | None:
    """Create and authenticate DolphinNative client when native API is enabled."""
    if not is_native_api_enabled(entry):
        return None
    native_api = DolphinNative(async_get_clientsession(hass), username, password)
    try:
        logged_in = await native_api.login()
    except DolphinNativeAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    if not logged_in:
        raise ConfigEntryNotReady("Failed to connect to Dolphin native API")
    return native_api


def _remove_stale_timer_entities(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
) -> None:
    """Remove orphaned native-API switch registry entries when disabled."""
    ent_reg = er.async_get(hass)
    for ent_entry in list(
        er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    ):
        if ent_entry.domain == Platform.SWITCH and _is_timer_switch_unique_id(
            ent_entry.unique_id
        ):
            ent_reg.async_remove(ent_entry.entity_id)
