"""Config flow for dolphin integration."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final, Literal, cast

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
    ATTR_SCHEDULE_ID,
    CONF_ENABLE_NATIVE_API,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
)
from .coordinator import UpdateCoordinator
from .schedules import (
    FIXED_SCHEDULE,
    REGULAR_SCHEDULE,
    BaseScheduleHandler,
    build_device_select_schema,
    build_timer_select_schema,
    collect_timer_choices,
    get_schedule_handler,
    resolve_timer_choice,
)

_LOGGER = logging.getLogger(__name__)

_STEP_USER = "user"
_STEP_INIT = "init"
_STEP_SETTINGS = "settings"
_STEP_SELECT_SCHEDULE_DEVICE: Final = "select_schedule_device"
_STEP_EDIT_SCHEDULE = "edit_schedule"
_STEP_DELETE_SCHEDULE = "delete_schedule"

_ERROR_FIELD_BASE = "base"
_ERROR_AUTH = "auth"
_ERROR_NATIVE_AUTH = "native_auth"
_ERROR_SCHEDULE_ACTION_FAILED = "schedule_action_failed"

_ABORT_NATIVE_API_UNAVAILABLE = "native_api_unavailable"
_ABORT_NO_SCHEDULES = "no_schedules"
_ABORT_SCHEDULE_NOT_FOUND = "schedule_not_found"
_ABORT_SCHEDULE_MODE_CHANGED = "schedule_mode_changed"
_ABORT_SCHEDULE_ADDED = "schedule_added"
_ABORT_SCHEDULE_UPDATED = "schedule_updated"
_ABORT_SCHEDULE_DELETED = "schedule_deleted"


def is_native_api_enabled(entry: config_entries.ConfigEntry) -> bool:
    """Return whether the optional native mobile API is enabled for an entry."""
    return bool(
        entry.options.get(
            CONF_ENABLE_NATIVE_API,
            entry.data.get(CONF_ENABLE_NATIVE_API, False),
        )
    )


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
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        self._errors = {}

        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            enable_native_api = bool(
                user_input.get(CONF_ENABLE_NATIVE_API, False)
            )
            await self.async_set_unique_id(username.lower())
            self._abort_if_unique_id_configured()

            if not await self._test_credentials(username, password):
                self._errors[_ERROR_FIELD_BASE] = _ERROR_AUTH
                return await self._show_config_form(user_input)

            if enable_native_api and not await _test_native_credentials(
                self.hass,
                username,
                password,
            ):
                self._errors[_ERROR_FIELD_BASE] = _ERROR_NATIVE_AUTH
                return await self._show_config_form(user_input)

            return self.async_create_entry(
                title=username,
                data={
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                },
                options={CONF_ENABLE_NATIVE_API: enable_native_api},
            )

        return await self._show_config_form()

    async def _show_config_form(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        defaults = user_input or {}
        return self.async_show_form(
            step_id=_STEP_USER,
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
                            default=bool(
                                defaults.get(CONF_ENABLE_NATIVE_API, False)
                            ),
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
        self._selected_add_device: str | None = None
        self._edit_device: str | None = None
        self._edit_timer_id: str | None = None
        self._edit_schedule: BaseScheduleHandler[Any, Any, Any] | None = None

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the options menu when native API is active, else settings."""
        self._selected_add_device = None
        self._edit_device = None
        self._edit_timer_id = None
        self._edit_schedule = None
        context = self._get_native_context()
        if is_native_api_enabled(self.config_entry) and context is not None:
            coordinator, _ = context
            menu_options = [_STEP_SETTINGS, REGULAR_SCHEDULE.add_step_id]
            if collect_timer_choices(coordinator):
                menu_options.extend(
                    [_STEP_EDIT_SCHEDULE, _STEP_DELETE_SCHEDULE]
                )
            return self.async_show_menu(
                step_id=_STEP_INIT,
                menu_options=menu_options,
            )

        return await self.async_step_settings(user_input)

    async def async_step_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Manage general integration settings."""
        errors: dict[str, str] = {}
        default_enabled = is_native_api_enabled(self.config_entry)

        if user_input is not None:
            enable_native_api = bool(
                user_input.get(CONF_ENABLE_NATIVE_API, False)
            )
            default_enabled = enable_native_api
            if (
                not enable_native_api
                or await self._async_validate_stored_native_credentials()
            ):
                return self.async_create_entry(
                    title="",
                    data={CONF_ENABLE_NATIVE_API: enable_native_api},
                )
            errors[_ERROR_FIELD_BASE] = _ERROR_NATIVE_AUTH

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ENABLE_NATIVE_API,
                    default=default_enabled,
                ): bool
            }
        )
        return self.async_show_form(
            step_id=_STEP_SETTINGS,
            data_schema=cast(Any, schema),
            errors=errors,
        )

    async def async_step_add_schedule(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Add a new Dolphin cloud schedule, routing by device schedule mode."""
        return await self._async_run_add_schedule_form(
            user_input,
            REGULAR_SCHEDULE,
        )

    async def async_step_select_schedule_device(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select a device before adding a schedule when devices use mixed modes."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
        coordinator, _ = context

        device_names = list(coordinator.data.keys())
        if user_input is not None:
            device_name = user_input.get(ATTR_DEVICE_NAME)
            if (
                not isinstance(device_name, str)
                or device_name not in coordinator.data
                or device_name not in coordinator.settings_synced
            ):
                return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
            self._selected_add_device = device_name
            schedule = get_schedule_handler(
                coordinator.data[device_name].is_fixed_temperature_enabled
            )
            return await self._async_run_add_schedule_form(None, schedule)

        return self.async_show_form(
            step_id=_STEP_SELECT_SCHEDULE_DEVICE,
            data_schema=cast(
                Any,
                build_device_select_schema(coordinator, device_names),
            ),
        )

    async def async_step_add_fixed_schedule(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Add a new fixed-temperature Dolphin cloud schedule."""
        return await self._async_run_add_schedule_form(
            user_input,
            FIXED_SCHEDULE,
        )

    async def async_step_edit_schedule(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select an existing Dolphin cloud schedule to edit."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
        coordinator, _ = context

        choices = collect_timer_choices(coordinator)
        if not choices:
            return self.async_abort(reason=_ABORT_NO_SCHEDULES)

        if user_input is not None:
            resolved = resolve_timer_choice(choices, user_input)
            if resolved is None:
                return self.async_abort(reason=_ABORT_SCHEDULE_NOT_FOUND)
            self._edit_device = resolved.device_name
            self._edit_timer_id = resolved.timer_id
            self._edit_schedule = resolved.schedule
            return await self._async_run_edit_schedule_details_form(
                None,
                resolved.schedule,
            )

        return self.async_show_form(
            step_id=_STEP_EDIT_SCHEDULE,
            data_schema=cast(Any, build_timer_select_schema(choices)),
        )

    async def async_step_edit_schedule_details(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Edit the selected regular Dolphin cloud schedule."""
        return await self._async_run_edit_schedule_details_form(
            user_input,
            REGULAR_SCHEDULE,
        )

    async def async_step_edit_fixed_schedule_details(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Edit the selected fixed-temperature Dolphin cloud schedule."""
        return await self._async_run_edit_schedule_details_form(
            user_input,
            FIXED_SCHEDULE,
        )

    async def async_step_delete_schedule(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select and delete a Dolphin cloud schedule."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
        coordinator, native_api = context

        choices = collect_timer_choices(coordinator)
        if not choices:
            return self.async_abort(reason=_ABORT_NO_SCHEDULES)

        errors: dict[str, str] = {}
        default_schedule: Any = vol.UNDEFINED

        if user_input is not None:
            resolved = resolve_timer_choice(choices, user_input)
            if resolved is None:
                return self.async_abort(reason=_ABORT_SCHEDULE_NOT_FOUND)
            default_schedule = user_input[ATTR_SCHEDULE_ID]
            action = resolved.schedule.async_delete(
                native_api,
                resolved.timer_id,
            )
            if await self._async_execute_timer_action(
                coordinator,
                action,
                error_context=f"deleting Dolphin schedule '{resolved.timer_id}'",
            ):
                return self.async_abort(reason=_ABORT_SCHEDULE_DELETED)
            errors[_ERROR_FIELD_BASE] = _ERROR_SCHEDULE_ACTION_FAILED

        schema = build_timer_select_schema(choices, default=default_schedule)
        return self.async_show_form(
            step_id=_STEP_DELETE_SCHEDULE,
            data_schema=cast(Any, schema),
            errors=errors,
        )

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
        return await _test_native_credentials(
            self.hass,
            username.strip(),
            password,
        )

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

    def _resolve_add_target_devices(
        self,
        coordinator: UpdateCoordinator,
    ) -> list[str] | None:
        """Return target devices for an add-schedule step, or None if invalid."""
        if self._selected_add_device is not None:
            if self._selected_add_device not in coordinator.data:
                return None
            return [self._selected_add_device]
        return list(coordinator.data.keys())

    def _resolve_edit_timer(
        self,
        coordinator: UpdateCoordinator,
        schedule: BaseScheduleHandler[Any, Any, Any],
    ) -> tuple[str, str, Any] | None:
        """Validate edit target state and return (device_name, timer_id, timer)."""
        device_name, timer_id = self._edit_device, self._edit_timer_id
        if (
            self._edit_schedule is not schedule
            or device_name is None
            or timer_id is None
            or device_name not in coordinator.data
        ):
            return None
        device = coordinator.data[device_name]
        if device.is_fixed_temperature_enabled != schedule.is_fixed:
            return None
        timer = schedule.get_timers(device).get(timer_id)
        if timer is None:
            return None
        return device_name, timer_id, timer

    async def _async_handle_schedule_submit[ValidatedT](
        self,
        coordinator: UpdateCoordinator,
        user_input: Mapping[str, Any],
        validator: Callable[[Mapping[str, Any]], ValidatedT | str],
        action_factory: Callable[[ValidatedT], Awaitable[bool]],
        *,
        error_context: str,
        success_reason: str,
    ) -> tuple[dict[str, str], ConfigFlowResult | None]:
        """Validate form input, invoke native API action, and return errors or abort."""
        validated = validator(user_input)
        if isinstance(validated, str):
            return {_ERROR_FIELD_BASE: validated}, None
        if await self._async_execute_timer_action(
            coordinator,
            action_factory(validated),
            error_context=error_context,
        ):
            return {}, self.async_abort(reason=success_reason)
        return {_ERROR_FIELD_BASE: _ERROR_SCHEDULE_ACTION_FAILED}, None

    def _resolve_add_step_redirect(
        self,
        coordinator: UpdateCoordinator,
        target_devices: list[str],
        *,
        expecting_fixed: bool,
    ) -> BaseScheduleHandler[Any, Any, Any] | Literal["select_schedule_device"] | None:
        """Return target handler or step_id when device modes do not match the form."""
        if self._selected_add_device is not None:
            selected_fixed = coordinator.data[
                self._selected_add_device
            ].is_fixed_temperature_enabled
            if selected_fixed != expecting_fixed:
                return get_schedule_handler(selected_fixed)
            return None

        modes = {
            coordinator.data[dev].is_fixed_temperature_enabled
            for dev in target_devices
        }
        if len(modes) > 1:
            return _STEP_SELECT_SCHEDULE_DEVICE
        if modes != {expecting_fixed}:
            return get_schedule_handler(not expecting_fixed)
        return None

    async def _async_run_add_schedule_form(
        self,
        user_input: dict[str, Any] | None,
        schedule: BaseScheduleHandler[Any, Any, Any],
    ) -> ConfigFlowResult:
        """Render and handle submission for regular or fixed add-schedule forms."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
        coordinator, native_api = context

        target_devices = self._resolve_add_target_devices(coordinator)
        if not target_devices or any(
            dev not in coordinator.settings_synced for dev in target_devices
        ):
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)

        if user_input is None:
            redirect = self._resolve_add_step_redirect(
                coordinator,
                target_devices,
                expecting_fixed=schedule.is_fixed,
            )
            if redirect == _STEP_SELECT_SCHEDULE_DEVICE:
                return await self.async_step_select_schedule_device()
            if isinstance(redirect, BaseScheduleHandler):
                return await self._async_run_add_schedule_form(None, redirect)

        default_device = target_devices[0]
        defaults = schedule.default_form_values()
        errors: dict[str, str] = {}

        if user_input is not None:
            device_name = (
                default_device
                if len(target_devices) == 1
                else user_input.get(ATTR_DEVICE_NAME)
            )
            if not isinstance(device_name, str) or device_name not in coordinator.data:
                return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
            if (
                coordinator.data[device_name].is_fixed_temperature_enabled
                != schedule.is_fixed
            ):
                return self.async_abort(reason=_ABORT_SCHEDULE_MODE_CHANGED)
            default_device = device_name
            defaults = defaults.with_user_input(user_input)
            errors, abort_result = await self._async_handle_schedule_submit(
                coordinator,
                user_input,
                schedule.validate_form_input,
                lambda validated: schedule.async_create(
                    native_api,
                    device_name,
                    validated,
                ),
                error_context="creating Dolphin schedule",
                success_reason=_ABORT_SCHEDULE_ADDED,
            )
            if abort_result is not None:
                return abort_result

        schema = schedule.build_add_schema(
            coordinator,
            target_devices,
            default_device,
            defaults,
        )
        return self.async_show_form(
            step_id=schedule.add_step_id,
            data_schema=cast(Any, schema),
            errors=errors,
        )

    async def _async_run_edit_schedule_details_form(
        self,
        user_input: dict[str, Any] | None,
        schedule: BaseScheduleHandler[Any, Any, Any],
    ) -> ConfigFlowResult:
        """Render and handle submission for regular or fixed edit-details forms."""
        context = self._get_native_context()
        if context is None:
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
        coordinator, native_api = context

        resolved = self._resolve_edit_timer(coordinator, schedule)
        if resolved is None:
            return self.async_abort(reason=_ABORT_SCHEDULE_NOT_FOUND)
        device_name, timer_id, timer = resolved

        defaults = schedule.form_values_from_timer(timer)
        errors: dict[str, str] = {}

        if user_input is not None:
            defaults = defaults.with_user_input(user_input)
            errors, abort_result = await self._async_handle_schedule_submit(
                coordinator,
                user_input,
                schedule.validate_form_input,
                lambda validated: schedule.async_update(
                    native_api,
                    timer_id,
                    device_name,
                    validated,
                ),
                error_context=f"updating Dolphin schedule '{timer_id}'",
                success_reason=_ABORT_SCHEDULE_UPDATED,
            )
            if abort_result is not None:
                return abort_result

        schema = vol.Schema(schedule.build_fields_schema(defaults))
        return self.async_show_form(
            step_id=schedule.edit_details_step_id,
            data_schema=cast(Any, schema),
            errors=errors,
        )


async def _test_native_credentials(
    hass: HomeAssistant,
    username: str,
    password: str,
) -> bool:
    """Validate credentials against the Dolphin native mobile API."""
    native = DolphinNative(async_get_clientsession(hass), username, password)
    return await native.login()
