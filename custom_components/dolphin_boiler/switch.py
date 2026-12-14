"""Switch platform for the Dolphin Boiler integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import ENTITY_ID_FORMAT, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .API.models import Device
from .const import (
    DOMAIN,
    DROP_SWITCH_COUNT,
    SHOWER_TEMP_KEY,
    TITLE_TEMP_SEPARATOR,
)
from .coordinator import UpdateCoordinator, build_device_info
from .schedules.formatting import format_shower_label, format_temperature_display
from .timer_switch import (
    TimerEntityMap,
    TimerEntitySync,
    build_timer_switches,
    prune_stale_timer_entities,
)

PARALLEL_UPDATES = 1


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
                hass,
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
            ENTITY_ID_FORMAT,
            f"{device}_drop{index}",
            hass=hass,
        )
        self._attr_device_info = build_device_info(coordinator, device)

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
            shower_temperature,
            self._hass.config.units.temperature_unit,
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
                self.coordinator.user,
                drop_temperature,
                self._device,
            )
            if turned_on:
                self._is_on = True
                await self.coordinator.async_request_refresh()
                self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the drop switch."""
        turned_off = await self.coordinator.dolphin.turnOffManually(
            self.coordinator.user,
            self._device,
        )
        if turned_off:
            self._is_on = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


class ShabbatSwitch(CoordinatorEntity[UpdateCoordinator], SwitchEntity):
    _attr_name = "Sabbath mode"
    _attr_icon = "mdi:star-david"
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
        self._attr_unique_id = f"{Platform.SWITCH}.{device.lower()}_sabbath_mode"
        self.entity_id = async_generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{device}_sabbath_mode",
            hass=hass,
        )
        self._attr_device_info = build_device_info(coordinator, device)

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
            self.coordinator.user,
            self._device,
        )
        if enabled:
            if self.coordinator.data and self._device in self.coordinator.data:
                self.coordinator.data[self._device].shabbat = True
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Sabbath mode."""
        disabled = await self.coordinator.dolphin.disableShabbat(
            self.coordinator.user,
            self._device,
        )
        if disabled:
            if self.coordinator.data and self._device in self.coordinator.data:
                self.coordinator.data[self._device].shabbat = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


class FixedTemperature(CoordinatorEntity[UpdateCoordinator], SwitchEntity):
    _attr_name = "Fixed temperature"
    _attr_icon = "mdi:home-thermometer-outline"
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
            f"{Platform.SWITCH}.{device.lower()}_fixed_temperature"
        )
        self.entity_id = async_generate_entity_id(
            "switch.{}",
            f"{device}_fixed_temperature",
            hass=hass,
        )
        self._attr_device_info = build_device_info(coordinator, device)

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
            self.coordinator.user,
            self._device,
            device_data.targetTemperature,
        )
        if enabled:
            device_data.fixedTemperature = True
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fixed temperature."""
        disabled = await self.coordinator.dolphin.turnOffFixedTemperature(
            self.coordinator.user,
            self._device,
        )
        if disabled:
            if self.coordinator.data and self._device in self.coordinator.data:
                self.coordinator.data[self._device].fixedTemperature = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


def _build_device_switches(
    hass: HomeAssistant,
    coordinator: UpdateCoordinator,
    device: str,
    device_data: Device,
) -> tuple[list[SwitchEntity], TimerEntityMap]:
    """Build standard and timer switch entities for a single device."""
    switches: list[SwitchEntity] = [
        ShabbatSwitch(
            hass=hass,
            coordinator=coordinator,
            device=device,
        ),
        FixedTemperature(
            hass=hass,
            coordinator=coordinator,
            device=device,
        ),
        *(
            DropSwitch(
                hass=hass,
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
            hass,
            coordinator,
            device,
            device_data,
        )
        switches.extend(native_switches)

    return switches, timer_entities
