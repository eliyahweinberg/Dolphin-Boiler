"""Config flow for dolphin integration."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final, Literal, cast

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .API.dolphin import Dolphin, DolphinError, DolphinLoginError
from .API.dolphin_native import DolphinNative, DolphinNativeAuthError
from .const import (
    ATTR_DEVICE_NAME,
    ATTR_SCHEDULE_ID,
    CONF_ENABLE_NATIVE_API,
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_PASSWORD,
    CONF_SCHEDULE_LABEL_NAME,
    CONF_USERNAME,
    DOMAIN,
    SCHEDULE_LABEL_NAME,
)
from .coordinator import UpdateCoordinator
from .schedules import (
    FIXED_SCHEDULE,
    REGULAR_SCHEDULE,
    BaseScheduleHandler,
    build_device_select_schema,
    build_schedule_label_option_schema,
    build_schedule_label_schema,
    build_timer_select_schema,
    collect_timer_choices,
    get_schedule_handler,
    parse_schedule_label_input,
    resolve_schedule_label_name,
    resolve_timer_choice,
)
from .timer_switch import remove_schedule_label_from_entry_timers

_LOGGER = logging.getLogger(__name__)

_STEP_USER = "user"
_STEP_REAUTH_CONFIRM = "reauth_confirm"
_STEP_RECONFIGURE = "reconfigure"
_STEP_SCHEDULE_LABEL_OPTION = "schedule_label_option"
_STEP_SCHEDULE_LABEL = "schedule_label"
_STEP_INIT = "init"
_STEP_SETTINGS = "settings"
_STEP_SELECT_SCHEDULE_DEVICE: Final = "select_schedule_device"
_STEP_EDIT_SCHEDULE = "edit_schedule"
_STEP_DELETE_SCHEDULE = "delete_schedule"

_ERROR_FIELD_BASE = "base"
_ERROR_AUTH = "auth"
_ERROR_CANNOT_CONNECT = "cannot_connect"
_ERROR_NATIVE_AUTH = "native_auth"
_ERROR_SCHEDULE_ACTION_FAILED = "schedule_action_failed"

_ABORT_NATIVE_API_UNAVAILABLE = "native_api_unavailable"
_ABORT_NO_SCHEDULES = "no_schedules"
_ABORT_SCHEDULE_NOT_FOUND = "schedule_not_found"
_ABORT_SCHEDULE_MODE_CHANGED = "schedule_mode_changed"
_ABORT_SCHEDULE_ADDED = "schedule_added"
_ABORT_SCHEDULE_UPDATED = "schedule_updated"
_ABORT_SCHEDULE_DELETED = "schedule_deleted"
_ABORT_REAUTH_SUCCESSFUL = "reauth_successful"
_ABORT_REAUTH_REQUIRED = "reauth_required"
_ABORT_RECONFIGURE_SUCCESSFUL = "reconfigure_successful"

_PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD)
)


def is_native_api_enabled(entry: config_entries.ConfigEntry) -> bool:
    """Return whether the optional native mobile API is enabled for an entry."""
    return bool(
        entry.options.get(
            CONF_ENABLE_NATIVE_API,
            entry.data.get(CONF_ENABLE_NATIVE_API, False),
        )
    )


def is_schedule_label_enabled(entry: config_entries.ConfigEntry) -> bool:
    """Return whether automatic HA schedule label assignment is enabled."""
    return is_native_api_enabled(entry) and bool(
        entry.options.get(CONF_ENABLE_SCHEDULE_LABEL, False)
    )


def get_schedule_label_name(entry: config_entries.ConfigEntry) -> str:
    """Return the configured HA schedule label name, or the default."""
    return resolve_schedule_label_name(entry.options)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for dolphin."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize."""
        self._errors: dict[str, str] = {}
        self._pending_username: str = ""
        self._pending_password: str = ""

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
        self._pending_username = ""
        self._pending_password = ""

        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            enable_native_api = bool(
                user_input.get(CONF_ENABLE_NATIVE_API, False)
            )
            await self.async_set_unique_id(username.lower())
            self._abort_if_unique_id_configured()

            if (
                error := await self._async_validate_credentials(
                    username,
                    password,
                    check_native=enable_native_api,
                )
            ) is not None:
                self._errors[_ERROR_FIELD_BASE] = error
                return await self._show_config_form(user_input)

            if enable_native_api:
                self._pending_username = username
                self._pending_password = password
                return await self.async_step_schedule_label_option()

            return self.async_create_entry(
                title=username,
                data={
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                },
                options={CONF_ENABLE_NATIVE_API: False},
            )

        return await self._show_config_form()

    def _consume_pending_credentials(self) -> tuple[str, str]:
        """Return and clear pending credentials stored across setup steps."""
        username, password = self._pending_username, self._pending_password
        self._pending_username = ""
        self._pending_password = ""
        return username, password

    async def async_step_schedule_label_option(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Ask whether to assign a Home Assistant label to schedule switches."""
        if user_input is not None:
            if not bool(user_input.get(CONF_ENABLE_SCHEDULE_LABEL, False)):
                username, password = self._consume_pending_credentials()
                return self.async_create_entry(
                    title=username,
                    data={
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                    },
                    options={
                        CONF_ENABLE_NATIVE_API: True,
                        CONF_ENABLE_SCHEDULE_LABEL: False,
                    },
                )
            return await self.async_step_schedule_label()

        return self.async_show_form(
            step_id=_STEP_SCHEDULE_LABEL_OPTION,
            data_schema=cast(Any, build_schedule_label_option_schema()),
        )

    async def async_step_schedule_label(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure the Home Assistant label name for schedule switches."""
        errors: dict[str, str] = {}
        default_label = SCHEDULE_LABEL_NAME

        if user_input is not None:
            label_name, raw_label, errors = parse_schedule_label_input(user_input)
            default_label = raw_label
            if not errors:
                username, password = self._consume_pending_credentials()
                return self.async_create_entry(
                    title=username,
                    data={
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                    },
                    options={
                        CONF_ENABLE_NATIVE_API: True,
                        CONF_ENABLE_SCHEDULE_LABEL: True,
                        CONF_SCHEDULE_LABEL_NAME: label_name,
                    },
                )

        return self.async_show_form(
            step_id=_STEP_SCHEDULE_LABEL,
            data_schema=cast(Any, build_schedule_label_schema(default_label)),
            errors=errors,
        )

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
                        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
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

    async def async_step_reauth(
        self,
        entry_data: Mapping[str, Any],
    ) -> ConfigFlowResult:
        """Handle re-authentication when stored credentials fail."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Confirm updated credentials during re-authentication."""
        return await self._async_update_credentials_step(
            entry=self._get_reauth_entry(),
            step_id=_STEP_REAUTH_CONFIRM,
            success_reason=_ABORT_REAUTH_SUCCESSFUL,
            user_input=user_input,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle reconfiguration of Dolphin account credentials."""
        return await self._async_update_credentials_step(
            entry=self._get_reconfigure_entry(),
            step_id=_STEP_RECONFIGURE,
            success_reason=_ABORT_RECONFIGURE_SUCCESSFUL,
            user_input=user_input,
        )

    async def _async_update_credentials_step(
        self,
        *,
        entry: config_entries.ConfigEntry,
        step_id: str,
        success_reason: str,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Validate and save updated credentials for reauth or reconfigure."""
        errors: dict[str, str] = {}
        default_username = str(entry.data.get(CONF_USERNAME, ""))

        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            default_username = username
            if (
                error := await self._async_validate_credentials(
                    username,
                    password,
                    check_native=is_native_api_enabled(entry),
                )
            ) is not None:
                errors[_ERROR_FIELD_BASE] = error
            else:
                new_unique_id = username.lower()
                if new_unique_id != entry.unique_id:
                    await self.async_set_unique_id(new_unique_id)
                    self._abort_if_unique_id_configured()
                    if entry.unique_id is not None:
                        dev_reg = dr.async_get(self.hass)
                        for device in list(
                            dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
                        ):
                            dev_reg.async_update_device(
                                device.id,
                                remove_config_entry_id=entry.entry_id,
                            )
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=new_unique_id,
                    title=username,
                    data_updates={
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                    },
                    reason=success_reason,
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Required(
                            CONF_USERNAME,
                            default=default_username or vol.UNDEFINED,
                        ): str,
                        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
                    }
                ),
            ),
            errors=errors,
        )

    async def _async_validate_credentials(
        self,
        username: str,
        password: str,
        *,
        check_native: bool,
    ) -> str | None:
        """Validate cloud and optional native credentials, returning an error key."""
        if not username or not password:
            return _ERROR_AUTH
        if (error := await self._test_credentials(username, password)) is not None:
            return error
        if check_native and (
            native_error := await _test_native_credentials(
                self.hass,
                username,
                password,
            )
        ) is not None:
            return native_error
        return None

    async def _test_credentials(self, username: str, password: str) -> str | None:
        """Validate credentials against Dolphin cloud, returning an error key."""
        dolphin = Dolphin(async_get_clientsession(self.hass))
        try:
            await dolphin.login(username, password)
        except DolphinLoginError as err:
            _LOGGER.warning("Dolphin login rejected: %s", err)
            return _ERROR_AUTH
        except DolphinError as err:
            _LOGGER.warning("Could not connect to Dolphin: %s", err)
            return _ERROR_CANNOT_CONNECT
        return None


class DolphinOptionsFlow(config_entries.OptionsFlowWithReload):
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
        currently_native = is_native_api_enabled(self.config_entry)
        currently_label_enabled = is_schedule_label_enabled(self.config_entry)
        default_enabled = currently_native
        default_label_enabled = currently_label_enabled

        if user_input is not None:
            default_enabled = bool(user_input.get(CONF_ENABLE_NATIVE_API, False))
            default_label_enabled = bool(
                user_input.get(CONF_ENABLE_SCHEDULE_LABEL, False)
            )
            result = await self._async_handle_settings_submit(
                enable_native_api=default_enabled,
                enable_schedule_label=default_label_enabled,
                currently_native=currently_native,
                currently_label_enabled=currently_label_enabled,
            )
            if isinstance(result, str):
                errors[_ERROR_FIELD_BASE] = result
            elif result is not None:
                return result

        schema_fields: dict[Any, Any] = {
            vol.Optional(
                CONF_ENABLE_NATIVE_API,
                default=default_enabled,
            ): bool,
        }
        if currently_native:
            schema_fields[
                vol.Optional(
                    CONF_ENABLE_SCHEDULE_LABEL,
                    default=default_label_enabled,
                )
            ] = bool

        return self.async_show_form(
            step_id=_STEP_SETTINGS,
            data_schema=cast(Any, vol.Schema(schema_fields)),
            errors=errors,
        )

    async def _async_handle_settings_submit(
        self,
        *,
        enable_native_api: bool,
        enable_schedule_label: bool,
        currently_native: bool,
        currently_label_enabled: bool,
    ) -> ConfigFlowResult | str | None:
        """Process settings submission; return error key if native check fails."""
        if not enable_native_api:
            return self.async_create_entry(
                title="",
                data={
                    CONF_ENABLE_NATIVE_API: False,
                    CONF_ENABLE_SCHEDULE_LABEL: False,
                },
            )

        if not currently_native and (
            error := await self._async_validate_stored_native_credentials()
        ) is not None:
            return error
        if not currently_native:
            return await self.async_step_schedule_label_option()
        if enable_schedule_label:
            return await self.async_step_schedule_label()

        if currently_label_enabled:
            remove_schedule_label_from_entry_timers(
                self.hass,
                self.config_entry.entry_id,
                get_schedule_label_name(self.config_entry),
            )
        return self.async_create_entry(
            title="",
            data={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: False,
            },
        )

    async def async_step_schedule_label_option(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Ask whether to assign a Home Assistant label to schedule switches."""
        if user_input is not None:
            if not bool(user_input.get(CONF_ENABLE_SCHEDULE_LABEL, False)):
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_ENABLE_NATIVE_API: True,
                        CONF_ENABLE_SCHEDULE_LABEL: False,
                    },
                )
            return await self.async_step_schedule_label()

        return self.async_show_form(
            step_id=_STEP_SCHEDULE_LABEL_OPTION,
            data_schema=cast(Any, build_schedule_label_option_schema()),
        )

    async def async_step_schedule_label(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure the Home Assistant label name for schedule switches."""
        errors: dict[str, str] = {}
        default_label = get_schedule_label_name(self.config_entry)

        if user_input is not None:
            label_name, raw_label, errors = parse_schedule_label_input(user_input)
            default_label = raw_label
            if not errors:
                if is_schedule_label_enabled(self.config_entry):
                    old_label = get_schedule_label_name(self.config_entry)
                    if old_label != label_name:
                        remove_schedule_label_from_entry_timers(
                            self.hass,
                            self.config_entry.entry_id,
                            old_label,
                        )
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_ENABLE_NATIVE_API: True,
                        CONF_ENABLE_SCHEDULE_LABEL: True,
                        CONF_SCHEDULE_LABEL_NAME: label_name,
                    },
                )

        return self.async_show_form(
            step_id=_STEP_SCHEDULE_LABEL,
            data_schema=cast(Any, build_schedule_label_schema(default_label)),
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

        device_names = [
            dev for dev in coordinator.data if dev in coordinator.settings_synced
        ]
        if not device_names:
            return self.async_abort(reason=_ABORT_NATIVE_API_UNAVAILABLE)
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
            outcome = await self._async_execute_timer_action(
                coordinator,
                action,
                error_context=f"deleting Dolphin schedule '{resolved.timer_id}'",
                device_name=resolved.device_name,
            )
            if outcome == "reauth":
                return self.async_abort(reason=_ABORT_REAUTH_REQUIRED)
            if outcome == "ok":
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
        if self.config_entry.state is not config_entries.ConfigEntryState.LOADED:
            return None
        coordinator = getattr(self.config_entry, "runtime_data", None)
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

    async def _async_validate_stored_native_credentials(self) -> str | None:
        """Validate stored entry credentials against the Dolphin native API."""
        username = self.config_entry.data.get(CONF_USERNAME)
        password = self.config_entry.data.get(CONF_PASSWORD)
        if (
            not isinstance(username, str)
            or not username.strip()
            or not isinstance(password, str)
            or not password
        ):
            return _ERROR_NATIVE_AUTH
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
        device_name: str | None = None,
    ) -> Literal["ok", "failed", "reauth"]:
        """Run a native timer action and refresh coordinator data on success."""
        try:
            succeeded = await action
        except DolphinNativeAuthError as err:
            coordinator.handle_native_auth_error(err)
            return "reauth"
        except Exception:
            _LOGGER.exception("Unexpected error %s", error_context)
            return "failed"
        if succeeded:
            try:
                if device_name is not None:
                    await coordinator.async_refresh_device_schedules(device_name)
                else:
                    await coordinator.async_refresh()
            except ConfigEntryAuthFailed:
                return "reauth"
            return "ok"
        return "failed"

    def _resolve_add_target_devices(
        self,
        coordinator: UpdateCoordinator,
    ) -> list[str] | None:
        """Return target devices for an add-schedule step, or None if invalid."""
        if self._selected_add_device is not None:
            if (
                self._selected_add_device not in coordinator.data
                or self._selected_add_device not in coordinator.settings_synced
            ):
                return None
            return [self._selected_add_device]
        return [dev for dev in coordinator.data if dev in coordinator.settings_synced]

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
        device_name: str | None = None,
    ) -> tuple[dict[str, str], ConfigFlowResult | None]:
        """Validate form input, invoke native API action, and return errors or abort."""
        validated = validator(user_input)
        if isinstance(validated, str):
            return {_ERROR_FIELD_BASE: validated}, None
        outcome = await self._async_execute_timer_action(
            coordinator,
            action_factory(validated),
            error_context=error_context,
            device_name=device_name,
        )
        if outcome == "reauth":
            return {}, self.async_abort(reason=_ABORT_REAUTH_REQUIRED)
        if outcome == "ok":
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
            if not isinstance(device_name, str) or device_name not in target_devices:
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
                device_name=device_name,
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
                    existing=timer,
                ),
                error_context=f"updating Dolphin schedule '{timer_id}'",
                success_reason=_ABORT_SCHEDULE_UPDATED,
                device_name=device_name,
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
) -> str | None:
    """Validate credentials against the Dolphin native mobile API."""
    native = DolphinNative(async_get_clientsession(hass), username, password)
    try:
        if await native.login():
            return None
    except DolphinNativeAuthError as err:
        _LOGGER.warning("Dolphin native login failed: %s", err)
        return _ERROR_NATIVE_AUTH
    except Exception as err:
        _LOGGER.warning("Could not connect to Dolphin native API: %s", err)
        return _ERROR_CANNOT_CONNECT
    return _ERROR_CANNOT_CONNECT
