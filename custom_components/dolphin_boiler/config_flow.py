"""Config flow for dolphin integration."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import Any, cast

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .API.dolphin import Dolphin, User
from .API.dolphin_native import DolphinNative
from .const import (
    API_AUTH_FAILED,
    ATTR_DEVICE_NAME,
    ATTR_TIMER_ID,
    CONF_ENABLE_NATIVE_API,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
)
from .coordinator import UpdateCoordinator
from .timer_form import (
    TimerFormDefaults,
    build_add_timer_schema,
    build_timer_fields_schema,
    build_timer_select_schema,
    collect_timer_choices,
    resolve_timer_choice,
    validate_timer_input,
)

_LOGGER = logging.getLogger(__name__)


def is_native_api_enabled(entry: config_entries.ConfigEntry) -> bool:
    """Return whether the optional native mobile API is enabled for an entry."""
    return bool(
        entry.options.get(
            CONF_ENABLE_NATIVE_API,
            entry.data.get(CONF_ENABLE_NATIVE_API, False),
        )
    )


async def _test_native_credentials(
    hass: HomeAssistant, username: str, password: str
) -> bool:
    """Validate credentials against the Dolphin native mobile API."""
    native = DolphinNative(async_get_clientsession(hass), username, password)
    return await native.login()


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for dolphin."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._errors: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow for Dolphin."""
        return DolphinOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._errors = {}

        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            enable_native_api = bool(user_input.get(CONF_ENABLE_NATIVE_API, False))
            await self.async_set_unique_id(username.lower())
            self._abort_if_unique_id_configured()

            if not await self._test_credentials(username, password):
                self._errors["base"] = "auth"
                return await self._show_config_form(user_input)

            if enable_native_api and not await _test_native_credentials(
                self.hass, username, password
            ):
                self._errors["base"] = "native_auth"
                return await self._show_config_form(user_input)

            return self.async_create_entry(
                title=username,
                data={CONF_USERNAME: username, CONF_PASSWORD: password},
                options={CONF_ENABLE_NATIVE_API: enable_native_api},
            )

        return await self._show_config_form()

    async def _show_config_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        defaults = user_input or {}
        return self.async_show_form(
            step_id="user",
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Required(
                            CONF_USERNAME,
                            default=defaults.get(CONF_USERNAME, vol.UNDEFINED),
                        ): str,
                        vol.Required(
                            CONF_PASSWORD,
                            default=defaults.get(CONF_PASSWORD, vol.UNDEFINED),
                        ): str,
                        vol.Optional(
                            CONF_ENABLE_NATIVE_API,
                            default=bool(defaults.get(CONF_ENABLE_NATIVE_API, False)),
                        ): bool,
                    }
                ),
            ),
            errors=self._errors,
        )

    async def _test_credentials(self, username: str, password: str) -> bool:
        dolphin = Dolphin(async_get_clientsession(self.hass))
        user = User()
        user.email = username
        user = await dolphin.getAPIKey(user, password)
        return bool(user.api and user.api != API_AUTH_FAILED)


class DolphinOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Dolphin."""

    def __init__(self) -> None:
        """Initialize the Dolphin options flow."""
        self._edit_device: str | None = None
        self._edit_timer_id: str | None = None

    def _get_coordinator(self) -> UpdateCoordinator | None:
        """Return the loaded UpdateCoordinator for this config entry, if any."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        return coordinator if isinstance(coordinator, UpdateCoordinator) else None

    def _get_native_context(self) -> tuple[UpdateCoordinator, DolphinNative] | None:
        """Return (coordinator, native_api) when native timer operations are ready."""
        coordinator = self._get_coordinator()
        if (
            coordinator is None
            or coordinator.native_api is None
            or not coordinator.data
        ):
            return None
        return coordinator, coordinator.native_api

    async def _async_validate_stored_native_credentials(self) -> bool:
        """Validate stored entry credentials against the Dolphin native API."""
        username = self.config_entry.data.get(CONF_USERNAME)
        password = self.config_entry.data.get(CONF_PASSWORD)
        if (
            not isinstance(username, str)
            or not username.strip()
            or not isinstance(password, str)
            or not password
        ):
            return False
        return await _test_native_credentials(self.hass, username.strip(), password)

    async def _async_execute_timer_action(
        self,
        coordinator: UpdateCoordinator,
        action: Awaitable[bool],
        *,
        error_context: str,
    ) -> bool:
        """Run a native timer action and refresh coordinator data on success."""
        try:
            succeeded = await action
        except Exception:
            _LOGGER.exception("Unexpected error %s", error_context)
            return False
        if succeeded:
            await coordinator.async_refresh()
        return succeeded

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options menu when native API is active, else settings."""
        context = self._get_native_context()
        if is_native_api_enabled(self.config_entry) and context is not None:
            coordinator, _ = context
            menu_options = ["settings", "add_timer"]
            if collect_timer_choices(coordinator):
                menu_options.extend(["edit_timer", "delete_timer"])
            return self.async_show_menu(
                step_id="init",
                menu_options=menu_options,
            )

        return await self.async_step_settings(user_input)

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage general integration settings."""
        errors: dict[str, str] = {}
        default_enabled = is_native_api_enabled(self.config_entry)

        if user_input is not None:
            enable_native_api = bool(user_input.get(CONF_ENABLE_NATIVE_API, False))
            default_enabled = enable_native_api
            if (
                not enable_native_api
                or await self._async_validate_stored_native_credentials()
            ):
                return self.async_create_entry(
                    title="", data={CONF_ENABLE_NATIVE_API: enable_native_api}
                )
            errors["base"] = "native_auth"

        schema = vol.Schema(
            {vol.Optional(CONF_ENABLE_NATIVE_API, default=default_enabled): bool}
        )
        return self.async_show_form(
            step_id="settings", data_schema=cast(Any, schema), errors=errors
        )

    async def async_step_add_timer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a new Dolphin cloud timer."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason="native_api_unavailable")
        coordinator, native_api = context

        device_names = list(coordinator.data.keys())
        default_device = device_names[0]
        defaults = TimerFormDefaults.default()
        errors: dict[str, str] = {}

        if user_input is not None:
            device_name = (
                default_device
                if len(device_names) == 1
                else user_input.get(ATTR_DEVICE_NAME)
            )
            if not isinstance(device_name, str) or device_name not in coordinator.data:
                return self.async_abort(reason="native_api_unavailable")
            default_device = device_name
            defaults = defaults.with_user_input(user_input)
            validated = validate_timer_input(user_input)
            if isinstance(validated, str):
                errors["base"] = validated
            elif await self._async_execute_timer_action(
                coordinator,
                native_api.set_timer(device_name, *validated),
                error_context="creating Dolphin timer",
            ):
                return self.async_abort(reason="timer_added")
            else:
                errors["base"] = "timer_action_failed"

        schema = build_add_timer_schema(
            coordinator, device_names, default_device, defaults
        )
        return self.async_show_form(
            step_id="add_timer", data_schema=cast(Any, schema), errors=errors
        )

    async def async_step_edit_timer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select an existing Dolphin cloud timer to edit."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason="native_api_unavailable")
        coordinator, _ = context

        choices = collect_timer_choices(coordinator)
        if not choices:
            return self.async_abort(reason="no_timers")

        if user_input is not None:
            resolved = resolve_timer_choice(choices, user_input)
            if resolved is None:
                return self.async_abort(reason="timer_not_found")
            self._edit_device, self._edit_timer_id = resolved
            return await self.async_step_edit_timer_details()

        return self.async_show_form(
            step_id="edit_timer",
            data_schema=cast(Any, build_timer_select_schema(choices)),
        )

    async def async_step_edit_timer_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the selected Dolphin cloud timer."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason="native_api_unavailable")
        coordinator, native_api = context

        device_name, timer_id = self._edit_device, self._edit_timer_id
        if (
            device_name is None
            or timer_id is None
            or device_name not in coordinator.data
            or timer_id not in coordinator.data[device_name].timers
        ):
            return self.async_abort(reason="timer_not_found")

        defaults = TimerFormDefaults.from_timer(
            coordinator.data[device_name].timers[timer_id]
        )
        errors: dict[str, str] = {}

        if user_input is not None:
            defaults = defaults.with_user_input(user_input)
            validated = validate_timer_input(user_input)
            if isinstance(validated, str):
                errors["base"] = validated
            elif await self._async_execute_timer_action(
                coordinator,
                native_api.edit_timer(timer_id, device_name, *validated),
                error_context=f"updating Dolphin timer '{timer_id}'",
            ):
                return self.async_abort(reason="timer_updated")
            else:
                errors["base"] = "timer_action_failed"

        schema = vol.Schema(build_timer_fields_schema(defaults))
        return self.async_show_form(
            step_id="edit_timer_details", data_schema=cast(Any, schema), errors=errors
        )

    async def async_step_delete_timer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select and delete a Dolphin cloud timer."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason="native_api_unavailable")
        coordinator, native_api = context

        choices = collect_timer_choices(coordinator)
        if not choices:
            return self.async_abort(reason="no_timers")

        errors: dict[str, str] = {}
        default_timer: Any = vol.UNDEFINED

        if user_input is not None:
            resolved = resolve_timer_choice(choices, user_input)
            if resolved is None:
                return self.async_abort(reason="timer_not_found")
            default_timer = user_input[ATTR_TIMER_ID]
            _, timer_id = resolved
            if await self._async_execute_timer_action(
                coordinator,
                native_api.delete_timer(timer_id),
                error_context=f"deleting Dolphin timer '{timer_id}'",
            ):
                return self.async_abort(reason="timer_deleted")
            errors["base"] = "timer_action_failed"

        schema = build_timer_select_schema(choices, default=default_timer)
        return self.async_show_form(
            step_id="delete_timer", data_schema=cast(Any, schema), errors=errors
        )
