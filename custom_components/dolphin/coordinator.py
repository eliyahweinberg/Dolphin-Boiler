import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .API.dolphin import Device, Dolphin, User
from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER: logging.Logger = logging.getLogger(__package__)


class UpdateCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Class to manage fetching Dolphin data from single endpoint."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        dolphin: Dolphin,
        user: User,
    ) -> None:
        """Initialize global Dolphin data updater."""
        self.dolphin = dolphin
        self.user: User = user
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )

    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch data from Dolphin."""
        try:
            return await self.dolphin.update(self.user)
        except Exception as err:
            raise UpdateFailed(f"Error communicating with Dolphin API: {err}") from err
