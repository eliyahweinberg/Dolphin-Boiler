import logging
from typing import Any

from homeassistant.components.water_heater import WaterHeaterEntity
from homeassistant.components.water_heater.const import (
    STATE_ELECTRIC,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_TEMPERATURE,
    STATE_OFF,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTR_ESTIMATED_TARGET_TIME,
    DOMAIN,
    MAX_TEMP,
    MIN_TEMP,
    TARGET_TEMP_STEP,
)
from .coordinator import UpdateCoordinator, build_device_info

OPERATION_LIST = [STATE_ELECTRIC, STATE_OFF]

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: UpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        DolphinWaterHeater(hass=hass, coordinator=coordinator, device=device)
        for device in coordinator.data
    ]

    async_add_entities(entities)


class DolphinWaterHeater(CoordinatorEntity[UpdateCoordinator], WaterHeaterEntity):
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
        hass: HomeAssistant,
        coordinator: UpdateCoordinator,
        device: str,
    ) -> None:
        super().__init__(coordinator)
        self._device = device
        self._hass = hass
        self._attr_unique_id = f"{Platform.WATER_HEATER}.{device.lower()}"
        self._attr_name = coordinator.get_device_name(device)
        self._attr_device_info = build_device_info(coordinator, device)

    @property
    def native_current_temperature(self) -> float | None:
        """Return the sensor temperature in the native unit."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return self.coordinator.data[self._device].temperature

    @property
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach in the native unit."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return self.coordinator.data[self._device].targetTemperature

    @property
    def current_operation(self) -> str | None:
        """Return current operation."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return (
            STATE_ELECTRIC
            if self.coordinator.data[self._device].power
            else STATE_OFF
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for the water heater."""
        estimated_target_time = (
            self.coordinator.data[self._device].estimatedTargetTime
            if self.coordinator.data and self._device in self.coordinator.data
            else None
        )
        return {ATTR_ESTIMATED_TARGET_TIME: estimated_target_time}

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.data is not None
            and self._device in self.coordinator.data
            and not self.coordinator.data[self._device].shabbat
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the water heater on."""
        await self.async_set_operation_mode(STATE_ELECTRIC)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the water heater off."""
        await self.async_set_operation_mode(STATE_OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return

        device_data = self.coordinator.data[self._device]
        if device_data.temperature is None or temperature >= device_data.temperature:
            turned_on = await self.coordinator.dolphin.turnOnManually(
                self.coordinator.user,
                temperature,
                self._device,
            )
            if not turned_on:
                return
            if device_data.fixedTemperature:
                fixed_updated = await self.coordinator.dolphin.turnOnFixedTemperature(
                    self.coordinator.user,
                    self._device,
                    temperature,
                )
                if not fixed_updated:
                    _LOGGER.warning(
                        "Failed to update fixed temperature for %s to %s",
                        self._device,
                        temperature,
                    )
        else:
            device_data.targetTemperature = device_data.temperature

        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """Set operation mode."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return

        device_data = self.coordinator.data[self._device]
        if operation_mode == STATE_OFF and device_data.power:
            turned_off = await self.coordinator.dolphin.turnOffManually(
                self.coordinator.user,
                self._device,
            )
            if not turned_off:
                return

            if device_data.fixedTemperature:
                fixed_turned_off = (
                    await self.coordinator.dolphin.turnOffFixedTemperature(
                        self.coordinator.user,
                        self._device,
                    )
                )
                if fixed_turned_off:
                    device_data.fixedTemperature = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()

        elif operation_mode == STATE_ELECTRIC and not device_data.power:
            turned_on = await self.coordinator.dolphin.turnOnManually(
                self.coordinator.user,
                self._attr_max_temp,
                self._device,
            )
            if not turned_on:
                return
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()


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
