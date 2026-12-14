"""Switch platform for the Dolphin Boiler integration."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .API.models import Device
from .const import (
    DROP_SWITCH_COUNT,
    SHOWER_TEMP_KEY,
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
        self._is_on = False
        super().__init__(
            coordinator,
            device,
            entity_suffix=f"drop{index}",
        )

    @property
    def _drop_temperature(self) -> float | None:
        """Return the configured shower temperature for this drop, if present."""
        device = self._get_device()
        if device is None or device.showerTemperature is None:
            return None
        if len(device.showerTemperature) <= self._id - 1:
            return None
        entry = device.showerTemperature[self._id - 1]
        if not isinstance(entry, dict):
            return None
        return _parse_drop_temperature(entry.get(SHOWER_TEMP_KEY))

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
        if not super().available:
            return False
        device = self._get_device()
        if device is None or device.shabbat or device.fixedTemperature:
            return False
        return self._drop_temperature is not None

    @property
    def is_on(self) -> bool:
        """Return true if the switch is on."""
        device = self._get_device()
        if device is None:
            return False
        if not device.power:
            self._is_on = False
            return False
        drop_temp = self._drop_temperature
        if device.targetTemperature is not None and drop_temp is not None:
            return device.targetTemperature == drop_temp
        return self._is_on

    def _validate_turn_on(
        self,
        device: Device,
        drop_temperature: float,
    ) -> None:
        """Validate that the boiler can start heating to the requested drop."""
        if device.power:
            target = device.targetTemperature
            if target is not None:
                raise ServiceValidationError(
                    f"The boiler is already heating to {target}°C; turn it off first"
                )
            raise ServiceValidationError(
                "The boiler is already heating; turn it off first"
            )
        if device.temperature is not None and device.temperature > drop_temperature:
            raise ServiceValidationError(
                f"The water is already {device.temperature}°C, "
                f"hotter than {drop_temperature}°C"
            )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the drop switch."""
        device = self._get_device()
        drop_temperature = self._drop_temperature
        if device is None or drop_temperature is None:
            return
        self._validate_turn_on(device, drop_temperature)
        user = await self.coordinator.async_ensure_user()
        await self.coordinator.dolphin.turnOnManually(
            user,
            drop_temperature,
            self._device,
        )
        self._is_on = True
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the drop switch."""
        user = await self.coordinator.async_ensure_user()
        await self.coordinator.dolphin.turnOffManually(
            user,
            self._device,
        )
        self._is_on = False
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()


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
        user = await self.coordinator.async_ensure_user()
        await self.coordinator.dolphin.enableShabbat(
            user,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.shabbat = True
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Sabbath mode."""
        user = await self.coordinator.async_ensure_user()
        await self.coordinator.dolphin.disableShabbat(
            user,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.shabbat = False
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()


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
        device = self._get_device()
        if device is None or device.targetTemperature is None:
            return
        user = await self.coordinator.async_ensure_user()
        await self.coordinator.dolphin.turnOnFixedTemperature(
            user,
            self._device,
            device.targetTemperature,
        )
        device.fixedTemperature = True
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fixed temperature."""
        user = await self.coordinator.async_ensure_user()
        await self.coordinator.dolphin.turnOffFixedTemperature(
            user,
            self._device,
        )
        if (device := self._get_device()) is not None:
            device.fixedTemperature = False
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()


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


def _parse_drop_temperature(raw: Any) -> float | None:
    """Parse a finite numeric shower temperature from int, float, or numeric string."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        parsed = float(raw)
    elif isinstance(raw, str):
        try:
            parsed = float(raw.strip())
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(parsed):
        return None
    return int(parsed) if parsed.is_integer() else parsed
