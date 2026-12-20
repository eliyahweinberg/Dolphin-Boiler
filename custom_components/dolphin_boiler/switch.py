"""Switch platform for the Dolphin Boiler integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .API.models import Device
from .const import (
    DOMAIN,
    DROP_SWITCH_COUNT,
    TITLE_TEMP_SEPARATOR,
)
from .coordinator import DolphinConfigEntry, UpdateCoordinator
from .entity import DolphinEntity
from .schedules.formatting import format_shower_label, format_temperature_display
from .timer_switch import (
    TimerEntityMap,
    TimerEntitySync,
    build_timer_switches,
    prune_stale_timer_entities,
)

PARALLEL_UPDATES = 1
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Dolphin switch based on a config entry."""
    coordinator = entry.runtime_data
    switches: list[SwitchEntity] = []
    timer_entities: TimerEntityMap = {}

    if coordinator.data:
        for device, device_data in coordinator.data.items():
            device_switches, device_timers = _build_device_switches(
                coordinator,
                device,
                device_data,
            )
            switches.extend(device_switches)
            timer_entities.update(device_timers)

    async_add_entities(switches)

    if not coordinator.native_api_enabled:
        return

    ent_reg = er.async_get(hass)
    prune_stale_timer_entities(
        ent_reg,
        entry.entry_id,
        coordinator,
        timer_entities,
    )
    sync_helper = TimerEntitySync(
        hass,
        coordinator,
        ent_reg,
        async_add_entities,
        timer_entities,
    )
    entry.async_on_unload(coordinator.async_add_listener(sync_helper.sync))


class BaseDolphinSwitch(DolphinEntity, SwitchEntity):
    """Shared base class for Dolphin boiler switch entities."""

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
        *,
        entity_suffix: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = (
            f"{Platform.SWITCH}.{device.lower()}_{entity_suffix}"
        )


class DropSwitch(BaseDolphinSwitch):
    _attr_icon = "mdi:shower"

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        index: int,
        device: str,
    ) -> None:
        self._id = index
        super().__init__(
            coordinator,
            device,
            entity_suffix=f"drop{index}",
        )

    @property
    def _drop_temperature(self) -> float | None:
        """Return the configured shower temperature for this drop, if present."""
        device = self._get_device()
        return device.shower_temperature(self._id) if device is not None else None

    @property
    def name(self) -> str:
        """Return the name of the switch."""
        label = format_shower_label(self._id)
        shower_temperature = self._drop_temperature
        if shower_temperature is None:
            return label
        temp_display = format_temperature_display(
            shower_temperature,
            self.coordinator.hass.config.units.temperature_unit,
        )
        return f"{label}{TITLE_TEMP_SEPARATOR}{temp_display}"

    @property
    def available(self) -> bool:
        """Return availability."""
        return super().available and self._drop_temperature is not None

    @property
    def is_on(self) -> bool:
        """Return true if this drop preset was manually turned on and is active."""
        device = self._get_device()
        if device is None or not device.power:
            return False
        return self.coordinator.get_active_drop(self._device) == self._id

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the drop switch preset."""
        self.coordinator.check_sabbath_mode(self._device)
        if self.is_on:
            return
        device = self._get_device()
        drop_temperature = self._drop_temperature
        if device is None or drop_temperature is None:
            return
        if device.fixedTemperature:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="fixed_temperature",
            )
        if device.temperature is not None and device.temperature > drop_temperature:
            _LOGGER.debug(
                "Skipping drop switch %s for %s: "
                "current temperature %s°C > target %s°C",
                self._id,
                self._device,
                device.temperature,
                drop_temperature,
            )
            self.async_write_ha_state()
            return
        await self.coordinator.async_send(
            self.coordinator.dolphin.turnOnManually,
            drop_temperature,
            self._device,
        )
        if (current_device := self._get_device()) is not None:
            current_device.power = True
            current_device.targetTemperature = drop_temperature
        self.coordinator.set_active_drop(self._device, self._id, drop_temperature)
        await self.coordinator.async_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the boiler if this drop switch preset is currently active."""
        self.coordinator.check_sabbath_mode(self._device)
        if not self.is_on:
            return
        await self.coordinator.async_send(
            self.coordinator.dolphin.turnOffManually,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.power = False
        self.coordinator.clear_active_drop(self._device)
        await self.coordinator.async_refresh()


class ShabbatSwitch(BaseDolphinSwitch):
    _attr_translation_key = "sabbath_mode"
    _attr_icon = "mdi:star-david"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(
            coordinator,
            device,
            entity_suffix="sabbath_mode",
        )

    @property
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        device = self._get_device()
        return device.shabbat if device is not None else False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Sabbath mode."""
        await self.coordinator.async_stop_heating(self._device)
        await self.coordinator.async_send(
            self.coordinator.dolphin.enableShabbat,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.shabbat = True
        self.async_write_ha_state()
        await self.coordinator.async_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Sabbath mode."""
        await self.coordinator.async_send(
            self.coordinator.dolphin.disableShabbat,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.shabbat = False
        self.async_write_ha_state()
        await self.coordinator.async_refresh()


class FixedTemperature(BaseDolphinSwitch):
    _attr_translation_key = "fixed_temperature"
    _attr_icon = "mdi:home-thermometer-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(
            coordinator,
            device,
            entity_suffix="fixed_temperature",
        )

    @property
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        device = self._get_device()
        return device.fixedTemperature if device is not None else False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable fixed temperature."""
        self.coordinator.check_sabbath_mode(self._device)
        device = self._get_device()
        target = (
            device.targetTemperature
            if device is not None and device.targetTemperature is not None
            else (device.last_target if device is not None else None)
        )
        if device is None or target is None:
            _LOGGER.warning(
                "Not turning on %s: the boiler has no target temperature yet",
                self.entity_id,
            )
            return
        await self.coordinator.async_send(
            self.coordinator.dolphin.turnOnFixedTemperature,
            self._device,
            target,
        )
        device.fixedTemperature = True
        self.coordinator.clear_active_drop(self._device)
        self.async_write_ha_state()
        await self.coordinator.async_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fixed temperature."""
        self.coordinator.check_sabbath_mode(self._device)
        await self.coordinator.async_send(
            self.coordinator.dolphin.turnOffFixedTemperature,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.fixedTemperature = False
        self.async_write_ha_state()
        await self.coordinator.async_refresh()


def _build_device_switches(
    coordinator: UpdateCoordinator,
    device: str,
    device_data: Device,
) -> tuple[list[SwitchEntity], TimerEntityMap]:
    """Build standard and timer switch entities for a single device."""
    switches: list[SwitchEntity] = [
        ShabbatSwitch(
            coordinator=coordinator,
            device=device,
        ),
        FixedTemperature(
            coordinator=coordinator,
            device=device,
        ),
        *(
            DropSwitch(
                coordinator=coordinator,
                index=index,
                device=device,
            )
            for index in range(1, DROP_SWITCH_COUNT + 1)
        ),
    ]
    timer_entities: TimerEntityMap = {}

    if coordinator.native_api_enabled:
        native_switches, timer_entities = build_timer_switches(
            coordinator,
            device,
            device_data,
        )
        switches.extend(native_switches)

    return switches, timer_entities
