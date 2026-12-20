"""Native-API schedule mode and timer switch entities for Dolphin Boiler."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .API.dolphin_native import DolphinNativeAuthError
from .API.models import BaseTimer, Device, FixedTemperatureTimer, Timer
from .const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    DOMAIN,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    SCHEDULE_LABEL_ICON,
    SCHEDULE_UNIQUE_ID_MARKER,
    TIMER_UNIQUE_ID_MARKERS,
)
from .coordinator import UpdateCoordinator
from .entity import DolphinEntity
from .schedules import FIXED_SCHEDULE, REGULAR_SCHEDULE, BaseScheduleHandler

type TimerEntityKey = tuple[str, str, str]
type TimerEntityMap = dict[TimerEntityKey, BaseTimerSwitch[Any]]


class FixedTemperatureScheduleModeSwitch(DolphinEntity, SwitchEntity):
    """Config switch toggling fixed-temperature schedule mode for a device."""

    _attr_translation_key = "fixed_temperature_schedule_mode"
    _attr_icon = "mdi:calendar-clock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = (
            f"{Platform.SWITCH}.{device.lower()}{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}"
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.native_api_enabled
            and self._device in self.coordinator.settings_synced
        )

    @property
    def is_on(self) -> bool:
        """Return true if fixed-temperature schedule mode is enabled."""
        device = self._get_device()
        return (
            bool(device.is_fixed_temperature_enabled)
            if device is not None
            else False
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable fixed-temperature schedule mode."""
        await self._async_set_mode(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fixed-temperature schedule mode."""
        await self._async_set_mode(False)

    async def _async_set_mode(self, enabled: bool) -> None:
        """Enable or disable fixed-temperature schedule mode via the native API."""
        native_api = self.coordinator.native_api
        if native_api is None:
            return
        try:
            succeeded = (
                await native_api.enable_fixed_temperature(self._device)
                if enabled
                else await native_api.disable_fixed_temperature(self._device)
            )
        except DolphinNativeAuthError as err:
            self.coordinator.handle_native_auth_error(err)
            raise
        if not succeeded:
            action = "enable" if enabled else "disable"
            raise HomeAssistantError(
                f"Failed to {action} fixed temperature schedule mode "
                f"for '{self._device}'"
            )
        if (device := self._get_device()) is not None:
            if device.is_fixed_temperature_enabled != enabled:
                self.coordinator.timers_synced.discard(self._device)
            device.is_fixed_temperature_enabled = enabled
        self.async_write_ha_state()
        await self.coordinator.async_refresh()


class BaseTimerSwitch[TimerT: BaseTimer](DolphinEntity, SwitchEntity):
    """Base switch entity shared by regular and fixed-temperature timers."""

    _attr_icon = SCHEDULE_LABEL_ICON
    schedule: ClassVar[BaseScheduleHandler[Any, Any, Any]]
    _unique_id_marker: ClassVar[str]

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
        timer_id: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._timer_id = timer_id
        self._removed = False
        self._attr_unique_id = (
            f"{Platform.SWITCH}.{device.lower()}{self._unique_id_marker}{timer_id}"
        )

    async def async_added_to_hass(self) -> None:
        """Register entity and optionally assign the configured HA schedule label."""
        await super().async_added_to_hass()
        if self._removed:
            ent_reg = er.async_get(self.hass)
            if ent_reg.async_get(self.entity_id) is not None:
                ent_reg.async_remove(self.entity_id)
            else:
                self.hass.async_create_task(self.async_remove())
            return
        if self.coordinator.schedule_label_enabled:
            _ensure_schedule_label(
                self.hass,
                self.entity_id,
                self.coordinator.schedule_label_name,
            )

    @property
    def name(self) -> str:
        """Return the name of the schedule switch."""
        if (timer := self._timer) is None:
            return self._timer_id
        shower_table = self.coordinator.get_shower_portion_table(self._device)
        return self.schedule.format_summary(
            timer,
            shower_table,
            temperature_unit=self.coordinator.hass.config.units.temperature_unit,
            short_showers=True,
            fallback=self._timer_id,
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        device = self._get_device()
        return (
            super().available
            and self.coordinator.native_api_enabled
            and device is not None
            and device.is_fixed_temperature_enabled == self.schedule.is_fixed
            and self._timer is not None
        )

    @property
    def is_on(self) -> bool:
        """Return true if the timer is active."""
        return bool(timer.is_active) if (timer := self._timer) else False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the timer."""
        await self._async_set_active(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the timer."""
        await self._async_set_active(False)

    @property
    def _timer(self) -> TimerT | None:
        """Return the timer model from coordinator data if available."""
        device = self._get_device()
        if device is None:
            return None
        return self.schedule.get_timers(device).get(self._timer_id)

    async def _async_set_active(self, active: bool) -> None:
        """Enable or disable the timer via the native API."""
        native_api = self.coordinator.native_api
        if native_api is None:
            return
        try:
            succeeded = await self.schedule.async_toggle(
                native_api,
                self._timer_id,
                active,
            )
        except DolphinNativeAuthError as err:
            self.coordinator.handle_native_auth_error(err)
            raise
        if not succeeded:
            action = "enable" if active else "disable"
            raise HomeAssistantError(
                f"Failed to {action} schedule '{self._timer_id}'"
            )
        if (timer := self._timer) is not None:
            timer.is_active = active
        self.async_write_ha_state()
        await self.coordinator.async_refresh()


class TimerSwitch(BaseTimerSwitch[Timer]):
    """Switch entity representing a Dolphin boiler regular timer."""

    schedule = REGULAR_SCHEDULE
    _unique_id_marker = SCHEDULE_UNIQUE_ID_MARKER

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


class FixedTemperatureTimerSwitch(BaseTimerSwitch[FixedTemperatureTimer]):
    """Switch entity representing a Dolphin boiler fixed-temperature timer."""

    schedule = FIXED_SCHEDULE
    _unique_id_marker = FIXED_SCHEDULE_UNIQUE_ID_MARKER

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


class TimerEntitySync:
    """Synchronizes regular and fixed timer switch entities with coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        ent_reg: er.EntityRegistry,
        async_add_entities: AddConfigEntryEntitiesCallback,
        timer_entities: TimerEntityMap,
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._ent_reg = ent_reg
        self._async_add_entities = async_add_entities
        self._timer_entities = timer_entities
        self._pruned_devices: set[str] = set(coordinator.timers_synced)

    @callback
    def sync(self) -> None:
        """Add newly discovered timers and remove deleted ones."""
        if self._coordinator.data is None:
            return
        current_keys = self._add_new_timers()
        self._remove_missing_timers(current_keys)
        newly_synced = self._coordinator.timers_synced - self._pruned_devices
        if newly_synced:
            prune_stale_timer_entities(
                self._ent_reg,
                self._coordinator.config_entry.entry_id,
                self._coordinator,
                self._timer_entities,
                devices=newly_synced,
            )
            self._pruned_devices.update(newly_synced)

    def _add_new_timers(self) -> set[TimerEntityKey]:
        """Create and register entities for any newly appeared timers."""
        current_keys: set[TimerEntityKey] = set()
        new_entities: list[BaseTimerSwitch[Any]] = []

        for device, device_data in (self._coordinator.data or {}).items():
            for mode, timers_map, switch_cls in _iter_device_timer_specs(
                device_data
            ):
                for timer_id in timers_map:
                    key = (mode, device, timer_id)
                    current_keys.add(key)
                    if key not in self._timer_entities:
                        entity = switch_cls(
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


def build_timer_switches(
    coordinator: UpdateCoordinator,
    device: str,
    device_data: Device,
) -> tuple[list[SwitchEntity], TimerEntityMap]:
    """Build mode and timer switch entities for a single native-API device."""
    switches: list[SwitchEntity] = [
        FixedTemperatureScheduleModeSwitch(
            coordinator=coordinator,
            device=device,
        )
    ]
    timer_entities: TimerEntityMap = {}

    for mode, timers_map, switch_cls in _iter_device_timer_specs(device_data):
        for timer_id in timers_map:
            timer_switch = switch_cls(
                coordinator=coordinator,
                device=device,
                timer_id=timer_id,
            )
            timer_entities[(mode, device, timer_id)] = timer_switch
            switches.append(timer_switch)

    return switches, timer_entities


def prune_stale_timer_entities(
    ent_reg: er.EntityRegistry,
    entry_id: str,
    coordinator: UpdateCoordinator,
    timer_entities: TimerEntityMap,
    *,
    devices: set[str] | None = None,
) -> None:
    """Remove stale timer switch entries from the registry for synced devices."""
    if not coordinator.data:
        return

    target_devices = coordinator.data if devices is None else devices
    synced_prefixes = tuple(
        f"{Platform.SWITCH}.{dev.lower()}{marker}"
        for dev in target_devices
        if dev in coordinator.data and dev in coordinator.timers_synced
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


_TIMER_SWITCH_CLASSES: tuple[type[BaseTimerSwitch[Any]], ...] = (
    TimerSwitch,
    FixedTemperatureTimerSwitch,
)


def _iter_device_timer_specs(
    device_data: Device,
) -> tuple[tuple[str, Mapping[str, Any], type[BaseTimerSwitch[Any]]], ...]:
    """Return (mode_key, timers_map, switch_cls) entries for a device."""
    return tuple(
        (
            switch_cls.schedule.mode_key,
            switch_cls.schedule.get_timers(device_data),
            switch_cls,
        )
        for switch_cls in _TIMER_SWITCH_CLASSES
    )


def _ensure_schedule_label(
    hass: HomeAssistant,
    entity_id: str,
    label_name: str,
) -> None:
    """Assign a schedule HA label to a timer entity, creating it if missing."""
    cleaned_name = label_name.strip()
    if not cleaned_name:
        return

    ent_reg = er.async_get(hass)
    ent_entry = ent_reg.async_get(entity_id)
    if ent_entry is None:
        return

    label_reg = lr.async_get(hass)
    label_entry = label_reg.async_get_label_by_name(cleaned_name)
    if label_entry is None:
        label_entry = label_reg.async_create(
            cleaned_name,
            icon=SCHEDULE_LABEL_ICON,
        )

    if label_entry.label_id not in ent_entry.labels:
        ent_reg.async_update_entity(
            entity_id,
            labels=ent_entry.labels | {label_entry.label_id},
        )


def remove_schedule_label_from_entry_timers(
    hass: HomeAssistant,
    entry_id: str,
    label_name: str,
) -> None:
    """Remove a schedule HA label from an entry's timer switches."""
    cleaned_name = label_name.strip()
    if not cleaned_name:
        return

    label_reg = lr.async_get(hass)
    label_entry = label_reg.async_get_label_by_name(cleaned_name)
    if label_entry is None:
        return

    ent_reg = er.async_get(hass)
    for ent_entry in list(er.async_entries_for_config_entry(ent_reg, entry_id)):
        if (
            ent_entry.domain == Platform.SWITCH
            and not ent_entry.unique_id.endswith(FIXED_TEMP_SCHEDULE_MODE_SUFFIX)
            and any(
                marker in ent_entry.unique_id
                for marker in TIMER_UNIQUE_ID_MARKERS
            )
            and label_entry.label_id in ent_entry.labels
        ):
            ent_reg.async_update_entity(
                ent_entry.entity_id,
                labels=ent_entry.labels - {label_entry.label_id},
            )


def _remove_timer_entity(
    hass: HomeAssistant,
    ent_reg: er.EntityRegistry,
    entity: BaseTimerSwitch[Any],
) -> None:
    """Remove a deleted timer switch from the entity registry or platform."""
    entity._removed = True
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
