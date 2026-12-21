from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.water_heater import WaterHeaterEntity
from homeassistant.components.water_heater.const import (
    ATTR_OPERATION_MODE,
    STATE_ELECTRIC,
    WaterHeaterEntityFeature,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    STATE_OFF,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .API.models import Device
from .const import (
    ATTR_ESTIMATED_TARGET_TIME,
    MAX_TEMP,
    MIN_TEMP,
    TARGET_TEMP_STEP,
)
from .coordinator import DolphinConfigEntry, UpdateCoordinator
from .entity import DolphinEntity

OPERATION_LIST = [STATE_ELECTRIC, STATE_OFF]

PARALLEL_UPDATES = 1
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DolphinConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Dolphin water heater entities from a config entry."""
    coordinator = entry.runtime_data
    entities = (
        [
            DolphinWaterHeater(coordinator=coordinator, device=device)
            for device in coordinator.data
        ]
        if coordinator.data
        else []
    )

    async_add_entities(entities)


class DolphinWaterHeater(DolphinEntity, WaterHeaterEntity):
    _attr_name = None
    _attr_operation_list = OPERATION_LIST
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = TARGET_TEMP_STEP
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_supported_features = (
        WaterHeaterEntityFeature.TARGET_TEMPERATURE
        | WaterHeaterEntityFeature.OPERATION_MODE
        | WaterHeaterEntityFeature.ON_OFF
    )

    def __init__(
        self,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = f"{Platform.WATER_HEATER}.{device.lower()}"

    @property
    def native_current_temperature(self) -> float | None:
        """Return the sensor temperature in the native unit."""
        device = self._get_device()
        return device.temperature if device is not None else None

    @property
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach in the native unit."""
        device = self._get_device()
        if device is None:
            return None
        if device.power:
            return device.targetTemperature
        if device.fixedTemperature and device.targetTemperature is not None:
            return device.targetTemperature
        return self._turn_on_target(device)

    @property
    def current_operation(self) -> str | None:
        """Return current operation."""
        device = self._get_device()
        if device is None:
            return None
        return STATE_ELECTRIC if device.power else STATE_OFF

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for the water heater."""
        device = self._get_device()
        return {
            ATTR_ESTIMATED_TARGET_TIME: (
                device.estimatedTargetTime if device is not None else None
            )
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the water heater on."""
        await self.async_set_operation_mode(STATE_ELECTRIC)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the water heater off."""
        await self.async_set_operation_mode(STATE_OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set temperature (and optional operation mode)."""
        self.coordinator.check_sabbath_mode(self._device)
        operation_mode = kwargs.get(ATTR_OPERATION_MODE)
        if operation_mode == STATE_OFF:
            await self.async_set_operation_mode(STATE_OFF)
            return
        if operation_mode is not None and operation_mode not in OPERATION_LIST:
            raise ServiceValidationError(
                f"Operation mode {operation_mode} is not valid"
            )

        raw_temp = kwargs.get(ATTR_TEMPERATURE)
        if raw_temp is None or (device_data := self._get_device()) is None:
            return

        # Round and clamp to Dolphin's integer °C range (handles °F -> °C floats).
        temperature = max(MIN_TEMP, min(MAX_TEMP, round(float(raw_temp))))

        if device_data.fixedTemperature:
            await self._set_fixed_mode_temperature(device_data, temperature)
        else:
            await self._set_manual_mode_temperature(device_data, temperature)

    async def _set_fixed_mode_temperature(
        self,
        device_data: Device,
        temperature: int,
    ) -> None:
        """Set the target while fixed-temperature mode is active."""
        if device_data.temperature is None or temperature >= device_data.temperature:
            await self._heat_to(device_data, temperature)
        else:
            # Allow lowering the fixed-temperature setpoint below current water temp.
            await self.coordinator.async_send(
                self.coordinator.dolphin.turnOnFixedTemperature,
                self._device,
                temperature,
            )
            device_data.targetTemperature = temperature
            await self.coordinator.async_refresh()

    async def _set_manual_mode_temperature(
        self,
        device_data: Device,
        temperature: int,
    ) -> None:
        """Set the target outside fixed-temperature mode."""
        if device_data.temperature is None or temperature > device_data.temperature:
            await self._heat_to(device_data, temperature)
            return
        _LOGGER.debug(
            "Target %s°C is not above water temperature %s°C for %s; not heating",
            temperature,
            device_data.temperature,
            self.entity_id,
        )
        if device_data.power and await self.coordinator.async_stop_heating(
            self._device
        ):
            await self.coordinator.async_refresh()

    async def _heat_to(self, device_data: Device, temperature: int) -> None:
        """Start manual heating to a target and sync fixed temperature if active."""
        await self.coordinator.async_send(
            self.coordinator.dolphin.turnOnManually,
            temperature,
            self._device,
        )
        if device_data.fixedTemperature:
            await self.coordinator.async_send(
                self.coordinator.dolphin.turnOnFixedTemperature,
                self._device,
                temperature,
            )
        device_data.power = True
        device_data.targetTemperature = temperature
        self.coordinator.clear_active_drop(self._device)
        await self.coordinator.async_refresh()

    @staticmethod
    def _turn_on_target(device_data: Device) -> float:
        """Return the next shower temperature above the water, else MAX_TEMP."""
        next_temperature = device_data.next_shower_temperature()
        return next_temperature if next_temperature is not None else MAX_TEMP

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """Set operation mode."""
        self.coordinator.check_sabbath_mode(self._device)
        if (device_data := self._get_device()) is None:
            return
        if operation_mode == STATE_OFF:
            if await self.coordinator.async_stop_heating(self._device):
                await self.coordinator.async_refresh()
        elif operation_mode == STATE_ELECTRIC and not device_data.power:
            await self.coordinator.async_send(
                self.coordinator.dolphin.turnOnManually,
                self._turn_on_target(device_data),
                self._device,
            )
            await self.coordinator.async_refresh()


if not hasattr(WaterHeaterEntity, "native_temperature_unit"):
    # HA < 2026.11 compatibility: WaterHeaterEntity reads temperature_unit,
    # current_temperature, and target_temperature instead of native_* members.
    for _legacy_attr, _legacy_prop in (
        (
            "temperature_unit",
            property(lambda self: self._attr_native_temperature_unit),
        ),
        ("current_temperature", DolphinWaterHeater.native_current_temperature),
        ("target_temperature", DolphinWaterHeater.native_target_temperature),
    ):
        setattr(DolphinWaterHeater, _legacy_attr, _legacy_prop)
