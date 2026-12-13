"""Switch platform for the Dolphin Boiler integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from homeassistant.components.switch import ENTITY_ID_FORMAT, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .API.dolphin_native import DolphinNative
from .API.models import Device, FixedTemperatureTimer, Timer
from .const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_LABEL,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    DOMAIN,
    DROP_SWITCH_COUNT,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    MANUFACTURER,
    SCHEDULE_UNIQUE_ID_MARKER,
    SHOWER_TEMP_KEY,
    TIMER_UNIQUE_ID_MARKERS,
    TITLE_TEMP_SEPARATOR,
)
from .coordinator import UpdateCoordinator
from .shower_counter import ShowerPortionTable
from .timer_form import (
    format_fixed_schedule_summary,
    format_schedule_summary,
    format_shower_label,
    format_temperature_display,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

TIMER_MODE_REGULAR = "regular"
TIMER_MODE_FIXED = "fixed"

type TimerEntityKey = tuple[str, str, str]
type TimerEntityMap = dict[TimerEntityKey, _BaseTimerSwitch[Any]]


def _build_device_info(coordinator: UpdateCoordinator, device: str) -> DeviceInfo:
    """Build Home Assistant DeviceInfo for a Dolphin boiler device."""
    return DeviceInfo(
        identifiers={(DOMAIN, device)},
        manufacturer=MANUFACTURER,
        name=coordinator.get_device_name(device),
    )


def _iter_device_timer_specs(
    device_data: Device,
) -> tuple[tuple[str, Mapping[str, Any], type[_BaseTimerSwitch[Any]]], ...]:
    """Return (mode_key, timers_map, switch_cls) entries for a device."""
    return (
        (TIMER_MODE_REGULAR, device_data.timers, TimerSwitch),
        (TIMER_MODE_FIXED, device_data.fixed_timers, FixedTemperatureTimerSwitch),
    )


def _build_device_switches(
    hass: HomeAssistant,
    coordinator: UpdateCoordinator,
    device: str,
    device_data: Device,
) -> tuple[list[SwitchEntity], TimerEntityMap]:
    """Build standard and timer switch entities for a single device."""
    switches: list[SwitchEntity] = [
        ShabbatSwitch(hass=hass, coordinator=coordinator, device=device),
        FixedTemperature(hass=hass, coordinator=coordinator, device=device),
        *(
            DropSwitch(hass=hass, coordinator=coordinator, index=index, device=device)
            for index in range(1, DROP_SWITCH_COUNT + 1)
        ),
    ]
    timer_entities: TimerEntityMap = {}

    if coordinator.native_api_enabled:
        switches.append(
            FixedTemperatureScheduleModeSwitch(
                hass=hass, coordinator=coordinator, device=device
            )
        )
        for mode, timers_map, switch_cls in _iter_device_timer_specs(device_data):
            for timer_id in timers_map:
                timer_switch = switch_cls(
                    hass=hass,
                    coordinator=coordinator,
                    device=device,
                    timer_id=timer_id,
                )
                timer_entities[(mode, device, timer_id)] = timer_switch
                switches.append(timer_switch)

    return switches, timer_entities


def _prune_stale_timer_entities(
    ent_reg: er.EntityRegistry,
    entry_id: str,
    coordinator: UpdateCoordinator,
    timer_entities: TimerEntityMap,
) -> None:
    """Remove stale timer switch entries from the registry for synced devices."""
    if not coordinator.data:
        return

    synced_prefixes = tuple(
        f"{Platform.SWITCH}.{dev.lower()}{marker}"
        for dev in coordinator.data
        if dev in coordinator.timers_synced
        for marker in TIMER_UNIQUE_ID_MARKERS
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
    entity: _BaseTimerSwitch[Any],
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
    """Synchronizes regular and fixed timer switch entities with coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        ent_reg: er.EntityRegistry,
        async_add_entities: AddEntitiesCallback,
        timer_entities: TimerEntityMap,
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

    def _add_new_timers(self) -> set[TimerEntityKey]:
        """Create and register entities for any newly appeared timers."""
        current_keys: set[TimerEntityKey] = set()
        new_entities: list[_BaseTimerSwitch[Any]] = []

        for device, device_data in (self._coordinator.data or {}).items():
            for mode, timers_map, switch_cls in _iter_device_timer_specs(device_data):
                for timer_id in timers_map:
                    key = (mode, device, timer_id)
                    current_keys.add(key)
                    if key not in self._timer_entities:
                        entity = switch_cls(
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

    def _remove_missing_timers(self, current_keys: set[TimerEntityKey]) -> None:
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
    timer_entities: TimerEntityMap = {}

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
        self._attr_device_info = _build_device_info(coordinator, device)

    @property
    def name(self) -> str:
        """Return the name of the switch."""
        shower_temperature: Any = None
        if self.coordinator.data and self._device in self.coordinator.data:
            showers = self.coordinator.data[self._device].showerTemperature
            if showers is not None and len(showers) > self._id - 1:
                shower_temperature = showers[self._id - 1][SHOWER_TEMP_KEY]
        label = format_shower_label(self._id)
        if shower_temperature is None:
            return label
        temp_display = format_temperature_display(
            shower_temperature, self._hass.config.units.temperature_unit
        )
        return f"{label}{TITLE_TEMP_SEPARATOR}{temp_display}"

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
        self._attr_device_info = _build_device_info(coordinator, device)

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
        self._attr_device_info = _build_device_info(coordinator, device)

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


class FixedTemperatureScheduleModeSwitch(
    CoordinatorEntity[UpdateCoordinator], SwitchEntity
):
    """Config switch toggling fixed-temperature schedule mode for a device."""

    _attr_name = "Fixed temperature schedule mode"
    _attr_icon = "mdi:calendar-clock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._device = device
        self._attr_unique_id = (
            f"{Platform.SWITCH}.{device.lower()}{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
        )
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{device}{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}",
            hass=hass,
        )
        self._attr_device_info = _build_device_info(coordinator, device)

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.native_api_enabled
            and self.coordinator.data is not None
            and self._device in self.coordinator.data
            and self._device in self.coordinator.settings_synced
        )

    @property
    def is_on(self) -> bool:
        """Return true if fixed-temperature schedule mode is enabled."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return False
        return bool(self.coordinator.data[self._device].is_fixed_temperature_enabled)

    async def _async_set_mode(self, enabled: bool) -> None:
        """Enable or disable fixed-temperature schedule mode via the native API."""
        native_api = self.coordinator.native_api
        if native_api is None:
            return
        succeeded = (
            await native_api.enable_fixed_temperature(self._device)
            if enabled
            else await native_api.disable_fixed_temperature(self._device)
        )
        if not succeeded:
            action = "enable" if enabled else "disable"
            raise HomeAssistantError(
                f"Failed to {action} fixed temperature schedule mode "
                f"for '{self._device}'"
            )
        if self.coordinator.data and self._device in self.coordinator.data:
            self.coordinator.data[self._device].is_fixed_temperature_enabled = enabled
        self.async_write_ha_state()
        await self.coordinator.async_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable fixed-temperature schedule mode."""
        await self._async_set_mode(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fixed-temperature schedule mode."""
        await self._async_set_mode(False)


class _BaseTimerSwitch[TimerT: Timer | FixedTemperatureTimer](
    CoordinatorEntity[UpdateCoordinator], SwitchEntity
):
    """Base switch entity shared by regular and fixed-temperature timers."""

    _attr_icon = "mdi:timer-outline"
    _unique_id_marker: str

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
            f"{Platform.SWITCH}.{device.lower()}{self._unique_id_marker}{timer_id}"
        )
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{device}{self._unique_id_marker}{timer_id}",
            hass=hass,
        )
        self._attr_device_info = _build_device_info(coordinator, device)

    def _timer_store(self, device_data: Device) -> dict[str, TimerT]:
        """Return the timer dict for this switch type from device data."""
        raise NotImplementedError

    def _format_summary(
        self,
        timer: TimerT,
        shower_table: ShowerPortionTable | None,
    ) -> str:
        """Format the display summary for this timer."""
        raise NotImplementedError

    async def _async_toggle_timer(
        self, native_api: DolphinNative, active: bool
    ) -> bool:
        """Call the native API enable/disable method for this timer type."""
        raise NotImplementedError

    @property
    def _timer(self) -> TimerT | None:
        """Return the timer model from coordinator data if available."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return self._timer_store(self.coordinator.data[self._device]).get(
            self._timer_id
        )

    @property
    def name(self) -> str:
        """Return the name of the schedule switch."""
        if (timer := self._timer) is None:
            return self._timer_id
        shower_table = self.coordinator.get_shower_portion_table(self._device)
        return self._format_summary(timer, shower_table)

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

    async def _async_set_active(self, active: bool) -> None:
        """Enable or disable the timer via the native API."""
        native_api = self.coordinator.native_api
        if native_api is None:
            return
        succeeded = await self._async_toggle_timer(native_api, active)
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


class TimerSwitch(_BaseTimerSwitch[Timer]):
    """Switch entity representing a Dolphin boiler regular timer."""

    _unique_id_marker = SCHEDULE_UNIQUE_ID_MARKER

    def _timer_store(self, device_data: Device) -> dict[str, Timer]:
        """Return regular timers for the device."""
        return device_data.timers

    def _format_summary(
        self,
        timer: Timer,
        shower_table: ShowerPortionTable | None,
    ) -> str:
        """Format the summary for a regular timer."""
        return format_schedule_summary(
            timer,
            shower_table,
            temperature_unit=self._hass.config.units.temperature_unit,
            short_showers=True,
            fallback=self._timer_id,
        )

    async def _async_toggle_timer(
        self, native_api: DolphinNative, active: bool
    ) -> bool:
        """Enable or disable a regular timer."""
        return await (
            native_api.enable_timer(self._timer_id)
            if active
            else native_api.disable_timer(self._timer_id)
        )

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


class FixedTemperatureTimerSwitch(_BaseTimerSwitch[FixedTemperatureTimer]):
    """Switch entity representing a Dolphin boiler fixed-temperature timer."""

    _unique_id_marker = FIXED_SCHEDULE_UNIQUE_ID_MARKER

    def _timer_store(self, device_data: Device) -> dict[str, FixedTemperatureTimer]:
        """Return fixed-temperature timers for the device."""
        return device_data.fixed_timers

    def _format_summary(
        self,
        timer: FixedTemperatureTimer,
        shower_table: ShowerPortionTable | None,
    ) -> str:
        """Format the summary for a fixed-temperature timer."""
        return format_fixed_schedule_summary(
            timer,
            shower_table,
            temperature_unit=self._hass.config.units.temperature_unit,
            short_showers=True,
            fallback=self._timer_id,
        )

    async def _async_toggle_timer(
        self, native_api: DolphinNative, active: bool
    ) -> bool:
        """Enable or disable a fixed-temperature timer."""
        return await (
            native_api.enable_fixed_timer(self._timer_id)
            if active
            else native_api.disable_fixed_timer(self._timer_id)
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for the fixed-temperature timer."""
        if (timer := self._timer) is None:
            return {}
        return {
            ATTR_SCHEDULE_ID: timer.id,
            ATTR_BEGIN_TIME: timer.begin_time,
            ATTR_END_TIME: timer.end_time,
            ATTR_DAYS: list(timer.days),
            ATTR_IS_ONCE: timer.is_once,
            ATTR_TEMPERATURE: timer.temperature,
            ATTR_TRIGGER_THRESHOLD: timer.trigger_threshold,
            ATTR_PREHEAT_FOR_START_TIME: timer.is_target_on_start,
            ATTR_LABEL: timer.label,
        }
