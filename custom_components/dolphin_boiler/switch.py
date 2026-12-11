"""Switch platform for the Dolphin Boiler integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import ENTITY_ID_FORMAT, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .API.models import Device, Timer
from .const import (
    ATTR_DAYS,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TIME,
    DOMAIN,
    DROP_SWITCH_COUNT,
    LEGACY_TIMER_UNIQUE_ID_MARKER,
    MANUFACTURER,
    SCHEDULE_UNIQUE_ID_MARKER,
    SHOWER_TEMP_KEY,
)
from .coordinator import UpdateCoordinator
from .timer_form import (
    format_schedule_days,
    format_schedule_target,
    format_shower_label,
    format_temperature_display,
    format_timer_time,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


def _build_device_switches(
    hass: HomeAssistant,
    coordinator: UpdateCoordinator,
    device: str,
    device_data: Device,
) -> tuple[list[SwitchEntity], dict[tuple[str, str], TimerSwitch]]:
    """Build standard and timer switch entities for a single device."""
    switches: list[SwitchEntity] = [
        ShabbatSwitch(hass=hass, coordinator=coordinator, device=device),
        FixedTemperature(hass=hass, coordinator=coordinator, device=device),
        *(
            DropSwitch(hass=hass, coordinator=coordinator, index=index, device=device)
            for index in range(1, DROP_SWITCH_COUNT + 1)
        ),
    ]
    timer_entities: dict[tuple[str, str], TimerSwitch] = {}

    if coordinator.native_api_enabled:
        for timer_id in device_data.timers:
            timer_switch = TimerSwitch(
                hass=hass,
                coordinator=coordinator,
                device=device,
                timer_id=timer_id,
            )
            timer_entities[(device, timer_id)] = timer_switch
            switches.append(timer_switch)

    return switches, timer_entities


def _prune_stale_timer_entities(
    ent_reg: er.EntityRegistry,
    entry_id: str,
    coordinator: UpdateCoordinator,
    timer_entities: dict[tuple[str, str], TimerSwitch],
) -> None:
    """Remove stale timer switch entries from the registry for synced devices."""
    if not coordinator.data:
        return

    synced_prefixes = tuple(
        f"{Platform.SWITCH}.{dev.lower()}{marker}"
        for dev in coordinator.data
        if dev in coordinator.timers_synced
        for marker in (SCHEDULE_UNIQUE_ID_MARKER, LEGACY_TIMER_UNIQUE_ID_MARKER)
    )
    if not synced_prefixes:
        return

    active_unique_ids = {
        entity.unique_id
        for entity in timer_entities.values()
        if entity.unique_id is not None
    }
    for ent_entry in list(er.async_entries_for_config_entry(ent_reg, entry_id)):
        if (
            ent_entry.domain == Platform.SWITCH
            and ent_entry.unique_id.startswith(synced_prefixes)
            and ent_entry.unique_id not in active_unique_ids
        ):
            ent_reg.async_remove(ent_entry.entity_id)


def _remove_timer_entity(
    hass: HomeAssistant,
    ent_reg: er.EntityRegistry,
    entity: TimerSwitch,
) -> None:
    """Remove a deleted timer switch from the entity registry or platform."""
    entity_id = (
        ent_reg.async_get_entity_id(Platform.SWITCH, DOMAIN, entity.unique_id)
        if entity.unique_id is not None
        else None
    )
    ent_entry = ent_reg.async_get(entity_id) if entity_id is not None else None
    if ent_entry is not None:
        ent_reg.async_remove(ent_entry.entity_id)
    elif entity.hass is not None:
        hass.async_create_task(entity.async_remove())


class _TimerEntitySync:
    """Synchronizes TimerSwitch entities with coordinator updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        ent_reg: er.EntityRegistry,
        async_add_entities: AddEntitiesCallback,
        timer_entities: dict[tuple[str, str], TimerSwitch],
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._ent_reg = ent_reg
        self._async_add_entities = async_add_entities
        self._timer_entities = timer_entities

    @callback
    def sync(self) -> None:
        """Add newly discovered timers and remove deleted ones."""
        if self._coordinator.data is None:
            return
        current_keys = self._add_new_timers()
        self._remove_missing_timers(current_keys)

    def _add_new_timers(self) -> set[tuple[str, str]]:
        """Create and register entities for any newly appeared timers."""
        current_keys: set[tuple[str, str]] = set()
        new_entities: list[TimerSwitch] = []

        for device, device_data in (self._coordinator.data or {}).items():
            for timer_id in device_data.timers:
                key = (device, timer_id)
                current_keys.add(key)
                if key not in self._timer_entities:
                    entity = TimerSwitch(
                        hass=self._hass,
                        coordinator=self._coordinator,
                        device=device,
                        timer_id=timer_id,
                    )
                    self._timer_entities[key] = entity
                    new_entities.append(entity)

        if new_entities:
            self._async_add_entities(new_entities)

        return current_keys

    def _remove_missing_timers(self, current_keys: set[tuple[str, str]]) -> None:
        """Remove entities for timers that are no longer present."""
        removed_keys = [
            key for key in self._timer_entities if key not in current_keys
        ]
        for key in removed_keys:
            entity = self._timer_entities.pop(key)
            _remove_timer_entity(self._hass, self._ent_reg, entity)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Dolphin switch based on a config entry."""
    coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    switches: list[SwitchEntity] = []
    timer_entities: dict[tuple[str, str], TimerSwitch] = {}

    if coordinator.data:
        for device, device_data in coordinator.data.items():
            device_switches, device_timers = _build_device_switches(
                hass, coordinator, device, device_data
            )
            switches.extend(device_switches)
            timer_entities.update(device_timers)

    async_add_entities(switches)

    if not coordinator.native_api_enabled:
        return

    ent_reg = er.async_get(hass)
    _prune_stale_timer_entities(ent_reg, entry.entry_id, coordinator, timer_entities)
    sync_helper = _TimerEntitySync(
        hass, coordinator, ent_reg, async_add_entities, timer_entities
    )
    entry.async_on_unload(coordinator.async_add_listener(sync_helper.sync))


class DropSwitch(CoordinatorEntity[UpdateCoordinator], SwitchEntity):
    _attr_icon = "mdi:shower"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        index: int,
        device: str,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._id = index
        self._device = device
        self._is_on = False
        self._attr_unique_id = f"{Platform.SWITCH}.{device.lower()}_drop{index}"
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT, f"{device}_drop{index}", hass=hass
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            manufacturer=MANUFACTURER,
            name=coordinator.get_device_name(device),
        )

    @property
    def name(self) -> str:
        """Return the name of the switch."""
        shower_temperature: Any = None
        if self.coordinator.data and self._device in self.coordinator.data:
            showers = self.coordinator.data[self._device].showerTemperature
            if showers is not None and len(showers) > self._id - 1:
                shower_temperature = showers[self._id - 1][SHOWER_TEMP_KEY]
        temp_display = format_temperature_display(
            shower_temperature, self._hass.config.units.temperature_unit
        )
        return f"{format_shower_label(self._id)} - {temp_display}"

    @property
    def available(self) -> bool:
        """Return availability."""
        if (
            not super().available
            or not self.coordinator.data
            or self._device not in self.coordinator.data
        ):
            return False
        device_data = self.coordinator.data[self._device]
        if device_data.shabbat:
            return False
        if device_data.power and not self._is_on:
            return False
        if device_data.fixedTemperature:
            return False
        return (
            device_data.showerTemperature is not None
            and len(device_data.showerTemperature) > self._id - 1
        )

    @property
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return False
        if not self.coordinator.data[self._device].power:
            self._is_on = False
        return self._is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the drop switch."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return
        device_data = self.coordinator.data[self._device]
        if (
            device_data.showerTemperature is None
            or len(device_data.showerTemperature) <= self._id - 1
        ):
            return

        current_temp = device_data.temperature
        drop_temperature = device_data.showerTemperature[self._id - 1][SHOWER_TEMP_KEY]

        if (
            current_temp is None or current_temp <= drop_temperature
        ) and not device_data.power:
            turned_on = await self.coordinator.dolphin.turnOnManually(
                self.coordinator.user, drop_temperature, self._device
            )
            if turned_on:
                self._is_on = True
                await self.coordinator.async_request_refresh()
                self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the drop switch."""
        turned_off = await self.coordinator.dolphin.turnOffManually(
            self.coordinator.user, self._device
        )
        if turned_off:
            self._is_on = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


class ShabbatSwitch(CoordinatorEntity[UpdateCoordinator], SwitchEntity):
    _attr_name = "Sabbath mode"
    _attr_icon = "mdi:star-david"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = device
        self._attr_unique_id = f"{Platform.SWITCH}.{device.lower()}_sabbath_mode"
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT, f"{device}_sabbath_mode", hass=hass
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            manufacturer=MANUFACTURER,
            name=coordinator.get_device_name(device),
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.data is not None
            and self._device in self.coordinator.data
        )

    @property
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return False
        return self.coordinator.data[self._device].shabbat

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Sabbath mode."""
        enabled = await self.coordinator.dolphin.enableShabbat(
            self.coordinator.user, self._device
        )
        if enabled:
            if self.coordinator.data and self._device in self.coordinator.data:
                self.coordinator.data[self._device].shabbat = True
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Sabbath mode."""
        disabled = await self.coordinator.dolphin.disableShabbat(
            self.coordinator.user, self._device
        )
        if disabled:
            if self.coordinator.data and self._device in self.coordinator.data:
                self.coordinator.data[self._device].shabbat = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


class FixedTemperature(CoordinatorEntity[UpdateCoordinator], SwitchEntity):
    _attr_name = "Fixed temperature"
    _attr_icon = "mdi:home-thermometer-outline"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = device
        self._attr_unique_id = f"{Platform.SWITCH}.{device.lower()}_fixed_temperature"
        self.entity_id = async_generate_entity_id(
            "switch.{}", f"{device}_fixed_temperature", hass=hass
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            manufacturer=MANUFACTURER,
            name=coordinator.get_device_name(device),
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.data is not None
            and self._device in self.coordinator.data
        )

    @property
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return False
        return self.coordinator.data[self._device].fixedTemperature

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable fixed temperature."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return
        device_data = self.coordinator.data[self._device]
        if device_data.targetTemperature is None:
            return
        enabled = await self.coordinator.dolphin.turnOnFixedTemperature(
            self.coordinator.user, self._device, device_data.targetTemperature
        )
        if enabled:
            device_data.fixedTemperature = True
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fixed temperature."""
        disabled = await self.coordinator.dolphin.turnOffFixedTemperature(
            self.coordinator.user, self._device
        )
        if disabled:
            if self.coordinator.data and self._device in self.coordinator.data:
                self.coordinator.data[self._device].fixedTemperature = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


def _compose_schedule_name(
    time_label: str,
    target_label: str,
    days_label: str,
    fallback: str,
) -> str:
    """Compose a compact schedule switch display name without parentheses."""
    if time_label and target_label:
        base = f"{time_label} - {target_label}"
    else:
        base = time_label or target_label
    if not base:
        return fallback
    return f"{base} {days_label}" if days_label else base


class TimerSwitch(CoordinatorEntity[UpdateCoordinator], SwitchEntity):
    """Switch entity representing a Dolphin boiler timer."""

    _attr_icon = "mdi:timer-outline"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        device: str,
        timer_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = device
        self._timer_id = timer_id
        self._attr_unique_id = (
            f"{Platform.SWITCH}.{device.lower()}{SCHEDULE_UNIQUE_ID_MARKER}{timer_id}"
        )
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{device}{SCHEDULE_UNIQUE_ID_MARKER}{timer_id}",
            hass=hass,
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            manufacturer=MANUFACTURER,
            name=coordinator.get_device_name(device),
        )

    @property
    def _timer(self) -> Timer | None:
        """Return the timer model from coordinator data if available."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return self.coordinator.data[self._device].timers.get(self._timer_id)

    @property
    def name(self) -> str:
        """Return the name of the schedule switch."""
        if (timer := self._timer) is None:
            return self._timer_id
        time_label = format_timer_time(timer.time) if timer.time else ""
        shower_table = self.coordinator.get_shower_portion_table(self._device)
        target_label = (
            format_schedule_target(
                timer.quantity,
                shower_table,
                temperature_unit=self._hass.config.units.temperature_unit,
            )
            or ""
        )
        days_label = format_schedule_days(timer.days, is_once=timer.is_once)
        return _compose_schedule_name(
            time_label, target_label, days_label, self._timer_id
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.native_api_enabled
            and self._timer is not None
        )

    @property
    def is_on(self) -> bool:
        """Return true if the timer is active."""
        return bool(timer.is_active) if (timer := self._timer) else False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for the timer."""
        if (timer := self._timer) is None:
            return {}
        return {
            ATTR_SCHEDULE_ID: timer.id,
            ATTR_TIME: timer.time,
            ATTR_DAYS: list(timer.days),
            ATTR_IS_ONCE: timer.is_once,
            ATTR_QUANTITY: timer.quantity,
            ATTR_LABEL: timer.label,
        }

    async def _async_set_active(self, active: bool) -> None:
        """Enable or disable the timer via the native API."""
        native_api = self.coordinator.native_api
        if native_api is None:
            return
        succeeded = (
            await native_api.enable_timer(self._timer_id)
            if active
            else await native_api.disable_timer(self._timer_id)
        )
        if not succeeded:
            action = "enable" if active else "disable"
            raise HomeAssistantError(
                f"Failed to {action} schedule '{self._timer_id}'"
            )
        if (timer := self._timer) is not None:
            timer.is_active = active
        self.async_write_ha_state()
        await self.coordinator.async_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the timer."""
        await self._async_set_active(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the timer."""
        await self._async_set_active(False)
