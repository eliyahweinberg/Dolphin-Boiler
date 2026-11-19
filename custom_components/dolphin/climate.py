import logging
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import UpdateCoordinator

OPERATION_LIST = [HVACMode.HEAT, HVACMode.OFF]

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


class DolphinWaterHeater(CoordinatorEntity[UpdateCoordinator], ClimateEntity):
    _attr_hvac_modes = OPERATION_LIST
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1
    _attr_min_temp = 20
    _attr_max_temp = 71
    _attr_icon = "mdi:water-boiler"
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )

    def __init__(
        self, hass: HomeAssistant, coordinator: UpdateCoordinator, device: str
    ) -> None:
        super().__init__(coordinator)
        self._device = device
        self._hass = hass
        self._attr_unique_id = f"climate.{device.lower()}"

        device_entry = next(
            (i for i in coordinator.user.device if i["deviceName"] == device), None
        )
        nickname = device_entry.get("nickname") if device_entry else None
        self._attr_name = nickname if nickname is not None else "Dolphin"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device)},
            name=self._attr_name,
        )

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
        device_data = self.coordinator.data[self._device]
        return device_data.targetTemperature if device_data.power else 0

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return current operation."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return None
        return (
            HVACMode.HEAT
            if self.coordinator.data[self._device].power
            else HVACMode.OFF
        )

    @property
    def available(self) -> bool:
        """Return availability."""
        return (
            super().available
            and self.coordinator.data is not None
            and self._device in self.coordinator.data
            and not self.coordinator.data[self._device].shabbat
        )

    async def async_turn_on(self) -> None:
        """Turn the water heater on."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        """Turn the water heater off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set temperature."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return

        device_data = self.coordinator.data[self._device]
        if device_data.temperature is None or temperature >= device_data.temperature:
            await self.coordinator.dolphin.turnOnManually(
                self.coordinator.user, temperature, self._device
            )
            if device_data.fixedTemperature:
                await self.coordinator.dolphin.turnOnFixedTemperature(
                    self.coordinator.user, self._device, temperature
                )
        else:
            device_data.targetTemperature = device_data.temperature

        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode."""
        if not self.coordinator.data or self._device not in self.coordinator.data:
            return

        device_data = self.coordinator.data[self._device]
        if hvac_mode == HVACMode.OFF and device_data.power:
            await self.coordinator.dolphin.turnOffManually(
                self.coordinator.user, self._device
            )
            if device_data.fixedTemperature:
                await self.coordinator.dolphin.turnOffFixedTemperature(
                    self.coordinator.user, self._device
                )
                device_data.fixedTemperature = False
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()

        elif hvac_mode == HVACMode.HEAT and not device_data.power:
            await self.coordinator.dolphin.turnOnManually(
                self.coordinator.user, self._attr_max_temp, self._device
            )
            await self.coordinator.async_request_refresh()
            self.async_write_ha_state()
