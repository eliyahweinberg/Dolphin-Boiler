"""Config flow for dolphin integration."""

from __future__ import annotations

import logging
from typing import Any, cast

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult

from .API.dolphin import Dolphin, User
from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN

_LOGGER = logging.getLogger(__name__)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for dolphin."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._errors: dict[str, str] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._errors = {}

        if user_input is not None:
            valid = await self._test_credentials(
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
            )
            if valid:
                return self.async_create_entry(title=DOMAIN, data=user_input)
            self._errors["base"] = "auth"

            return await self._show_config_form(user_input)

        user_input = {CONF_USERNAME: CONF_USERNAME, CONF_PASSWORD: CONF_PASSWORD}

        return await self._show_config_form(user_input)

    async def _show_config_form(
        self, user_input: dict[str, Any]
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="user",
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Required(
                            CONF_USERNAME, default=user_input[CONF_USERNAME]
                        ): str,
                        vol.Required(
                            CONF_PASSWORD, default=user_input[CONF_PASSWORD]
                        ): str,
                    }
                ),
            ),
            errors=self._errors,
        )

    async def _test_credentials(self, username: str, password: str) -> bool:
        async with Dolphin() as dolphin:
            user = User()
            user.email = username
            user = await dolphin.getAPIKey(user, password)
            if user.api and user.api != "failed":
                return True
        return False
