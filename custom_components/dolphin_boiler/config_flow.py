"""Config flow for dolphin integration."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import time as dt_time
from typing import Any, cast

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TimeSelector,
)

from .API.dolphin import Dolphin, User
from .API.dolphin_native import DolphinNative
from .API.models import Timer
from .const import (
    API_AUTH_FAILED,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_IS_ONCE,
    ATTR_QUANTITY,
    ATTR_TIME,
    ATTR_TIMER_ID,
    CONF_ENABLE_NATIVE_API,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    MAX_TEMP,
    VALID_TIMER_DAYS,
)
from .coordinator import UpdateCoordinator

_LOGGER = logging.getLogger(__name__)

_DEFAULT_TIMER_TIME = "07:00:00"
_DEFAULT_TIMER_QUANTITY = 55
_MIN_TEMP_QUANTITY = 37
_TIMER_KEY_SEPARATOR = "\x1f"
_STRICT_TIME_PATTERN = re.compile(
    r"^(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$"
)
_FLEXIBLE_TIME_PATTERN = re.compile(
    r"^(?:[0-9]|[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$"
)
_VALID_DAYS_BY_LOWER = {day.lower(): day for day in VALID_TIMER_DAYS}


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


def _normalize_selector_time(raw_time: str) -> str:
    """Normalize a stored timer time string to HH:MM:SS for TimeSelector."""
    cleaned = raw_time.strip()
    if not _FLEXIBLE_TIME_PATTERN.fullmatch(cleaned):
        return _DEFAULT_TIMER_TIME
    parts = cleaned.split(":")
    hour = parts[0].zfill(2)
    minute = parts[1]
    second = parts[2] if len(parts) == 3 else "00"
    return f"{hour}:{minute}:{second}"


def _format_timer_time(raw_time: str) -> str:
    """Format a timer time string as HH:MM for human-readable labels."""
    cleaned = raw_time.strip()
    parts = cleaned.split(":")
    if len(parts) in (2, 3) and parts[0].isascii() and parts[0].isdigit():
        return f"{parts[0].zfill(2)}:{parts[1]}"
    return cleaned or "--:--"


def _format_timer_label(
    coordinator: UpdateCoordinator,
    device_name: str,
    timer: Timer,
    *,
    include_device: bool,
) -> str:
    """Build a human-readable label for a timer option."""
    parts: list[str] = [_format_timer_time(timer.time)]
    if timer.label:
        parts.append(timer.label)
    if timer.is_once:
        parts.append("Once")
    elif timer.days:
        parts.append(", ".join(timer.days))
    if timer.quantity is not None:
        if timer.quantity >= _MIN_TEMP_QUANTITY:
            parts.append(f"{timer.quantity}°C")
        elif timer.quantity == 1:
            parts.append("1 shower")
        else:
            parts.append(f"{timer.quantity} showers")
    summary = " — ".join(parts)
    if include_device:
        return f"{coordinator.get_device_name(device_name)} ({device_name}): {summary}"
    return summary


def _validate_time_input(raw_time: Any) -> str | None:
    """Validate HH:MM or HH:MM:SS time input (00-23, 00-59, ASCII digits)."""
    if isinstance(raw_time, dt_time):
        return raw_time.strftime("%H:%M:%S")
    if not isinstance(raw_time, str):
        return None
    cleaned = raw_time.strip()
    if not _STRICT_TIME_PATTERN.fullmatch(cleaned):
        return None
    return cleaned


def _validate_timer_input(
    user_input: Mapping[str, Any],
) -> tuple[str, list[str], bool, int] | str:
    """Validate timer form fields; return parsed tuple or error key."""
    time_str = _validate_time_input(user_input.get(ATTR_TIME))
    if time_str is None:
        return "invalid_time"

    raw_days = user_input.get(ATTR_DAYS, [])
    days: list[str] = []
    if isinstance(raw_days, list):
        for day in raw_days:
            if isinstance(day, str):
                normalized = _VALID_DAYS_BY_LOWER.get(day.strip().lower())
                if normalized is not None and normalized not in days:
                    days.append(normalized)

    is_once = bool(user_input.get(ATTR_IS_ONCE, False))
    if not is_once and not days:
        return "days_required"

    raw_quantity = user_input.get(ATTR_QUANTITY)
    if isinstance(raw_quantity, bool):
        return "invalid_quantity"
    if isinstance(raw_quantity, float) and raw_quantity.is_integer():
        quantity: Any = int(raw_quantity)
    elif isinstance(raw_quantity, int):
        quantity = raw_quantity
    else:
        return "invalid_quantity"

    if not 1 <= quantity <= MAX_TEMP:
        return "invalid_quantity"

    return time_str, days, is_once, quantity


def _build_timer_fields_schema(
    *,
    default_time: Any,
    default_days: Any,
    default_is_once: bool,
    default_quantity: Any,
) -> dict[Any, Any]:
    """Return voluptuous schema fields shared by add and edit timer forms."""
    return {
        vol.Required(ATTR_TIME, default=default_time): TimeSelector(),
        vol.Optional(ATTR_DAYS, default=default_days): SelectSelector(
            SelectSelectorConfig(
                options=list(VALID_TIMER_DAYS),
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        ),
        vol.Optional(ATTR_IS_ONCE, default=default_is_once): BooleanSelector(),
        vol.Required(ATTR_QUANTITY, default=default_quantity): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=MAX_TEMP,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
    }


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

    def _get_timer_choices(
        self, coordinator: UpdateCoordinator
    ) -> list[tuple[str, str, str, str]]:
        """Collect (key, device_name, timer_id, label) for all timers."""
        if not coordinator.data:
            return []
        include_device = len(coordinator.data) > 1
        choices: list[tuple[str, str, str, str]] = []
        for device_name, device in coordinator.data.items():
            for timer_id, timer in device.timers.items():
                key = f"{device_name}{_TIMER_KEY_SEPARATOR}{timer_id}"
                label = _format_timer_label(
                    coordinator,
                    device_name,
                    timer,
                    include_device=include_device,
                )
                choices.append((key, device_name, timer_id, label))
        return choices

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options menu when native API is active, else settings."""
        coordinator = self._get_coordinator()
        if (
            is_native_api_enabled(self.config_entry)
            and coordinator is not None
            and coordinator.native_api is not None
            and coordinator.data
        ):
            menu_options = ["settings", "add_timer"]
            if self._get_timer_choices(coordinator):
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
            if not enable_native_api:
                return self.async_create_entry(
                    title="",
                    data={CONF_ENABLE_NATIVE_API: False},
                )

            username = self.config_entry.data.get(CONF_USERNAME)
            password = self.config_entry.data.get(CONF_PASSWORD)
            if (
                isinstance(username, str)
                and username.strip()
                and isinstance(password, str)
                and password
                and await _test_native_credentials(
                    self.hass, username.strip(), password
                )
            ):
                return self.async_create_entry(
                    title="",
                    data={CONF_ENABLE_NATIVE_API: True},
                )
            errors["base"] = "native_auth"

        return self.async_show_form(
            step_id="settings",
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Optional(
                            CONF_ENABLE_NATIVE_API,
                            default=default_enabled,
                        ): bool,
                    }
                ),
            ),
            errors=errors,
        )

    async def async_step_add_timer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a new Dolphin cloud timer."""
        coordinator = self._get_coordinator()
        if (
            coordinator is None
            or coordinator.native_api is None
            or not coordinator.data
        ):
            return self.async_abort(reason="native_api_unavailable")

        device_names = list(coordinator.data.keys())
        default_device = device_names[0]
        default_time: Any = _DEFAULT_TIMER_TIME
        default_days: Any = []
        default_is_once = False
        default_quantity: Any = _DEFAULT_TIMER_QUANTITY
        errors: dict[str, str] = {}

        if user_input is not None:
            device_name = (
                device_names[0]
                if len(device_names) == 1
                else user_input.get(ATTR_DEVICE_NAME)
            )
            if not isinstance(device_name, str) or device_name not in coordinator.data:
                return self.async_abort(reason="native_api_unavailable")

            default_device = device_name
            default_time = user_input.get(ATTR_TIME, default_time)
            raw_days_input = user_input.get(ATTR_DAYS)
            default_days = raw_days_input if isinstance(raw_days_input, list) else []
            default_is_once = bool(user_input.get(ATTR_IS_ONCE, False))
            default_quantity = user_input.get(ATTR_QUANTITY, default_quantity)

            validated = _validate_timer_input(user_input)
            if isinstance(validated, str):
                errors["base"] = validated
            else:
                time_str, days, is_once, quantity = validated
                try:
                    succeeded = await coordinator.native_api.set_timer(
                        device_name, time_str, days, is_once, quantity
                    )
                except Exception:
                    _LOGGER.exception("Unexpected error creating Dolphin timer")
                    succeeded = False
                if succeeded:
                    await coordinator.async_refresh()
                    return self.async_abort(reason="timer_added")
                errors["base"] = "timer_action_failed"

        schema_fields: dict[Any, Any] = {}
        if len(device_names) > 1:
            device_options = [
                SelectOptionDict(
                    value=dev,
                    label=f"{coordinator.get_device_name(dev)} ({dev})",
                )
                for dev in device_names
            ]
            schema_fields[vol.Required(ATTR_DEVICE_NAME, default=default_device)] = (
                SelectSelector(
                    SelectSelectorConfig(
                        options=device_options,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            )
        schema_fields.update(
            _build_timer_fields_schema(
                default_time=default_time,
                default_days=default_days,
                default_is_once=default_is_once,
                default_quantity=default_quantity,
            )
        )

        return self.async_show_form(
            step_id="add_timer",
            data_schema=cast(Any, vol.Schema(schema_fields)),
            errors=errors,
        )

    async def async_step_edit_timer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select an existing Dolphin cloud timer to edit."""
        coordinator = self._get_coordinator()
        if (
            coordinator is None
            or coordinator.native_api is None
            or not coordinator.data
        ):
            return self.async_abort(reason="native_api_unavailable")

        choices = self._get_timer_choices(coordinator)
        if not choices:
            return self.async_abort(reason="no_timers")

        choice_map = {
            key: (device_name, timer_id)
            for key, device_name, timer_id, _ in choices
        }
        if user_input is not None:
            selected_key = user_input.get(ATTR_TIMER_ID)
            resolved = (
                choice_map.get(selected_key)
                if isinstance(selected_key, str)
                else None
            )
            if resolved is None:
                return self.async_abort(reason="timer_not_found")
            self._edit_device, self._edit_timer_id = resolved
            return await self.async_step_edit_timer_details()

        options = [
            SelectOptionDict(value=key, label=label)
            for key, _, _, label in choices
        ]
        return self.async_show_form(
            step_id="edit_timer",
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Required(ATTR_TIMER_ID): SelectSelector(
                            SelectSelectorConfig(
                                options=options,
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                    }
                ),
            ),
        )

    async def async_step_edit_timer_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the selected Dolphin cloud timer."""
        coordinator = self._get_coordinator()
        if (
            coordinator is None
            or coordinator.native_api is None
            or not coordinator.data
        ):
            return self.async_abort(reason="native_api_unavailable")

        device_name = self._edit_device
        timer_id = self._edit_timer_id
        if (
            device_name is None
            or timer_id is None
            or device_name not in coordinator.data
            or timer_id not in coordinator.data[device_name].timers
        ):
            return self.async_abort(reason="timer_not_found")

        timer = coordinator.data[device_name].timers[timer_id]
        default_time: Any = _normalize_selector_time(timer.time)
        default_days: Any = list(
            dict.fromkeys(
                _VALID_DAYS_BY_LOWER[d.strip().lower()]
                for d in timer.days
                if isinstance(d, str) and d.strip().lower() in _VALID_DAYS_BY_LOWER
            )
        )
        default_is_once = timer.is_once
        default_quantity: Any = (
            timer.quantity
            if timer.quantity is not None and 1 <= timer.quantity <= MAX_TEMP
            else _DEFAULT_TIMER_QUANTITY
        )
        errors: dict[str, str] = {}

        if user_input is not None:
            default_time = user_input.get(ATTR_TIME, default_time)
            raw_days_input = user_input.get(ATTR_DAYS)
            default_days = raw_days_input if isinstance(raw_days_input, list) else []
            default_is_once = bool(user_input.get(ATTR_IS_ONCE, False))
            default_quantity = user_input.get(ATTR_QUANTITY, default_quantity)

            validated = _validate_timer_input(user_input)
            if isinstance(validated, str):
                errors["base"] = validated
            else:
                time_str, days, is_once, quantity = validated
                try:
                    succeeded = await coordinator.native_api.edit_timer(
                        timer_id, device_name, time_str, days, is_once, quantity
                    )
                except Exception:
                    _LOGGER.exception(
                        "Unexpected error updating Dolphin timer '%s'", timer_id
                    )
                    succeeded = False
                if succeeded:
                    await coordinator.async_refresh()
                    return self.async_abort(reason="timer_updated")
                errors["base"] = "timer_action_failed"

        return self.async_show_form(
            step_id="edit_timer_details",
            data_schema=cast(
                Any,
                vol.Schema(
                    _build_timer_fields_schema(
                        default_time=default_time,
                        default_days=default_days,
                        default_is_once=default_is_once,
                        default_quantity=default_quantity,
                    )
                ),
            ),
            errors=errors,
        )

    async def async_step_delete_timer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select and delete a Dolphin cloud timer."""
        coordinator = self._get_coordinator()
        if (
            coordinator is None
            or coordinator.native_api is None
            or not coordinator.data
        ):
            return self.async_abort(reason="native_api_unavailable")

        choices = self._get_timer_choices(coordinator)
        if not choices:
            return self.async_abort(reason="no_timers")

        choice_map = {
            key: (device_name, timer_id)
            for key, device_name, timer_id, _ in choices
        }
        errors: dict[str, str] = {}
        default_timer: Any = vol.UNDEFINED

        if user_input is not None:
            selected_key = user_input.get(ATTR_TIMER_ID)
            resolved = (
                choice_map.get(selected_key)
                if isinstance(selected_key, str)
                else None
            )
            if resolved is None:
                return self.async_abort(reason="timer_not_found")
            default_timer = selected_key
            _, timer_id = resolved
            try:
                succeeded = await coordinator.native_api.delete_timer(timer_id)
            except Exception:
                _LOGGER.exception(
                    "Unexpected error deleting Dolphin timer '%s'", timer_id
                )
                succeeded = False
            if succeeded:
                await coordinator.async_refresh()
                return self.async_abort(reason="timer_deleted")
            errors["base"] = "timer_action_failed"

        options = [
            SelectOptionDict(value=key, label=label)
            for key, _, _, label in choices
        ]
        return self.async_show_form(
            step_id="delete_timer",
            data_schema=cast(
                Any,
                vol.Schema(
                    {
                        vol.Required(
                            ATTR_TIMER_ID, default=default_timer
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=options,
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                    }
                ),
            ),
            errors=errors,
        )
