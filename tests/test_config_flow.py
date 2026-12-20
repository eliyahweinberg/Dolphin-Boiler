"""Tests for the Dolphin integration config flow."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin_boiler.API.dolphin_native import (
    ENDPOINT_LOGIN,
    DolphinNative,
)
from custom_components.dolphin_boiler.API.models import (
    Device,
    FixedTemperatureTimer,
    Timer,
    User,
)
from custom_components.dolphin_boiler.API.timer_api import (
    FixedTimerApi,
    RegularTimerApi,
)
from custom_components.dolphin_boiler.config_flow import (
    ConfigFlow,
    DolphinOptionsFlow,
    get_schedule_label_name,
    is_native_api_enabled,
    is_schedule_label_enabled,
)
from custom_components.dolphin_boiler.const import (
    ATTR_BEGIN_TIME,
    ATTR_DAYS,
    ATTR_DEVICE_NAME,
    ATTR_END_TIME,
    ATTR_IS_ONCE,
    ATTR_LABEL,
    ATTR_PREHEAT_FOR_START_TIME,
    ATTR_QUANTITY,
    ATTR_SCHEDULE_ID,
    ATTR_TARGET_TIME_ONLY,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_TRIGGER_THRESHOLD,
    CONF_ENABLE_NATIVE_API,
    CONF_ENABLE_SCHEDULE_LABEL,
    CONF_PASSWORD,
    CONF_SCHEDULE_LABEL_NAME,
    CONF_USERNAME,
    DOMAIN,
    FIXED_SCHEDULE_UNIQUE_ID_MARKER,
    FIXED_TEMP_SCHEDULE_MODE_SUFFIX,
    SCHEDULE_LABEL_NAME,
    SCHEDULE_UNIQUE_ID_MARKER,
)
from custom_components.dolphin_boiler.coordinator import UpdateCoordinator
from custom_components.dolphin_boiler.schedules.fixed import FIXED_SCHEDULE
from custom_components.dolphin_boiler.schedules.formatting import (
    add_one_minute,
    is_one_minute_window,
)
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    DEVICE_ID_PRIMARY,
    DEVICE_ID_SECONDARY,
    DEVICE_NICKNAME_PRIMARY,
    DEVICE_NICKNAME_SECONDARY,
    HTML_ERROR_BODY,
    TEST_PASSWORD,
    TEST_USERNAME,
)


def _schema_defaults(schema: Any) -> dict[Any, Any]:
    """Extract default values from a voluptuous schema."""
    assert schema is not None
    return {
        key.schema: key.default() if callable(key.default) else key.default
        for key in schema.schema
    }


def _assert_password_selector(schema: Any) -> None:
    """Assert CONF_PASSWORD uses a password TextSelector."""
    assert schema is not None
    for key, validator in schema.schema.items():
        if key.schema == CONF_PASSWORD:
            assert isinstance(validator, TextSelector)
            assert validator.config["type"] == TextSelectorType.PASSWORD
            return
    raise AssertionError(f"{CONF_PASSWORD} not found in schema")


def _native_login_ok(token: str = "native-session-token") -> tuple[int, str]:
    """Return a successful /API/login.php response tuple."""
    return (200, json.dumps({"sessionToken": token}))


def _native_login_failed() -> tuple[int, str]:
    """Return a failed /API/login.php response tuple."""
    return (200, json.dumps({"Error": "Invalid authentication"}))


class TestConfigFlow:
    """Tests for ConfigFlow user step, validation, and deduplication."""

    async def test_user_form_initial_defaults_are_empty(
        self, hass: HomeAssistant
    ) -> None:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "user"
        assert result.get("errors") == {}

        schema = result.get("data_schema")
        assert schema is not None
        assert _schema_defaults(schema) == {
            CONF_USERNAME: vol.UNDEFINED,
            CONF_PASSWORD: vol.UNDEFINED,
            CONF_ENABLE_NATIVE_API: False,
        }

    async def test_user_form_uses_password_selector(
        self, hass: HomeAssistant
    ) -> None:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "user"
        schema = result.get("data_schema")
        assert schema is not None
        _assert_password_selector(schema)

    async def test_user_flow_success_creates_entry_with_trimmed_username(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        mixed_username = "User@Example.com"
        fake_dolphin_cloud.valid_credentials[mixed_username] = TEST_PASSWORD

        with patch.object(
            DolphinNative,
            "login",
            new=AsyncMock(return_value=True),
        ) as mock_native_login:
            init_result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(
                init_result["flow_id"],
                user_input={
                    CONF_USERNAME: f"  {mixed_username}  ",
                    CONF_PASSWORD: TEST_PASSWORD,
                },
            )
            await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("title") == mixed_username
        assert result.get("data") == {
            CONF_USERNAME: mixed_username,
            CONF_PASSWORD: TEST_PASSWORD,
        }
        assert result.get("options") == {CONF_ENABLE_NATIVE_API: False}
        entry = result.get("result")
        assert entry is not None
        assert entry.unique_id == mixed_username.lower()
        assert is_native_api_enabled(entry) is False
        mock_setup_entry.assert_awaited_once()
        mock_native_login.assert_not_awaited()

        calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])
        assert len(calls) == 1
        assert calls[0].data == {
            "email": mixed_username,
            "password": TEST_PASSWORD,
        }
        assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []

    async def test_user_flow_invalid_credentials_shows_auth_error_and_recovers(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        failed_result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: "wrong-password",
            },
        )

        assert failed_result.get("type") is FlowResultType.FORM
        assert failed_result.get("step_id") == "user"
        assert failed_result.get("errors") == {"base": "auth"}
        failed_schema = failed_result.get("data_schema")
        assert failed_schema is not None
        assert _schema_defaults(failed_schema) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
            CONF_ENABLE_NATIVE_API: False,
        }

        # Retry with valid password on the same flow
        recovered_result = await hass.config_entries.flow.async_configure(
            failed_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )
        await hass.async_block_till_done()

        assert recovered_result.get("type") is FlowResultType.CREATE_ENTRY
        assert recovered_result.get("title") == TEST_USERNAME
        assert recovered_result.get("options") == {CONF_ENABLE_NATIVE_API: False}

    @pytest.mark.parametrize(
        "override",
        [
            (200, HTML_ERROR_BODY),
            (500, "Internal Server Error"),
            TimeoutError("request timed out"),
            aiohttp.ClientConnectionError("network unreachable"),
        ],
    )
    async def test_user_flow_cloud_errors_show_cannot_connect(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        override: object,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_api_key"],
            override,  # type: ignore[arg-type]
        )

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "user"
        assert result.get("errors") == {"base": "cannot_connect"}

    @pytest.mark.parametrize(
        ("username", "password"),
        [
            ("", TEST_PASSWORD),
            ("   ", TEST_PASSWORD),
            (TEST_USERNAME, ""),
        ],
    )
    async def test_user_flow_empty_credentials_show_auth_error_without_http(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        username: str,
        password: str,
    ) -> None:
        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
            },
        )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "user"
        assert result.get("errors") == {"base": "auth"}
        assert fake_dolphin_cloud.calls == []

    async def test_user_flow_get_devices_failure_shows_cannot_connect(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        fake_dolphin_cloud.set_error(
            API_ENDPOINTS["get_devices"],
            (500, "Internal Server Error"),
        )

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "user"
        assert result.get("errors") == {"base": "cannot_connect"}

    @pytest.mark.parametrize(
        "duplicate_username",
        [
            TEST_USERNAME,
            TEST_USERNAME.upper(),
            f"  {TEST_USERNAME.upper()}  ",
        ],
    )
    async def test_user_flow_aborts_when_already_configured_case_insensitive(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        duplicate_username: str,
    ) -> None:
        mock_config_entry.add_to_hass(hass)

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: duplicate_username,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "already_configured"
        assert fake_dolphin_cloud.calls == []

    async def test_test_credentials_uses_ha_shared_session(
        self,
        hass: HomeAssistant,
        mock_dolphin: MagicMock,
        mock_setup_entry: AsyncMock,
    ) -> None:
        shared_session = async_get_clientsession(hass)
        with patch(
            "custom_components.dolphin_boiler.config_flow.Dolphin",
            return_value=mock_dolphin,
        ) as mock_dolphin_cls:
            init_result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(
                init_result["flow_id"],
                user_input={
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: TEST_PASSWORD,
                },
            )
            await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        mock_dolphin_cls.assert_called_once_with(shared_session)
        assert not shared_session.closed

    async def test_user_flow_with_native_api_enabled_success(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        step1_result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: f"  {TEST_USERNAME}  ",
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
        )
        assert step1_result.get("type") is FlowResultType.FORM
        assert step1_result.get("step_id") == "schedule_label_option"
        assert step1_result.get("data_schema") is not None
        assert _schema_defaults(step1_result.get("data_schema")) == {
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

        result = await hass.config_entries.flow.async_configure(
            step1_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: False},
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("title") == TEST_USERNAME
        assert result.get("data") == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
        }
        assert result.get("options") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        entry = result.get("result")
        assert entry is not None
        assert is_native_api_enabled(entry) is True
        assert is_schedule_label_enabled(entry) is False
        mock_setup_entry.assert_awaited_once()

        login_calls = fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)
        assert len(login_calls) == 1
        assert login_calls[0].data is not None
        assert login_calls[0].data["email"] == TEST_USERNAME
        assert login_calls[0].data["password"] == TEST_PASSWORD

    async def test_user_flow_native_auth_failure_shows_error_and_recovers(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        failed_result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
        )

        assert failed_result.get("type") is FlowResultType.FORM
        assert failed_result.get("step_id") == "user"
        assert failed_result.get("errors") == {"base": "native_auth"}
        failed_schema = failed_result.get("data_schema")
        assert failed_schema is not None
        assert _schema_defaults(failed_schema) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
            CONF_ENABLE_NATIVE_API: True,
        }

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        option_result = await hass.config_entries.flow.async_configure(
            failed_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
        )
        assert option_result.get("type") is FlowResultType.FORM
        assert option_result.get("step_id") == "schedule_label_option"
        assert option_result.get("data_schema") is not None
        assert _schema_defaults(option_result.get("data_schema")) == {
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

        recovered_result = await hass.config_entries.flow.async_configure(
            option_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: False},
        )
        await hass.async_block_till_done()

        assert recovered_result.get("type") is FlowResultType.CREATE_ENTRY
        assert recovered_result.get("options") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

    async def test_user_flow_ha_auth_failure_skips_native_login(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        with patch.object(
            DolphinNative,
            "login",
            new=AsyncMock(return_value=True),
        ) as mock_native_login:
            init_result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(
                init_result["flow_id"],
                user_input={
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: "wrong-password",
                    CONF_ENABLE_NATIVE_API: True,
                },
            )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "user"
        assert result.get("errors") == {"base": "auth"}
        schema = result.get("data_schema")
        assert schema is not None
        assert _schema_defaults(schema)[CONF_ENABLE_NATIVE_API] is True
        assert _schema_defaults(schema)[CONF_PASSWORD] is vol.UNDEFINED
        mock_native_login.assert_not_awaited()
        assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []

    @pytest.mark.parametrize(
        ("submitted_name", "expected_name"),
        [
            (SCHEDULE_LABEL_NAME, SCHEDULE_LABEL_NAME),
            ("  Boiler Timers  ", "Boiler Timers"),
        ],
    )
    async def test_user_flow_with_schedule_label_enabled(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
        submitted_name: str,
        expected_name: str,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        option_result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
        )
        assert option_result.get("type") is FlowResultType.FORM
        assert option_result.get("step_id") == "schedule_label_option"

        label_form = await hass.config_entries.flow.async_configure(
            option_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: True},
        )
        assert label_form.get("type") is FlowResultType.FORM
        assert label_form.get("step_id") == "schedule_label"
        assert label_form.get("errors") == {}
        assert label_form.get("data_schema") is not None
        assert _schema_defaults(label_form.get("data_schema")) == {
            CONF_SCHEDULE_LABEL_NAME: SCHEDULE_LABEL_NAME,
        }

        result = await hass.config_entries.flow.async_configure(
            label_form["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: submitted_name},
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("options") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: expected_name,
        }
        entry = result.get("result")
        assert entry is not None
        assert is_schedule_label_enabled(entry) is True
        assert get_schedule_label_name(entry) == expected_name

    async def test_user_flow_blank_schedule_label_shows_error_and_recovers(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        option_result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
        )
        label_form = await hass.config_entries.flow.async_configure(
            option_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: True},
        )
        failed = await hass.config_entries.flow.async_configure(
            label_form["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "   "},
        )

        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("step_id") == "schedule_label"
        assert failed.get("errors") == {
            CONF_SCHEDULE_LABEL_NAME: "schedule_label_required",
        }
        assert failed.get("data_schema") is not None
        assert _schema_defaults(failed.get("data_schema")) == {
            CONF_SCHEDULE_LABEL_NAME: "   ",
        }

        recovered = await hass.config_entries.flow.async_configure(
            failed["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "Recovered Label"},
        )
        await hass.async_block_till_done()

        assert recovered.get("type") is FlowResultType.CREATE_ENTRY
        assert recovered.get("options") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: "Recovered Label",
        }

    @pytest.mark.parametrize("enable_schedule_label", [False, True])
    async def test_user_flow_clears_pending_credentials_after_entry_creation(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        enable_schedule_label: bool,
    ) -> None:
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        flow = ConfigFlow()
        flow.hass = hass
        flow.context = {"source": config_entries.SOURCE_USER}

        option_result = await flow.async_step_user(
            {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            }
        )
        assert option_result.get("type") is FlowResultType.FORM
        assert option_result.get("step_id") == "schedule_label_option"
        assert flow._pending_username == TEST_USERNAME
        assert flow._pending_password == TEST_PASSWORD

        next_result = await flow.async_step_schedule_label_option(
            {CONF_ENABLE_SCHEDULE_LABEL: enable_schedule_label}
        )
        if enable_schedule_label:
            assert next_result.get("type") is FlowResultType.FORM
            assert next_result.get("step_id") == "schedule_label"
            final_result = await flow.async_step_schedule_label(
                {CONF_SCHEDULE_LABEL_NAME: "Boiler Schedules"}
            )
        else:
            final_result = next_result

        assert final_result.get("type") is FlowResultType.CREATE_ENTRY
        assert final_result.get("data") == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
        }
        assert flow._pending_username == ""
        assert flow._pending_password == ""


@pytest.mark.parametrize(
    ("data", "options", "expected"),
    [
        ({CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD}, {}, False),
        (
            {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
            {},
            True,
        ),
        (
            {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
            {CONF_ENABLE_NATIVE_API: False},
            False,
        ),
        (
            {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: False,
            },
            {CONF_ENABLE_NATIVE_API: True},
            True,
        ),
    ],
)
def test_is_native_api_enabled(
    data: dict[str, Any],
    options: dict[str, Any],
    expected: bool,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data=data,
        options=options,
    )
    assert is_native_api_enabled(entry) is expected


@pytest.mark.parametrize(
    ("data", "options", "expected"),
    [
        (
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_ENABLE_NATIVE_API: False, CONF_ENABLE_SCHEDULE_LABEL: True},
            False,
        ),
        (
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_ENABLE_NATIVE_API: True},
            False,
        ),
        (
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_ENABLE_NATIVE_API: True, CONF_ENABLE_SCHEDULE_LABEL: False},
            False,
        ),
        (
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_ENABLE_NATIVE_API: True, CONF_ENABLE_SCHEDULE_LABEL: True},
            True,
        ),
        (
            {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
                CONF_ENABLE_NATIVE_API: True,
            },
            {CONF_ENABLE_SCHEDULE_LABEL: True},
            True,
        ),
    ],
)
def test_is_schedule_label_enabled(
    data: dict[str, Any],
    options: dict[str, Any],
    expected: bool,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data=data,
        options=options,
    )
    assert is_schedule_label_enabled(entry) is expected


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, SCHEDULE_LABEL_NAME),
        ({CONF_SCHEDULE_LABEL_NAME: None}, SCHEDULE_LABEL_NAME),
        ({CONF_SCHEDULE_LABEL_NAME: 123}, SCHEDULE_LABEL_NAME),
        ({CONF_SCHEDULE_LABEL_NAME: ""}, SCHEDULE_LABEL_NAME),
        ({CONF_SCHEDULE_LABEL_NAME: "   "}, SCHEDULE_LABEL_NAME),
        ({CONF_SCHEDULE_LABEL_NAME: "  My Timers  "}, "My Timers"),
    ],
)
def test_get_schedule_label_name(
    options: dict[str, Any],
    expected: str,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options=options,
    )
    assert get_schedule_label_name(entry) == expected


class TestOptionsFlow:
    """Tests for DolphinOptionsFlow."""

    @pytest.mark.parametrize("initial_enabled", [False, True])
    async def test_options_flow_initial_default_matches_entry(
        self,
        hass: HomeAssistant,
        initial_enabled: bool,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: initial_enabled},
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "settings"
        assert result.get("errors") == {}
        schema = result.get("data_schema")
        assert schema is not None
        expected_defaults: dict[Any, Any] = {CONF_ENABLE_NATIVE_API: initial_enabled}
        if initial_enabled:
            expected_defaults[CONF_ENABLE_SCHEDULE_LABEL] = False
        assert _schema_defaults(schema) == expected_defaults

    async def test_options_flow_enable_native_api_success(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        mock_config_entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        shared_session = async_get_clientsession(hass)

        init_result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        option_result = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={CONF_ENABLE_NATIVE_API: True},
        )
        assert option_result.get("type") is FlowResultType.FORM
        assert option_result.get("step_id") == "schedule_label_option"
        assert option_result.get("data_schema") is not None
        assert _schema_defaults(option_result.get("data_schema")) == {
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

        result = await hass.config_entries.options.async_configure(
            option_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: False},
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert mock_config_entry.options == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert is_native_api_enabled(mock_config_entry) is True
        assert is_schedule_label_enabled(mock_config_entry) is False
        assert not shared_session.closed
        mock_setup_entry.assert_awaited_once()

        login_calls = fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)
        assert len(login_calls) == 1
        assert login_calls[0].data is not None
        assert login_calls[0].data["email"] == TEST_USERNAME
        assert login_calls[0].data["password"] == TEST_PASSWORD

    async def test_options_flow_enable_native_api_failure_and_recovery(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mock_config_entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())

        init_result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        failed_result = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={CONF_ENABLE_NATIVE_API: True},
        )

        assert failed_result.get("type") is FlowResultType.FORM
        assert failed_result.get("step_id") == "settings"
        assert failed_result.get("errors") == {"base": "native_auth"}
        failed_schema = failed_result.get("data_schema")
        assert failed_schema is not None
        assert _schema_defaults(failed_schema) == {CONF_ENABLE_NATIVE_API: True}
        assert is_native_api_enabled(mock_config_entry) is False

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        option_result = await hass.config_entries.options.async_configure(
            failed_result["flow_id"],
            user_input={CONF_ENABLE_NATIVE_API: True},
        )
        assert option_result.get("type") is FlowResultType.FORM
        assert option_result.get("step_id") == "schedule_label_option"

        recovered_result = await hass.config_entries.options.async_configure(
            option_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: False},
        )
        await hass.async_block_till_done()

        assert recovered_result.get("type") is FlowResultType.CREATE_ENTRY
        assert recovered_result.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert mock_config_entry.options == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

    async def test_options_flow_disable_native_api_skips_login(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
        )
        entry.add_to_hass(hass)

        with patch.object(
            DolphinNative,
            "login",
            new=AsyncMock(return_value=True),
        ) as mock_native_login:
            init_result = await hass.config_entries.options.async_init(entry.entry_id)
            result = await hass.config_entries.options.async_configure(
                init_result["flow_id"],
                user_input={CONF_ENABLE_NATIVE_API: False},
            )
            await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("data") == {
            CONF_ENABLE_NATIVE_API: False,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert entry.options == {
            CONF_ENABLE_NATIVE_API: False,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert is_native_api_enabled(entry) is False
        mock_native_login.assert_not_awaited()
        mock_setup_entry.assert_awaited_once()
        assert fake_dolphin_cloud.calls == []

    @pytest.mark.parametrize(
        "entry_data",
        [
            {},
            {CONF_USERNAME: TEST_USERNAME},
            {CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: "", CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: "   ", CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: ""},
            {CONF_USERNAME: 123, CONF_PASSWORD: TEST_PASSWORD},
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: None},
        ],
    )
    async def test_options_flow_missing_credentials_shows_native_auth(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        entry_data: dict[str, Any],
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data=entry_data,
        )
        entry.add_to_hass(hass)

        with patch.object(
            DolphinNative,
            "login",
            new=AsyncMock(return_value=True),
        ) as mock_native_login:
            init_result = await hass.config_entries.options.async_init(entry.entry_id)
            result = await hass.config_entries.options.async_configure(
                init_result["flow_id"],
                user_input={CONF_ENABLE_NATIVE_API: True},
            )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "settings"
        assert result.get("errors") == {"base": "native_auth"}
        mock_native_login.assert_not_awaited()
        assert fake_dolphin_cloud.calls == []

    async def test_options_flow_enable_native_and_schedule_label_with_default(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mock_config_entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        option_result = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={CONF_ENABLE_NATIVE_API: True},
        )
        assert option_result.get("type") is FlowResultType.FORM
        assert option_result.get("step_id") == "schedule_label_option"
        assert option_result.get("data_schema") is not None
        assert _schema_defaults(option_result.get("data_schema")) == {
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

        label_form = await hass.config_entries.options.async_configure(
            option_result["flow_id"],
            user_input={CONF_ENABLE_SCHEDULE_LABEL: True},
        )
        assert label_form.get("type") is FlowResultType.FORM
        assert label_form.get("step_id") == "schedule_label"
        assert label_form.get("data_schema") is not None
        assert _schema_defaults(label_form.get("data_schema")) == {
            CONF_SCHEDULE_LABEL_NAME: SCHEDULE_LABEL_NAME,
        }

        result = await hass.config_entries.options.async_configure(
            label_form["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: SCHEDULE_LABEL_NAME},
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: SCHEDULE_LABEL_NAME,
        }
        assert mock_config_entry.options == result.get("data")

    async def test_options_flow_native_on_enable_schedule_label_custom(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        assert init_result.get("type") is FlowResultType.FORM
        assert init_result.get("step_id") == "settings"
        assert init_result.get("data_schema") is not None
        assert _schema_defaults(init_result.get("data_schema")) == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

        label_form = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: True,
            },
        )
        assert label_form.get("type") is FlowResultType.FORM
        assert label_form.get("step_id") == "schedule_label"
        assert label_form.get("data_schema") is not None
        assert _schema_defaults(label_form.get("data_schema")) == {
            CONF_SCHEDULE_LABEL_NAME: SCHEDULE_LABEL_NAME,
        }

        result = await hass.config_entries.options.async_configure(
            label_form["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "  Custom Schedules  "},
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: "Custom Schedules",
        }
        assert entry.options == result.get("data")

    async def test_options_flow_rename_schedule_label_removes_old_label_from_timers(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        entity_registry: er.EntityRegistry,
        label_registry: lr.LabelRegistry,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: True,
                CONF_SCHEDULE_LABEL_NAME: "Old Label",
            },
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        old_label = label_registry.async_create("Old Label")
        user_label = label_registry.async_create("User Keep")

        regular_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001{SCHEDULE_UNIQUE_ID_MARKER}101",
            config_entry=entry,
        )
        fixed_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201",
            config_entry=entry,
        )
        mode_switch = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}",
            config_entry=entry,
        )
        drop_switch = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001_drop1",
            config_entry=entry,
        )
        for entity in (regular_timer, fixed_timer):
            entity_registry.async_update_entity(
                entity.entity_id,
                labels={old_label.label_id, user_label.label_id},
            )
        for entity in (mode_switch, drop_switch):
            entity_registry.async_update_entity(
                entity.entity_id,
                labels={old_label.label_id},
            )

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        assert init_result.get("data_schema") is not None
        assert _schema_defaults(init_result.get("data_schema")) == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
        }

        label_form = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: True,
            },
        )
        assert label_form.get("type") is FlowResultType.FORM
        assert label_form.get("step_id") == "schedule_label"
        assert label_form.get("data_schema") is not None
        assert _schema_defaults(label_form.get("data_schema")) == {
            CONF_SCHEDULE_LABEL_NAME: "Old Label",
        }

        result = await hass.config_entries.options.async_configure(
            label_form["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "  New Label  "},
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: "New Label",
        }
        for entity_id, expected_labels in (
            (regular_timer.entity_id, {user_label.label_id}),
            (fixed_timer.entity_id, {user_label.label_id}),
            (mode_switch.entity_id, {old_label.label_id}),
            (drop_switch.entity_id, {old_label.label_id}),
        ):
            reg_entry = entity_registry.async_get(entity_id)
            assert reg_entry is not None
            assert reg_entry.labels == expected_labels
        assert label_registry.async_get_label_by_name("Old Label") is not None

    async def test_options_flow_disable_schedule_label_cleans_timers_only(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        entity_registry: er.EntityRegistry,
        label_registry: lr.LabelRegistry,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: True,
                CONF_SCHEDULE_LABEL_NAME: "Boiler Timers",
            },
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        sched_label = label_registry.async_create("Boiler Timers")
        user_label = label_registry.async_create("User Keep")

        regular_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001{SCHEDULE_UNIQUE_ID_MARKER}101",
            config_entry=entry,
        )
        fixed_timer = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001{FIXED_SCHEDULE_UNIQUE_ID_MARKER}201",
            config_entry=entry,
        )
        mode_switch = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001{FIXED_TEMP_SCHEDULE_MODE_SUFFIX}",
            config_entry=entry,
        )
        drop_switch = entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            f"{Platform.SWITCH}.dev_001_drop1",
            config_entry=entry,
        )
        for entity in (regular_timer, fixed_timer):
            entity_registry.async_update_entity(
                entity.entity_id,
                labels={sched_label.label_id, user_label.label_id},
            )
        for entity in (mode_switch, drop_switch):
            entity_registry.async_update_entity(
                entity.entity_id,
                labels={sched_label.label_id},
            )

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: False,
            },
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.CREATE_ENTRY
        assert result.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert entry.options == result.get("data")
        for entity_id, expected_labels in (
            (regular_timer.entity_id, {user_label.label_id}),
            (fixed_timer.entity_id, {user_label.label_id}),
            (mode_switch.entity_id, {sched_label.label_id}),
            (drop_switch.entity_id, {sched_label.label_id}),
        ):
            reg_entry = entity_registry.async_get(entity_id)
            assert reg_entry is not None
            assert reg_entry.labels == expected_labels
        assert label_registry.async_get_label_by_name("Boiler Timers") is not None

    async def test_options_flow_blank_schedule_label_error_and_recovery(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        label_form = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: True,
            },
        )
        failed = await hass.config_entries.options.async_configure(
            label_form["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "   "},
        )

        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("step_id") == "schedule_label"
        assert failed.get("errors") == {
            CONF_SCHEDULE_LABEL_NAME: "schedule_label_required",
        }
        assert failed.get("data_schema") is not None
        assert _schema_defaults(failed.get("data_schema")) == {
            CONF_SCHEDULE_LABEL_NAME: "   ",
        }

        recovered = await hass.config_entries.options.async_configure(
            failed["flow_id"],
            user_input={CONF_SCHEDULE_LABEL_NAME: "Recovered Label"},
        )
        await hass.async_block_till_done()

        assert recovered.get("type") is FlowResultType.CREATE_ENTRY
        assert recovered.get("data") == {
            CONF_ENABLE_NATIVE_API: True,
            CONF_ENABLE_SCHEDULE_LABEL: True,
            CONF_SCHEDULE_LABEL_NAME: "Recovered Label",
        }

    @pytest.mark.parametrize(
        ("initial_label", "submitted_label"),
        [
            (False, True),
            (True, False),
        ],
    )
    async def test_options_flow_label_toggle_skips_native_login(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        initial_label: bool,
        submitted_label: bool,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: initial_label,
            },
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())
        fake_dolphin_cloud.clear_calls()

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        with patch.object(
            hass.config_entries, "async_reload", new_callable=AsyncMock
        ):
            result = await hass.config_entries.options.async_configure(
                init_result["flow_id"],
                user_input={
                    CONF_ENABLE_NATIVE_API: True,
                    CONF_ENABLE_SCHEDULE_LABEL: submitted_label,
                },
            )

        assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []
        if submitted_label:
            assert result.get("type") is FlowResultType.FORM
            assert result.get("step_id") == "schedule_label"
        else:
            assert result.get("type") is FlowResultType.CREATE_ENTRY
            assert result.get("data") == {
                CONF_ENABLE_NATIVE_API: True,
                CONF_ENABLE_SCHEDULE_LABEL: False,
            }

    async def test_options_flow_native_connection_error_shows_cannot_connect(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: False},
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, (500, HTML_ERROR_BODY))

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={CONF_ENABLE_NATIVE_API: True},
        )
        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "settings"
        assert result.get("errors") == {"base": "cannot_connect"}

    async def test_options_flow_add_allows_online_sibling_when_one_boiler_offline(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        entry, coordinator, _native = _setup_loaded_entry(
            hass,
            devices={
                DEVICE_ID_PRIMARY: (DEVICE_NICKNAME_PRIMARY, {}),
                DEVICE_ID_SECONDARY: (DEVICE_NICKNAME_SECONDARY, {}),
            },
        )
        coordinator.settings_synced.discard(DEVICE_ID_SECONDARY)
        coordinator.data[DEVICE_ID_SECONDARY].online = False

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        assert add_form.get("type") is FlowResultType.FORM
        assert add_form.get("step_id") == "add_schedule"

    async def test_options_flow_native_auth_error_aborts_reauth_required(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        from homeassistant.config_entries import SOURCE_REAUTH

        from custom_components.dolphin_boiler.API.dolphin_native import (
            DolphinNativeAuthError,
        )

        entry, _coordinator, native = _setup_loaded_entry(
            hass,
            devices={DEVICE_ID_PRIMARY: (DEVICE_NICKNAME_PRIMARY, {})},
        )
        assert native is not None
        native.timers.set = AsyncMock(side_effect=DolphinNativeAuthError("expired"))

        init_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            init_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        aborted = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_TIME: "07:30",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 40,
            },
        )
        assert aborted.get("type") is FlowResultType.ABORT
        assert aborted.get("reason") == "reauth_required"
        await hass.async_block_till_done()
        assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1

    async def test_reconfigure_account_switch_cleans_old_device_links(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        from homeassistant.helpers import device_registry as dr

        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        )
        entry.add_to_hass(hass)
        dev_reg = dr.async_get(hass)
        old_device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, "OLD_BOILER")},
            name="Old Boiler",
        )
        fake_dolphin_cloud.valid_credentials["other@example.com"] = "new-pass"

        flow = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            user_input={
                CONF_USERNAME: "other@example.com",
                CONF_PASSWORD: "new-pass",
            },
        )
        await hass.async_block_till_done()
        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "reconfigure_successful"
        updated = dev_reg.async_get(old_device.id)
        assert updated is None or entry.entry_id not in updated.config_entries


def _setup_loaded_entry(
    hass: HomeAssistant,
    *,
    native_enabled: bool = True,
    with_native_api: bool = True,
    devices: dict[str, tuple[str, dict[str, Timer]]] | None = None,
    shower_temperatures: dict[str, list[dict[str, Any]]] | None = None,
    fixed_modes: set[str] | None = None,
    fixed_timers: dict[str, dict[str, FixedTemperatureTimer]] | None = None,
) -> tuple[MockConfigEntry, UpdateCoordinator, AsyncMock | None]:
    """Create a MockConfigEntry with a loaded UpdateCoordinator on runtime_data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        unique_id=TEST_USERNAME.lower(),
        data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        options={CONF_ENABLE_NATIVE_API: native_enabled},
    )
    entry.add_to_hass(hass)

    device_specs = (
        {"DEV_001": ("Main Boiler", {})} if devices is None else devices
    )
    user = User()
    user.email = TEST_USERNAME
    user.device = [
        {"deviceName": dev_id, "nickname": nickname}
        for dev_id, (nickname, _) in device_specs.items()
    ]

    native_api: AsyncMock | None = None
    if with_native_api:
        native_api = AsyncMock(spec=DolphinNative)
        native_api.timers = AsyncMock(spec=RegularTimerApi)
        native_api.timers.set = AsyncMock(return_value=True)
        native_api.timers.edit = AsyncMock(return_value=True)
        native_api.timers.delete = AsyncMock(return_value=True)
        native_api.fixed_timers = AsyncMock(spec=FixedTimerApi)
        native_api.fixed_timers.set = AsyncMock(return_value=True)
        native_api.fixed_timers.edit = AsyncMock(return_value=True)
        native_api.fixed_timers.delete = AsyncMock(return_value=True)

    coordinator = UpdateCoordinator(
        hass,
        entry,
        MagicMock(),
        user,
        native_api=native_api,
    )
    coordinator.data = {}
    for dev_id, (_, timers) in device_specs.items():
        dev = Device()
        dev.timers = dict(timers)
        dev.is_fixed_temperature_enabled = bool(fixed_modes and dev_id in fixed_modes)
        if fixed_timers and dev_id in fixed_timers:
            dev.fixed_timers = dict(fixed_timers[dev_id])
        if shower_temperatures and dev_id in shower_temperatures:
            dev.showerTemperature = shower_temperatures[dev_id]
        coordinator.data[dev_id] = dev
    coordinator.settings_synced = set(coordinator.data.keys())
    coordinator._sync_shower_portion_tables(coordinator.data)
    coordinator.async_refresh = AsyncMock()  # type: ignore[method-assign]

    entry.runtime_data = coordinator
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry, coordinator, native_api


def _timer_select_options(schema: Any) -> list[dict[str, str]]:
    """Extract SelectSelector options for ATTR_SCHEDULE_ID from a schema."""
    assert schema is not None
    for key, validator in schema.schema.items():
        if key.schema == ATTR_SCHEDULE_ID:
            return list(validator.config["options"])
    raise AssertionError(f"{ATTR_SCHEDULE_ID} not found in schema")


def _refresh_mock(coordinator: UpdateCoordinator) -> AsyncMock:
    """Return the AsyncMock installed on coordinator.async_refresh."""
    assert isinstance(coordinator.async_refresh, AsyncMock)
    return coordinator.async_refresh


class TestOptionsFlowMenuAndTimers:
    """Tests for the menu-based DolphinOptionsFlow timer management."""

    async def test_menu_without_timers_omits_edit_and_delete(
        self, hass: HomeAssistant
    ) -> None:
        entry, _, _ = _setup_loaded_entry(hass)

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result.get("type") is FlowResultType.MENU
        assert result.get("step_id") == "init"
        assert result.get("menu_options") == ["settings", "add_schedule"]

    async def test_menu_with_timers_includes_edit_and_delete(
        self, hass: HomeAssistant
    ) -> None:
        timer = Timer(
            id="t1",
            is_active=True,
            time="07:30:00",
            days=["Sun", "Mon"],
            quantity=55,
            label="Morning",
        )
        entry, _, _ = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", {"t1": timer})},
        )

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result.get("type") is FlowResultType.MENU
        assert result.get("step_id") == "init"
        assert result.get("menu_options") == [
            "settings",
            "add_schedule",
            "edit_schedule",
            "delete_schedule",
        ]

    @pytest.mark.parametrize(
        ("native_enabled", "with_native_api", "devices"),
        [
            (False, True, {"DEV_001": ("Main", {})}),
            (True, False, {"DEV_001": ("Main", {})}),
            (True, True, {}),
        ],
    )
    async def test_init_jumps_to_settings_when_native_api_or_data_unavailable(
        self,
        hass: HomeAssistant,
        native_enabled: bool,
        with_native_api: bool,
        devices: dict[str, tuple[str, dict[str, Timer]]],
    ) -> None:
        entry, _, _ = _setup_loaded_entry(
            hass,
            native_enabled=native_enabled,
            with_native_api=with_native_api,
            devices=devices,
        )

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "settings"

    async def test_menu_to_settings_disable_native_api(
        self, hass: HomeAssistant
    ) -> None:
        entry, _, _ = _setup_loaded_entry(hass)

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        assert menu_result.get("type") is FlowResultType.MENU

        settings_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "settings"},
        )
        assert settings_form.get("type") is FlowResultType.FORM
        assert settings_form.get("step_id") == "settings"

        done = await hass.config_entries.options.async_configure(
            settings_form["flow_id"],
            user_input={CONF_ENABLE_NATIVE_API: False},
        )
        await hass.async_block_till_done()

        assert done.get("type") is FlowResultType.CREATE_ENTRY
        assert done.get("data") == {
            CONF_ENABLE_NATIVE_API: False,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }
        assert entry.options == {
            CONF_ENABLE_NATIVE_API: False,
            CONF_ENABLE_SCHEDULE_LABEL: False,
        }

    async def test_add_timer_single_device_auto_selected_and_success(
        self, hass: HomeAssistant
    ) -> None:
        entry, coordinator, native_api = _setup_loaded_entry(hass)
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )

        assert add_form.get("type") is FlowResultType.FORM
        assert add_form.get("step_id") == "add_schedule"
        schema = add_form.get("data_schema")
        assert schema is not None
        defaults = _schema_defaults(schema)
        assert ATTR_DEVICE_NAME not in defaults
        assert defaults == {
            ATTR_TIME: "07:00:00",
            ATTR_DAYS: [],
            ATTR_IS_ONCE: False,
            ATTR_QUANTITY: 55,
            ATTR_LABEL: "",
        }

        result = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_TIME: "06:30:00",
                ATTR_DAYS: ["Sun", "Tue"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 60,
            },
        )

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "schedule_added"
        native_api.timers.set.assert_awaited_once_with(
            "DEV_001", "06:30:00", ["Sun", "Tue"], False, 60, ""
        )
        _refresh_mock(coordinator).assert_awaited_once()

    async def test_add_timer_multi_device_selector(
        self, hass: HomeAssistant
    ) -> None:
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={
                "DEV_001": ("Main Boiler", {}),
                "DEV_002": ("Guest Boiler", {}),
            },
        )
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )

        schema = add_form.get("data_schema")
        assert schema is not None
        assert _schema_defaults(schema)[ATTR_DEVICE_NAME] == "DEV_001"

        result = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_DEVICE_NAME: "DEV_002",
                ATTR_TIME: "20:15:00",
                ATTR_DAYS: [],
                ATTR_IS_ONCE: True,
                ATTR_QUANTITY: 2,
            },
        )

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "schedule_added"
        native_api.timers.set.assert_awaited_once_with(
            "DEV_002", "20:15:00", [], True, 2, ""
        )
        _refresh_mock(coordinator).assert_awaited_once()

    @pytest.mark.parametrize(
        ("user_input", "expected_error"),
        [
            (
                {
                    ATTR_TIME: "07:30:00",
                    ATTR_DAYS: [],
                    ATTR_IS_ONCE: False,
                    ATTR_QUANTITY: 55,
                },
                "days_required",
            ),
            (
                {
                    ATTR_TIME: "7:30",
                    ATTR_DAYS: ["Sun"],
                    ATTR_IS_ONCE: False,
                    ATTR_QUANTITY: 55,
                },
                "invalid_time",
            ),
            (
                {
                    ATTR_TIME: "07:30:00",
                    ATTR_DAYS: ["Sun"],
                    ATTR_IS_ONCE: False,
                    ATTR_QUANTITY: 55.5,
                },
                "invalid_quantity",
            ),
        ],
    )
    async def test_add_timer_validation_errors(
        self,
        hass: HomeAssistant,
        user_input: dict[str, Any],
        expected_error: str,
    ) -> None:
        entry, coordinator, native_api = _setup_loaded_entry(hass)
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        result = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input=user_input,
        )

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "add_schedule"
        assert result.get("errors") == {"base": expected_error}
        native_api.timers.set.assert_not_awaited()
        _refresh_mock(coordinator).assert_not_awaited()

    async def test_add_timer_api_failure_preserves_input_and_recovers(
        self, hass: HomeAssistant
    ) -> None:
        entry, coordinator, native_api = _setup_loaded_entry(hass)
        assert native_api is not None
        native_api.timers.set.return_value = False

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        failed = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_TIME: "08:45:00",
                ATTR_DAYS: ["Mon", "Wed"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 50,
            },
        )

        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("step_id") == "add_schedule"
        assert failed.get("errors") == {"base": "schedule_action_failed"}
        failed_schema = failed.get("data_schema")
        assert failed_schema is not None
        assert _schema_defaults(failed_schema) == {
            ATTR_TIME: "08:45:00",
            ATTR_DAYS: ["Mon", "Wed"],
            ATTR_IS_ONCE: False,
            ATTR_QUANTITY: 50.0,
            ATTR_LABEL: "",
        }
        _refresh_mock(coordinator).assert_not_awaited()

        native_api.timers.set.return_value = True
        recovered = await hass.config_entries.options.async_configure(
            failed["flow_id"],
            user_input={
                ATTR_TIME: "08:45:00",
                ATTR_DAYS: ["Mon", "Wed"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 50,
            },
        )

        assert recovered.get("type") is FlowResultType.ABORT
        assert recovered.get("reason") == "schedule_added"
        _refresh_mock(coordinator).assert_awaited_once()

    async def test_edit_timer_prefills_normalizes_and_updates(
        self, hass: HomeAssistant
    ) -> None:
        timer_one = Timer(
            id="t1",
            is_active=True,
            time="7:30",
            days=["Sun", "InvalidDay", "Fri"],
            quantity=58,
            label="Morning",
        )
        timer_two = Timer(
            id="t2",
            is_active=False,
            time="19:00:00",
            days=[],
            quantity=2,
            label="",
        )
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={
                "AA:BB:CC": ("Main Boiler", {"t1": timer_one}),
                "DD:EE:FF": ("Guest Boiler", {"t2": timer_two}),
            },
        )
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        select_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )

        assert select_form.get("type") is FlowResultType.FORM
        assert select_form.get("step_id") == "edit_schedule"
        select_schema = select_form.get("data_schema")
        assert select_schema is not None
        options = _timer_select_options(select_schema)
        assert len(options) == 2
        assert "Main Boiler (AA:BB:CC):" in options[0]["label"]
        assert "07:30" in options[0]["label"]
        assert "Sun, Fri" in options[0]["label"]
        assert "58°" in options[0]["label"]
        assert " · Morning" in options[0]["label"]
        assert "Guest Boiler (DD:EE:FF):" in options[1]["label"]
        assert "Once" in options[1]["label"]
        assert "2 Showers" in options[1]["label"]
        assert not options[1]["label"].endswith(" · ")

        details_form = await hass.config_entries.options.async_configure(
            select_form["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )

        assert details_form.get("type") is FlowResultType.FORM
        assert details_form.get("step_id") == "edit_schedule_details"
        details_schema = details_form.get("data_schema")
        assert details_schema is not None
        assert _schema_defaults(details_schema) == {
            ATTR_TIME: "07:30:00",
            ATTR_DAYS: ["Sun", "Fri"],
            ATTR_IS_ONCE: False,
            ATTR_QUANTITY: 58,
            ATTR_LABEL: "Morning",
        }

        # Validation error on edit_schedule_details
        invalid_edit = await hass.config_entries.options.async_configure(
            details_form["flow_id"],
            user_input={
                ATTR_TIME: "07:30:00",
                ATTR_DAYS: [],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 58,
            },
        )
        assert invalid_edit.get("type") is FlowResultType.FORM
        assert invalid_edit.get("step_id") == "edit_schedule_details"
        assert invalid_edit.get("errors") == {"base": "days_required"}

        # API failure on edit_schedule_details preserves input
        native_api.timers.edit.return_value = False
        failed_edit = await hass.config_entries.options.async_configure(
            invalid_edit["flow_id"],
            user_input={
                ATTR_TIME: "09:15:00",
                ATTR_DAYS: ["Mon"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 62,
            },
        )
        assert failed_edit.get("type") is FlowResultType.FORM
        assert failed_edit.get("step_id") == "edit_schedule_details"
        assert failed_edit.get("errors") == {"base": "schedule_action_failed"}
        failed_schema = failed_edit.get("data_schema")
        assert failed_schema is not None
        assert _schema_defaults(failed_schema) == {
            ATTR_TIME: "09:15:00",
            ATTR_DAYS: ["Mon"],
            ATTR_IS_ONCE: False,
            ATTR_QUANTITY: 62.0,
            ATTR_LABEL: "Morning",
        }

        # Retry succeeds
        native_api.timers.edit.return_value = True
        updated = await hass.config_entries.options.async_configure(
            failed_edit["flow_id"],
            user_input={
                ATTR_TIME: "09:15:00",
                ATTR_DAYS: ["Mon"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 62,
            },
        )

        assert updated.get("type") is FlowResultType.ABORT
        assert updated.get("reason") == "schedule_updated"
        native_api.timers.edit.assert_awaited_with(
            "t1", "AA:BB:CC", "09:15:00", ["Mon"], False, 62, "Morning"
        )
        _refresh_mock(coordinator).assert_awaited_once()

    async def test_edit_timer_aborts_when_timer_disappears(
        self, hass: HomeAssistant
    ) -> None:
        timer = Timer(
            id="t1",
            is_active=True,
            time="07:00",
            days=["Sun"],
            quantity=55,
        )
        entry, coordinator, _ = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", {"t1": timer})},
        )

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        select_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        select_schema = select_form.get("data_schema")
        assert select_schema is not None
        timer_key = _timer_select_options(select_schema)[0]["value"]

        details_form = await hass.config_entries.options.async_configure(
            select_form["flow_id"],
            user_input={ATTR_SCHEDULE_ID: timer_key},
        )
        assert details_form.get("step_id") == "edit_schedule_details"

        # Simulate schedule deleted externally before submit
        coordinator.data["DEV_001"].timers.clear()

        result = await hass.config_entries.options.async_configure(
            details_form["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 55,
            },
        )

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "schedule_not_found"

    async def test_delete_timer_failure_recovery_and_success(
        self, hass: HomeAssistant
    ) -> None:
        timer = Timer(
            id="t99",
            is_active=True,
            time="06:00:00",
            days=["Sun", "Mon"],
            quantity=1,
        )
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", {"t99": timer})},
        )
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        delete_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "delete_schedule"},
        )
        assert delete_form.get("type") is FlowResultType.FORM
        assert delete_form.get("step_id") == "delete_schedule"
        delete_schema = delete_form.get("data_schema")
        assert delete_schema is not None
        options = _timer_select_options(delete_schema)
        assert "1 Shower" in options[0]["label"]
        assert "Main Boiler:" not in options[0]["label"]
        timer_key = options[0]["value"]

        native_api.timers.delete.return_value = False
        failed = await hass.config_entries.options.async_configure(
            delete_form["flow_id"],
            user_input={ATTR_SCHEDULE_ID: timer_key},
        )
        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("step_id") == "delete_schedule"
        assert failed.get("errors") == {"base": "schedule_action_failed"}
        _refresh_mock(coordinator).assert_not_awaited()

        native_api.timers.delete.return_value = True
        deleted = await hass.config_entries.options.async_configure(
            failed["flow_id"],
            user_input={ATTR_SCHEDULE_ID: timer_key},
        )
        assert deleted.get("type") is FlowResultType.ABORT
        assert deleted.get("reason") == "schedule_deleted"
        native_api.timers.delete.assert_awaited_with("t99")
        _refresh_mock(coordinator).assert_awaited_once()

    async def test_schedule_select_labels_match_configured_shower_temperatures(
        self, hass: HomeAssistant
    ) -> None:
        """Dropdown labels show degrees, showers (Nx), and compact 2-letter days."""
        timers = {
            "t1": Timer(
                id="t1",
                is_active=True,
                time="07:00:00",
                days=["Sun", "Mon", "Tue"],
                quantity=38,
            ),
            "t2": Timer(
                id="t2",
                is_active=True,
                time="08:00:00",
                days=["Mon", "Wed", "Fri"],
                quantity=3,
            ),
            "t3": Timer(
                id="t3",
                is_active=True,
                time="09:00:00",
                days=[],
                quantity=40,
            ),
        }
        shower_temps = [
            {"temp": 38},
            {"temp": 44},
            {"temp": 50},
            {"temp": 56},
            {"temp": 62},
            {"temp": 68},
        ]
        entry, _, _ = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", timers)},
            shower_temperatures={"DEV_001": shower_temps},
        )

        for step_id in ("edit_schedule", "delete_schedule"):
            menu_result = await hass.config_entries.options.async_init(entry.entry_id)
            form = await hass.config_entries.options.async_configure(
                menu_result["flow_id"],
                user_input={"next_step_id": step_id},
            )
            assert form.get("step_id") == step_id
            schema = form.get("data_schema")
            assert schema is not None
            labels = [opt["label"] for opt in _timer_select_options(schema)]
            assert labels == [
                "07:00 1 Shower Sun-Tue · 38°",
                "08:00 3 Showers Mon, Wed, Fri · 50°",
                "09:00 1.3 Showers Once · 40°",
            ]

    async def test_schedule_select_labels_convert_to_fahrenheit_when_configured(
        self, hass: HomeAssistant
    ) -> None:
        """Dropdown converts Celsius temperatures to Fahrenheit with ° symbol."""
        from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

        hass.config.units = US_CUSTOMARY_SYSTEM
        timers = {
            "t1": Timer(
                id="t1",
                is_active=True,
                time="07:00:00",
                days=["Mon", "Wed", "Fri"],
                quantity=44,
            ),
        }
        shower_temps = [
            {"temp": 38},
            {"temp": 44},
            {"temp": 50},
            {"temp": 56},
            {"temp": 62},
            {"temp": 68},
        ]
        entry, _, _ = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", timers)},
            shower_temperatures={"DEV_001": shower_temps},
        )

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        schema = form.get("data_schema")
        assert schema is not None
        labels = [opt["label"] for opt in _timer_select_options(schema)]
        # 44°C == 111.2°F -> 111°
        assert labels == ["07:00 2 Showers Mon, Wed, Fri · 111°"]

    async def test_schedule_select_labels_fallback_to_degrees_without_table(
        self, hass: HomeAssistant
    ) -> None:
        """Dropdown omits unavailable parts when the lookup table is missing."""
        timers = {
            "t1": Timer(
                id="t1",
                is_active=True,
                time="09:00:00",
                days=[],
                quantity=55,
            ),
            "t2": Timer(
                id="t2",
                is_active=True,
                time="08:00:00",
                days=["Mon", "Tue", "Wed", "Thu", "Fri"],
                quantity=2,
            ),
            "t3": Timer(
                id="t3",
                is_active=True,
                time="   ",
                days=["Invalid"],
                quantity=None,
            ),
        }
        entry, _, _ = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", timers)},
        )

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        schema = form.get("data_schema")
        assert schema is not None
        labels = [opt["label"] for opt in _timer_select_options(schema)]
        assert labels == [
            "09:00 Once · 55°",
            "08:00 2 Showers Mon-Fri",
            "--:--",
        ]

    async def test_timer_steps_abort_when_unavailable_or_empty(
        self, hass: HomeAssistant
    ) -> None:
        entry, coordinator, _ = _setup_loaded_entry(hass)

        flow = DolphinOptionsFlow()
        flow.hass = hass
        flow.handler = entry.entry_id
        with patch.object(
            DolphinOptionsFlow, "config_entry", new=entry, create=True
        ):
            edit_empty = await flow.async_step_edit_schedule()
            assert edit_empty.get("type") is FlowResultType.ABORT
            assert edit_empty.get("reason") == "no_schedules"

            delete_empty = await flow.async_step_delete_schedule()
            assert delete_empty.get("type") is FlowResultType.ABORT
            assert delete_empty.get("reason") == "no_schedules"

            coordinator.native_api = None
            add_unavail = await flow.async_step_add_schedule()
            assert add_unavail.get("type") is FlowResultType.ABORT
            assert add_unavail.get("reason") == "native_api_unavailable"

            # Direct bool quantity check
            coordinator.native_api = AsyncMock(spec=DolphinNative)
            bool_qty = await flow.async_step_add_schedule(
                {
                    ATTR_TIME: "07:00:00",
                    ATTR_DAYS: ["Sun"],
                    ATTR_IS_ONCE: False,
                    ATTR_QUANTITY: True,
                }
            )
            assert bool_qty.get("type") is FlowResultType.FORM
            assert bool_qty.get("errors") == {"base": "invalid_quantity"}

    async def test_add_fixed_schedule_single_device_target_only_and_overnight(
        self, hass: HomeAssistant
    ) -> None:
        """Single fixed-mode device routes add_schedule to add_fixed_schedule."""
        entry, coordinator, native_api = _setup_loaded_entry(
            hass, fixed_modes={"DEV_001"}
        )
        assert native_api is not None

        # 1. target_time_only=True without end_time wraps 23:59 -> 00:00
        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        assert add_form.get("type") is FlowResultType.FORM
        assert add_form.get("step_id") == "add_fixed_schedule"
        schema = add_form.get("data_schema")
        assert schema is not None
        defaults = _schema_defaults(schema)
        assert ATTR_DEVICE_NAME not in defaults
        assert defaults == {
            ATTR_BEGIN_TIME: "07:00:00",
            ATTR_END_TIME: vol.UNDEFINED,
            ATTR_TARGET_TIME_ONLY: False,
            ATTR_DAYS: [],
            ATTR_IS_ONCE: False,
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 0,
            ATTR_PREHEAT_FOR_START_TIME: True,
            ATTR_LABEL: "",
        }

        result = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "23:59:00",
                ATTR_TARGET_TIME_ONLY: True,
                ATTR_DAYS: [],
                ATTR_IS_ONCE: True,
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 4,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
        )
        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "schedule_added"
        native_api.fixed_timers.set.assert_awaited_once_with(
            "DEV_001", "23:59:00", "00:00", [], True, 55, 4, True, ""
        )
        _refresh_mock(coordinator).assert_awaited_once()

        # 2. Range schedule with overnight window (22:00 -> 06:00)
        native_api.fixed_timers.set.reset_mock()
        menu_2 = await hass.config_entries.options.async_init(entry.entry_id)
        add_form_2 = await hass.config_entries.options.async_configure(
            menu_2["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        result_2 = await hass.config_entries.options.async_configure(
            add_form_2["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "22:00:00",
                ATTR_END_TIME: "06:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Sun", "Thu"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 48,
                ATTR_TRIGGER_THRESHOLD: 2,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
        )
        assert result_2.get("type") is FlowResultType.ABORT
        assert result_2.get("reason") == "schedule_added"
        native_api.fixed_timers.set.assert_awaited_once_with(
            "DEV_001", "22:00:00", "06:00:00", ["Sun", "Thu"], False, 48, 2, False, ""
        )

    async def test_add_fixed_schedule_multi_device_all_fixed_shows_device_selector(
        self, hass: HomeAssistant
    ) -> None:
        """Multi-device all-fixed displays device selector on add_fixed_schedule."""
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={
                "DEV_001": ("Main Boiler", {}),
                "DEV_002": ("Guest Boiler", {}),
            },
            fixed_modes={"DEV_001", "DEV_002"},
        )
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        assert add_form.get("step_id") == "add_fixed_schedule"
        schema = add_form.get("data_schema")
        assert schema is not None
        assert _schema_defaults(schema)[ATTR_DEVICE_NAME] == "DEV_001"

        result = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_DEVICE_NAME: "DEV_002",
                ATTR_BEGIN_TIME: "07:00:00",
                ATTR_END_TIME: "09:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Mon"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 52,
                ATTR_TRIGGER_THRESHOLD: 5,
                ATTR_PREHEAT_FOR_START_TIME: True,
            },
        )
        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "schedule_added"
        native_api.fixed_timers.set.assert_awaited_once_with(
            "DEV_002", "07:00:00", "09:00:00", ["Mon"], False, 52, 5, True, ""
        )
        _refresh_mock(coordinator).assert_awaited_once()

    async def test_add_schedule_mixed_modes_routes_per_device_and_handles_aborts(
        self, hass: HomeAssistant
    ) -> None:
        """Mixed-mode devices select device first and route cleanly without loops."""
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={
                "DEV_REG": ("Regular Boiler", {}),
                "DEV_FIX": ("Fixed Boiler", {}),
            },
            fixed_modes={"DEV_FIX"},
        )
        assert native_api is not None

        # 1. Mixed mode selecting DEV_REG -> add_schedule without device selector
        menu_1 = await hass.config_entries.options.async_init(entry.entry_id)
        select_1 = await hass.config_entries.options.async_configure(
            menu_1["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        assert select_1.get("type") is FlowResultType.FORM
        assert select_1.get("step_id") == "select_schedule_device"

        reg_form = await hass.config_entries.options.async_configure(
            select_1["flow_id"],
            user_input={ATTR_DEVICE_NAME: "DEV_REG"},
        )
        assert reg_form.get("type") is FlowResultType.FORM
        assert reg_form.get("step_id") == "add_schedule"
        reg_schema = reg_form.get("data_schema")
        assert reg_schema is not None
        assert ATTR_DEVICE_NAME not in _schema_defaults(reg_schema)

        reg_done = await hass.config_entries.options.async_configure(
            reg_form["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 45,
            },
        )
        assert reg_done.get("type") is FlowResultType.ABORT
        assert reg_done.get("reason") == "schedule_added"
        native_api.timers.set.assert_awaited_once_with(
            "DEV_REG", "07:00:00", ["Sun"], False, 45, ""
        )

        # 2. Mixed mode selecting DEV_FIX -> add_fixed_schedule without device selector
        menu_2 = await hass.config_entries.options.async_init(entry.entry_id)
        select_2 = await hass.config_entries.options.async_configure(
            menu_2["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        fix_form = await hass.config_entries.options.async_configure(
            select_2["flow_id"],
            user_input={ATTR_DEVICE_NAME: "DEV_FIX"},
        )
        assert fix_form.get("type") is FlowResultType.FORM
        assert fix_form.get("step_id") == "add_fixed_schedule"
        fix_schema = fix_form.get("data_schema")
        assert fix_schema is not None
        assert ATTR_DEVICE_NAME not in _schema_defaults(fix_schema)

        # If device flips mode before submit, abort with schedule_mode_changed
        coordinator.data["DEV_FIX"].is_fixed_temperature_enabled = False
        cross_abort = await hass.config_entries.options.async_configure(
            fix_form["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "07:00:00",
                ATTR_END_TIME: "08:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: True,
            },
        )
        assert cross_abort.get("type") is FlowResultType.ABORT
        assert cross_abort.get("reason") == "schedule_mode_changed"

        # 3. Direct flow check for stale selected device & add_fixed_schedule fallback
        coordinator.data["DEV_FIX"].is_fixed_temperature_enabled = True
        flow = DolphinOptionsFlow()
        flow.hass = hass
        flow.handler = entry.entry_id
        with patch.object(
            DolphinOptionsFlow, "config_entry", new=entry, create=True
        ):
            flow._selected_add_device = "GONE_DEV"
            stale_abort = await flow.async_step_add_schedule()
            assert stale_abort.get("type") is FlowResultType.ABORT
            assert stale_abort.get("reason") == "native_api_unavailable"

            flow._selected_add_device = "DEV_REG"
            delegated = await flow.async_step_add_fixed_schedule()
            assert delegated.get("type") is FlowResultType.FORM
            assert delegated.get("step_id") == "add_schedule"

            flow._selected_add_device = None
            unknown_dev = await flow.async_step_select_schedule_device(
                {ATTR_DEVICE_NAME: "UNKNOWN_DEV"}
            )
            assert unknown_dev.get("type") is FlowResultType.ABORT
            assert unknown_dev.get("reason") == "native_api_unavailable"

    async def test_edit_fixed_schedule_prefill_validation_recovery_and_abort(
        self, hass: HomeAssistant
    ) -> None:
        """Edit fixed schedule pre-fills 1-min & range timers and validates."""
        one_min_timer = FixedTemperatureTimer(
            id="f1",
            is_active=True,
            begin_time="07:00",
            end_time="07:01",
            days=["Sun", "Mon"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=0,
            temperature=50,
            label="TargetOnly",
        )
        range_timer = FixedTemperatureTimer(
            id="f2",
            is_active=False,
            begin_time="22:00",
            end_time="06:00",
            days=["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
            is_once=True,
            is_target_on_start=False,
            trigger_threshold=6,
            temperature=58,
            label="Overnight",
        )
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", {})},
            fixed_modes={"DEV_001"},
            fixed_timers={"DEV_001": {"f1": one_min_timer, "f2": range_timer}},
        )
        assert native_api is not None

        # 1. 1-minute window pre-checks target_time_only=True and leaves end_time blank
        menu_1 = await hass.config_entries.options.async_init(entry.entry_id)
        select_1 = await hass.config_entries.options.async_configure(
            menu_1["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        assert select_1.get("step_id") == "edit_schedule"
        select_schema = select_1.get("data_schema")
        assert select_schema is not None
        options = _timer_select_options(select_schema)
        assert [opt["label"] for opt in options] == [
            "07:00 Sun, Mon · 50° · TargetOnly",
            "22:00-06:00 Once · 58° · Overnight",
        ]

        details_1 = await hass.config_entries.options.async_configure(
            select_1["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        assert details_1.get("type") is FlowResultType.FORM
        assert details_1.get("step_id") == "edit_fixed_schedule_details"
        details_1_schema = details_1.get("data_schema")
        assert details_1_schema is not None
        assert _schema_defaults(details_1_schema) == {
            ATTR_BEGIN_TIME: "07:00:00",
            ATTR_END_TIME: vol.UNDEFINED,
            ATTR_TARGET_TIME_ONLY: True,
            ATTR_DAYS: ["Sun", "Mon"],
            ATTR_IS_ONCE: False,
            ATTR_TEMPERATURE: 50,
            ATTR_TRIGGER_THRESHOLD: 0,
            ATTR_PREHEAT_FOR_START_TIME: True,
            ATTR_LABEL: "TargetOnly",
        }

        # Validation error matrix via async_configure (schema-valid inputs)
        configure_invalid_cases = [
            (
                {
                    ATTR_BEGIN_TIME: "07:00:00",
                    ATTR_TARGET_TIME_ONLY: False,
                    ATTR_DAYS: ["Sun"],
                    ATTR_IS_ONCE: False,
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                    ATTR_PREHEAT_FOR_START_TIME: True,
                },
                "end_time_required",
            ),
            (
                {
                    ATTR_BEGIN_TIME: "07:00:00",
                    ATTR_END_TIME: "07:00:00",
                    ATTR_TARGET_TIME_ONLY: False,
                    ATTR_DAYS: ["Sun"],
                    ATTR_IS_ONCE: False,
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                    ATTR_PREHEAT_FOR_START_TIME: True,
                },
                "same_begin_end_time",
            ),
            (
                {
                    ATTR_BEGIN_TIME: "07:00:00",
                    ATTR_END_TIME: "08:00:00",
                    ATTR_TARGET_TIME_ONLY: False,
                    ATTR_DAYS: [],
                    ATTR_IS_ONCE: False,
                    ATTR_TEMPERATURE: 50,
                    ATTR_TRIGGER_THRESHOLD: 4,
                    ATTR_PREHEAT_FOR_START_TIME: True,
                },
                "days_required",
            ),
        ]
        flow_id = details_1["flow_id"]
        for bad_input, expected_error in configure_invalid_cases:
            err_res = await hass.config_entries.options.async_configure(
                flow_id, user_input=bad_input
            )
            assert err_res.get("type") is FlowResultType.FORM
            assert err_res.get("step_id") == "edit_fixed_schedule_details"
            assert err_res.get("errors") == {"base": expected_error}
            flow_id = err_res["flow_id"]

        # Direct step calls for inputs rejected by HA frontend selectors
        direct_flow = DolphinOptionsFlow()
        direct_flow.hass = hass
        direct_flow.handler = entry.entry_id
        direct_flow._edit_device = "DEV_001"
        direct_flow._edit_timer_id = "f1"
        direct_flow._edit_schedule = FIXED_SCHEDULE
        with patch.object(
            DolphinOptionsFlow, "config_entry", new=entry, create=True
        ):
            for bad_input, expected_error in (
                (
                    {
                        ATTR_BEGIN_TIME: "bad",
                        ATTR_END_TIME: "08:00:00",
                        ATTR_TARGET_TIME_ONLY: False,
                        ATTR_DAYS: ["Sun"],
                        ATTR_IS_ONCE: False,
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                        ATTR_PREHEAT_FOR_START_TIME: True,
                    },
                    "invalid_begin_time",
                ),
                (
                    {
                        ATTR_BEGIN_TIME: "07:00:00",
                        ATTR_END_TIME: "bad",
                        ATTR_TARGET_TIME_ONLY: False,
                        ATTR_DAYS: ["Sun"],
                        ATTR_IS_ONCE: False,
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 4,
                        ATTR_PREHEAT_FOR_START_TIME: True,
                    },
                    "invalid_end_time",
                ),
                (
                    {
                        ATTR_BEGIN_TIME: "07:00:00",
                        ATTR_END_TIME: "08:00:00",
                        ATTR_TARGET_TIME_ONLY: False,
                        ATTR_DAYS: ["Sun"],
                        ATTR_IS_ONCE: False,
                        ATTR_TEMPERATURE: 19,
                        ATTR_TRIGGER_THRESHOLD: 4,
                        ATTR_PREHEAT_FOR_START_TIME: True,
                    },
                    "invalid_temperature",
                ),
                (
                    {
                        ATTR_BEGIN_TIME: "07:00:00",
                        ATTR_END_TIME: "08:00:00",
                        ATTR_TARGET_TIME_ONLY: False,
                        ATTR_DAYS: ["Sun"],
                        ATTR_IS_ONCE: False,
                        ATTR_TEMPERATURE: 50,
                        ATTR_TRIGGER_THRESHOLD: 21,
                        ATTR_PREHEAT_FOR_START_TIME: True,
                    },
                    "invalid_trigger_threshold",
                ),
            ):
                direct_res = await direct_flow.async_step_edit_fixed_schedule_details(
                    bad_input
                )
                assert direct_res.get("type") is FlowResultType.FORM
                assert direct_res.get("step_id") == "edit_fixed_schedule_details"
                assert direct_res.get("errors") == {"base": expected_error}

        # API failure recovery
        native_api.fixed_timers.edit.return_value = False
        failed = await hass.config_entries.options.async_configure(
            flow_id,
            user_input={
                ATTR_BEGIN_TIME: "08:00:00",
                ATTR_END_TIME: "09:30:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Tue"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 54,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
        )
        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("errors") == {"base": "schedule_action_failed"}

        native_api.fixed_timers.edit.return_value = True
        updated = await hass.config_entries.options.async_configure(
            failed["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "08:00:00",
                ATTR_END_TIME: "09:30:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Tue"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 54,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
        )
        assert updated.get("type") is FlowResultType.ABORT
        assert updated.get("reason") == "schedule_updated"
        native_api.fixed_timers.edit.assert_awaited_with(
            "f1",
            "DEV_001",
            "08:00:00",
            "09:30:00",
            ["Tue"],
            False,
            54,
            3,
            False,
            "TargetOnly",
            is_temperature_reduction="0",
            max_showers="0",
        )

        # 2. Range timer pre-fills end_time and aborts if timer disappears mid-flow
        menu_2 = await hass.config_entries.options.async_init(entry.entry_id)
        select_2 = await hass.config_entries.options.async_configure(
            menu_2["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        details_2 = await hass.config_entries.options.async_configure(
            select_2["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[1]["value"]},
        )
        assert details_2.get("step_id") == "edit_fixed_schedule_details"
        details_2_schema = details_2.get("data_schema")
        assert details_2_schema is not None
        assert _schema_defaults(details_2_schema) == {
            ATTR_BEGIN_TIME: "22:00:00",
            ATTR_END_TIME: "06:00:00",
            ATTR_TARGET_TIME_ONLY: False,
            ATTR_DAYS: ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
            ATTR_IS_ONCE: True,
            ATTR_TEMPERATURE: 58,
            ATTR_TRIGGER_THRESHOLD: 6,
            ATTR_PREHEAT_FOR_START_TIME: False,
            ATTR_LABEL: "Overnight",
        }

        coordinator.data["DEV_001"].fixed_timers.clear()
        disappeared = await hass.config_entries.options.async_configure(
            details_2["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "22:00:00",
                ATTR_END_TIME: "06:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: [],
                ATTR_IS_ONCE: True,
                ATTR_TEMPERATURE: 58,
                ATTR_TRIGGER_THRESHOLD: 6,
                ATTR_PREHEAT_FOR_START_TIME: False,
            },
        )
        assert disappeared.get("type") is FlowResultType.ABORT
        assert disappeared.get("reason") == "schedule_not_found"

    async def test_delete_fixed_schedule_vs_regular_schedule(
        self, hass: HomeAssistant
    ) -> None:
        """delete_schedule routes to delete_fixed_timer vs delete_timer by mode."""
        reg_timer = Timer(
            id="t1", is_active=True, time="07:00:00", days=["Sun"], quantity=45
        )
        fix_timer = FixedTemperatureTimer(
            id="f1",
            is_active=True,
            begin_time="07:00",
            end_time="08:00",
            days=["Mon"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=3,
            temperature=50,
        )
        entry, coordinator, native_api = _setup_loaded_entry(
            hass,
            devices={
                "DEV_REG": ("Regular Boiler", {"t1": reg_timer}),
                "DEV_FIX": ("Fixed Boiler", {}),
            },
            fixed_modes={"DEV_FIX"},
            fixed_timers={"DEV_FIX": {"f1": fix_timer}},
        )
        assert native_api is not None

        menu_1 = await hass.config_entries.options.async_init(entry.entry_id)
        del_1 = await hass.config_entries.options.async_configure(
            menu_1["flow_id"],
            user_input={"next_step_id": "delete_schedule"},
        )
        del_schema = del_1.get("data_schema")
        assert del_schema is not None
        options = _timer_select_options(del_schema)
        assert len(options) == 2

        # Delete fixed timer first
        done_fix = await hass.config_entries.options.async_configure(
            del_1["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[1]["value"]},
        )
        assert done_fix.get("type") is FlowResultType.ABORT
        assert done_fix.get("reason") == "schedule_deleted"
        native_api.fixed_timers.delete.assert_awaited_once_with("f1")
        native_api.timers.delete.assert_not_awaited()

        # Delete regular timer second
        menu_2 = await hass.config_entries.options.async_init(entry.entry_id)
        del_2 = await hass.config_entries.options.async_configure(
            menu_2["flow_id"],
            user_input={"next_step_id": "delete_schedule"},
        )
        done_reg = await hass.config_entries.options.async_configure(
            del_2["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        assert done_reg.get("type") is FlowResultType.ABORT
        assert done_reg.get("reason") == "schedule_deleted"
        native_api.timers.delete.assert_awaited_once_with("t1")
        assert _refresh_mock(coordinator).await_count == 2

    async def test_add_schedule_aborts_when_device_not_in_settings_synced(
        self, hass: HomeAssistant
    ) -> None:
        """Abort add_schedule when settings_synced is missing."""
        entry, coordinator, _ = _setup_loaded_entry(hass)
        coordinator.settings_synced.clear()

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "native_api_unavailable"

    async def test_add_schedule_mid_flow_mode_change_aborts(
        self, hass: HomeAssistant
    ) -> None:
        """Mid-flow mode change on add_schedule aborts with schedule_mode_changed."""
        entry, coordinator, native_api = _setup_loaded_entry(hass)
        assert native_api is not None

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        assert add_form.get("type") is FlowResultType.FORM
        assert add_form.get("step_id") == "add_schedule"

        # Device switches to fixed mode before user submits regular form.
        coordinator.data["DEV_001"].is_fixed_temperature_enabled = True
        result = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 55,
            },
        )
        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "schedule_mode_changed"
        native_api.timers.set.assert_not_awaited()

    async def test_cross_mode_timer_id_collision_aborts_schedule_not_found(
        self, hass: HomeAssistant
    ) -> None:
        """Cross-mode timer_id collision aborts with schedule_not_found."""
        fixed_timer = FixedTemperatureTimer(
            id="101",
            is_active=True,
            begin_time="07:00:00",
            end_time="08:00:00",
            days=["Sun"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=3,
            temperature=50,
        )
        regular_timer = Timer(
            id="101",
            is_active=True,
            time="07:00:00",
            days=["Sun"],
            quantity=45,
        )
        entry, coordinator, _ = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", {"101": regular_timer})},
            fixed_modes={"DEV_001"},
            fixed_timers={"DEV_001": {"101": fixed_timer}},
        )

        # Edit flow: open while fixed, flip to regular with same id="101", then submit.
        menu_edit = await hass.config_entries.options.async_init(entry.entry_id)
        edit_select = await hass.config_entries.options.async_configure(
            menu_edit["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        edit_key = _timer_select_options(edit_select.get("data_schema"))[0]["value"]
        coordinator.data["DEV_001"].is_fixed_temperature_enabled = False
        edit_res = await hass.config_entries.options.async_configure(
            edit_select["flow_id"],
            user_input={ATTR_SCHEDULE_ID: edit_key},
        )
        assert edit_res.get("type") is FlowResultType.ABORT
        assert edit_res.get("reason") == "schedule_not_found"

        # Delete flow: open while regular, flip to fixed with same id, then submit.
        menu_del = await hass.config_entries.options.async_init(entry.entry_id)
        del_select = await hass.config_entries.options.async_configure(
            menu_del["flow_id"],
            user_input={"next_step_id": "delete_schedule"},
        )
        del_key = _timer_select_options(del_select.get("data_schema"))[0]["value"]
        coordinator.data["DEV_001"].is_fixed_temperature_enabled = True
        del_res = await hass.config_entries.options.async_configure(
            del_select["flow_id"],
            user_input={ATTR_SCHEDULE_ID: del_key},
        )
        assert del_res.get("type") is FlowResultType.ABORT
        assert del_res.get("reason") == "schedule_not_found"

    async def test_edit_one_minute_fixed_timer_with_target_on_start_false(
        self, hass: HomeAssistant
    ) -> None:
        """1-min fixed timer with target_on_start=False keeps target_time_only=False."""
        fixed_timer = FixedTemperatureTimer(
            id="202",
            is_active=True,
            begin_time="07:00:00",
            end_time="07:01:00",
            days=["Sun"],
            is_once=False,
            is_target_on_start=False,
            trigger_threshold=2,
            temperature=50,
        )
        entry, _, _ = _setup_loaded_entry(
            hass,
            fixed_modes={"DEV_001"},
            fixed_timers={"DEV_001": {"202": fixed_timer}},
        )

        menu_result = await hass.config_entries.options.async_init(entry.entry_id)
        edit_select = await hass.config_entries.options.async_configure(
            menu_result["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        key = _timer_select_options(edit_select.get("data_schema"))[0]["value"]
        details_form = await hass.config_entries.options.async_configure(
            edit_select["flow_id"],
            user_input={ATTR_SCHEDULE_ID: key},
        )
        assert details_form.get("type") is FlowResultType.FORM
        assert details_form.get("step_id") == "edit_fixed_schedule_details"
        defaults = _schema_defaults(details_form.get("data_schema"))
        assert defaults[ATTR_TARGET_TIME_ONLY] is False
        assert defaults[ATTR_END_TIME] == "07:01:00"
        assert defaults[ATTR_PREHEAT_FOR_START_TIME] is False

    async def test_add_and_edit_regular_schedule_with_label(
        self, hass: HomeAssistant
    ) -> None:
        """Regular add/edit options flow handles label submission and clearing."""
        existing = Timer(
            id="t1",
            is_active=True,
            time="07:00:00",
            days=["Sun"],
            quantity=50,
            label="Morning",
        )
        entry, _, native_api = _setup_loaded_entry(
            hass,
            devices={"DEV_001": ("Main Boiler", {"t1": existing})},
        )
        assert native_api is not None

        # Add with whitespace-padded label
        menu_add = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_add["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        add_res = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_TIME: "06:30:00",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 55,
                ATTR_LABEL: "  Weekday  ",
            },
        )
        assert add_res.get("type") is FlowResultType.ABORT
        assert add_res.get("reason") == "schedule_added"
        native_api.timers.set.assert_awaited_once_with(
            "DEV_001", "06:30:00", ["Sun"], False, 55, "Weekday"
        )

        # Edit pre-populates label and updates it
        menu_edit = await hass.config_entries.options.async_init(entry.entry_id)
        select_edit = await hass.config_entries.options.async_configure(
            menu_edit["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        options = _timer_select_options(select_edit.get("data_schema"))
        assert options[0]["label"] == "07:00 Sun · 50° · Morning"

        details = await hass.config_entries.options.async_configure(
            select_edit["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        assert _schema_defaults(details.get("data_schema"))[ATTR_LABEL] == "Morning"

        # Validation error preserves modified label and cleared label on form.
        err_modified = await hass.config_entries.options.async_configure(
            details["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: [],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 50,
                ATTR_LABEL: "  Updated  ",
            },
        )
        assert err_modified.get("type") is FlowResultType.FORM
        assert err_modified.get("errors") == {"base": "days_required"}
        assert (
            _schema_defaults(err_modified.get("data_schema"))[ATTR_LABEL] == "Updated"
        )

        err_cleared = await hass.config_entries.options.async_configure(
            err_modified["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: [],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 50,
                ATTR_LABEL: "",
            },
        )
        assert err_cleared.get("type") is FlowResultType.FORM
        assert err_cleared.get("errors") == {"base": "days_required"}
        assert _schema_defaults(err_cleared.get("data_schema"))[ATTR_LABEL] == ""

        edit_res = await hass.config_entries.options.async_configure(
            err_cleared["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 50,
                ATTR_LABEL: "  Evening  ",
            },
        )
        assert edit_res.get("type") is FlowResultType.ABORT
        assert edit_res.get("reason") == "schedule_updated"
        native_api.timers.edit.assert_awaited_once_with(
            "t1", "DEV_001", "07:00:00", ["Sun"], False, 50, "Evening"
        )

        # Clear label with empty string
        native_api.timers.edit.reset_mock()
        menu_clear = await hass.config_entries.options.async_init(entry.entry_id)
        select_clear = await hass.config_entries.options.async_configure(
            menu_clear["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        details_clear = await hass.config_entries.options.async_configure(
            select_clear["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        clear_res = await hass.config_entries.options.async_configure(
            details_clear["flow_id"],
            user_input={
                ATTR_TIME: "07:00:00",
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_QUANTITY: 50,
                ATTR_LABEL: "",
            },
        )
        assert clear_res.get("type") is FlowResultType.ABORT
        assert clear_res.get("reason") == "schedule_updated"
        native_api.timers.edit.assert_awaited_once_with(
            "t1", "DEV_001", "07:00:00", ["Sun"], False, 50, ""
        )

    async def test_add_and_edit_fixed_schedule_with_label(
        self, hass: HomeAssistant
    ) -> None:
        """Fixed add/edit options flow handles label submission and clearing."""
        existing = FixedTemperatureTimer(
            id="f1",
            is_active=True,
            begin_time="07:00:00",
            end_time="09:00:00",
            days=["Sun"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=3,
            temperature=50,
            label="Morning",
        )
        entry, _, native_api = _setup_loaded_entry(
            hass,
            fixed_modes={"DEV_001"},
            fixed_timers={"DEV_001": {"f1": existing}},
        )
        assert native_api is not None

        # Add with whitespace-padded label
        menu_add = await hass.config_entries.options.async_init(entry.entry_id)
        add_form = await hass.config_entries.options.async_configure(
            menu_add["flow_id"],
            user_input={"next_step_id": "add_schedule"},
        )
        add_res = await hass.config_entries.options.async_configure(
            add_form["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "08:00:00",
                ATTR_END_TIME: "10:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Mon"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 52,
                ATTR_TRIGGER_THRESHOLD: 4,
                ATTR_PREHEAT_FOR_START_TIME: True,
                ATTR_LABEL: "  Night  ",
            },
        )
        assert add_res.get("type") is FlowResultType.ABORT
        assert add_res.get("reason") == "schedule_added"
        native_api.fixed_timers.set.assert_awaited_once_with(
            "DEV_001", "08:00:00", "10:00:00", ["Mon"], False, 52, 4, True, "Night"
        )

        # Edit pre-populates label and updates it
        menu_edit = await hass.config_entries.options.async_init(entry.entry_id)
        select_edit = await hass.config_entries.options.async_configure(
            menu_edit["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        options = _timer_select_options(select_edit.get("data_schema"))
        assert options[0]["label"] == "07:00-09:00 Sun · 50° · Morning"

        details = await hass.config_entries.options.async_configure(
            select_edit["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        assert _schema_defaults(details.get("data_schema"))[ATTR_LABEL] == "Morning"

        # Validation error preserves modified label and cleared label on form.
        err_modified = await hass.config_entries.options.async_configure(
            details["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "07:00:00",
                ATTR_END_TIME: "09:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: [],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: True,
                ATTR_LABEL: "  Updated  ",
            },
        )
        assert err_modified.get("type") is FlowResultType.FORM
        assert err_modified.get("errors") == {"base": "days_required"}
        assert (
            _schema_defaults(err_modified.get("data_schema"))[ATTR_LABEL] == "Updated"
        )

        err_cleared = await hass.config_entries.options.async_configure(
            err_modified["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "07:00:00",
                ATTR_END_TIME: "09:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: [],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: True,
                ATTR_LABEL: "",
            },
        )
        assert err_cleared.get("type") is FlowResultType.FORM
        assert err_cleared.get("errors") == {"base": "days_required"}
        assert _schema_defaults(err_cleared.get("data_schema"))[ATTR_LABEL] == ""

        edit_res = await hass.config_entries.options.async_configure(
            err_cleared["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "07:00:00",
                ATTR_END_TIME: "09:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: True,
                ATTR_LABEL: "  Weekend  ",
            },
        )
        assert edit_res.get("type") is FlowResultType.ABORT
        assert edit_res.get("reason") == "schedule_updated"
        native_api.fixed_timers.edit.assert_awaited_once_with(
            "f1",
            "DEV_001",
            "07:00:00",
            "09:00:00",
            ["Sun"],
            False,
            50,
            3,
            True,
            "Weekend",
            is_temperature_reduction="0",
            max_showers="0",
        )

        # Clear label with empty string
        native_api.fixed_timers.edit.reset_mock()
        menu_clear = await hass.config_entries.options.async_init(entry.entry_id)
        select_clear = await hass.config_entries.options.async_configure(
            menu_clear["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        details_clear = await hass.config_entries.options.async_configure(
            select_clear["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        clear_res = await hass.config_entries.options.async_configure(
            details_clear["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "07:00:00",
                ATTR_END_TIME: "09:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Sun"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 50,
                ATTR_TRIGGER_THRESHOLD: 3,
                ATTR_PREHEAT_FOR_START_TIME: True,
                ATTR_LABEL: "",
            },
        )
        assert clear_res.get("type") is FlowResultType.ABORT
        assert clear_res.get("reason") == "schedule_updated"
        native_api.fixed_timers.edit.assert_awaited_once_with(
            "f1",
            "DEV_001",
            "07:00:00",
            "09:00:00",
            ["Sun"],
            False,
            50,
            3,
            True,
            "",
            is_temperature_reduction="0",
            max_showers="0",
        )

    async def test_edit_fixed_schedule_preserves_paid_fields(
        self, hass: HomeAssistant
    ) -> None:
        """Options flow preserves paid fields without exposing them in the form."""
        existing = FixedTemperatureTimer(
            id="f1",
            is_active=True,
            begin_time="07:00:00",
            end_time="09:00:00",
            days=["Sun"],
            is_once=False,
            is_target_on_start=True,
            trigger_threshold=3,
            temperature=50,
            label="Paid",
            is_temperature_reduction="1",
            max_showers="3",
        )
        entry, _, native_api = _setup_loaded_entry(
            hass,
            fixed_modes={"DEV_001"},
            fixed_timers={"DEV_001": {"f1": existing}},
        )
        assert native_api is not None

        menu = await hass.config_entries.options.async_init(entry.entry_id)
        select = await hass.config_entries.options.async_configure(
            menu["flow_id"],
            user_input={"next_step_id": "edit_schedule"},
        )
        options = _timer_select_options(select.get("data_schema"))
        details = await hass.config_entries.options.async_configure(
            select["flow_id"],
            user_input={ATTR_SCHEDULE_ID: options[0]["value"]},
        )
        assert details.get("step_id") == "edit_fixed_schedule_details"
        schema_keys = set(_schema_defaults(details.get("data_schema")).keys())
        assert "is_temperature_reduction" not in schema_keys
        assert "isTemperatureReduction" not in schema_keys
        assert "max_showers" not in schema_keys
        assert "maxShowers" not in schema_keys

        # Trigger a validation error first to confirm paid fields survive retry.
        err_result = await hass.config_entries.options.async_configure(
            details["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "08:00:00",
                ATTR_END_TIME: "10:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: [],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 2,
                ATTR_PREHEAT_FOR_START_TIME: False,
                ATTR_LABEL: "Paid",
            },
        )
        assert err_result.get("type") is FlowResultType.FORM
        assert err_result.get("errors") == {"base": "days_required"}

        updated = await hass.config_entries.options.async_configure(
            err_result["flow_id"],
            user_input={
                ATTR_BEGIN_TIME: "08:00:00",
                ATTR_END_TIME: "10:00:00",
                ATTR_TARGET_TIME_ONLY: False,
                ATTR_DAYS: ["Mon"],
                ATTR_IS_ONCE: False,
                ATTR_TEMPERATURE: 55,
                ATTR_TRIGGER_THRESHOLD: 2,
                ATTR_PREHEAT_FOR_START_TIME: False,
                ATTR_LABEL: "Paid",
            },
        )
        assert updated.get("type") is FlowResultType.ABORT
        assert updated.get("reason") == "schedule_updated"
        native_api.fixed_timers.edit.assert_awaited_once_with(
            "f1",
            "DEV_001",
            "08:00:00",
            "10:00:00",
            ["Mon"],
            False,
            55,
            2,
            False,
            "Paid",
            is_temperature_reduction="1",
            max_showers="3",
        )


def test_timer_form_fixed_helpers() -> None:
    """Direct unit checks for add_one_minute, is_one_minute_window, and summary."""
    assert add_one_minute("7:05") == "07:06"
    assert add_one_minute("23:59:45") == "00:00"
    with pytest.raises(ValueError, match="Invalid time string"):
        add_one_minute("24:00")

    assert is_one_minute_window("07:00", "07:01") is True
    assert is_one_minute_window("23:59:00", "00:00:30") is True
    assert is_one_minute_window("07:00", "07:02") is False
    assert is_one_minute_window("bad", "07:01") is False
    assert is_one_minute_window("07:00", "bad") is False

    begin_only = FixedTemperatureTimer(
        id="f_begin",
        is_active=True,
        begin_time="07:00",
        end_time="",
        days=["Sun"],
        is_once=False,
        is_target_on_start=True,
        trigger_threshold=2,
        temperature=50,
    )
    end_only = FixedTemperatureTimer(
        id="f_end",
        is_active=True,
        begin_time="",
        end_time="08:00",
        days=["Sun"],
        is_once=False,
        is_target_on_start=True,
        trigger_threshold=2,
        temperature=None,
    )
    empty = FixedTemperatureTimer(
        id="f_empty",
        is_active=True,
        begin_time="",
        end_time="",
        days=[],
        is_once=False,
        is_target_on_start=False,
        trigger_threshold=0,
        temperature=None,
    )
    assert FIXED_SCHEDULE.format_summary(begin_only, None) == "07:00 Sun · 50°"
    assert FIXED_SCHEDULE.format_summary(end_only, None) == "08:00 Sun"
    assert (
        FIXED_SCHEDULE.format_summary(empty, None, fallback="--:--") == "--:--"
    )


class TestReauthAndReconfigureFlows:
    """Tests for ConfigFlow reauth and reconfigure credential update flows."""

    @pytest.mark.parametrize("enable_native_api", [False, True])
    async def test_reauth_success_updates_entry_and_reloads(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
        enable_native_api: bool,
    ) -> None:
        new_password = "updated-secret-password"
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "old-password"},
            options={CONF_ENABLE_NATIVE_API: enable_native_api},
        )
        entry.add_to_hass(hass)

        fake_dolphin_cloud.valid_credentials[TEST_USERNAME] = new_password
        if enable_native_api:
            fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        init_result = await entry.start_reauth_flow(hass)
        assert init_result.get("type") is FlowResultType.FORM
        assert init_result.get("step_id") == "reauth_confirm"
        assert init_result.get("data_schema") is not None
        assert _schema_defaults(init_result.get("data_schema")) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
        }

        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: f"  {TEST_USERNAME}  ",
                CONF_PASSWORD: new_password,
            },
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "reauth_successful"
        assert entry.data == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: new_password,
        }
        assert entry.title == TEST_USERNAME
        mock_setup_entry.assert_awaited_once()
        if enable_native_api:
            assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        else:
            assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []

    async def test_reauth_invalid_cloud_credentials_shows_auth_and_recovers(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        mock_config_entry.add_to_hass(hass)

        init_result = await mock_config_entry.start_reauth_flow(hass)
        failed = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: "wrong-password",
            },
        )
        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("step_id") == "reauth_confirm"
        assert failed.get("errors") == {"base": "auth"}
        assert failed.get("data_schema") is not None
        assert _schema_defaults(failed.get("data_schema")) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
        }

        recovered = await hass.config_entries.flow.async_configure(
            failed["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )
        await hass.async_block_till_done()

        assert recovered.get("type") is FlowResultType.ABORT
        assert recovered.get("reason") == "reauth_successful"
        mock_setup_entry.assert_awaited_once()

    async def test_reauth_invalid_native_credentials_shows_native_auth(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "old-password"},
            options={CONF_ENABLE_NATIVE_API: True},
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())

        init_result = await entry.start_reauth_flow(hass)
        failed = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )
        assert failed.get("type") is FlowResultType.FORM
        assert failed.get("step_id") == "reauth_confirm"
        assert failed.get("errors") == {"base": "native_auth"}
        assert failed.get("data_schema") is not None
        assert _schema_defaults(failed.get("data_schema")) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
        }

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        recovered = await hass.config_entries.flow.async_configure(
            failed["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )
        await hass.async_block_till_done()

        assert recovered.get("type") is FlowResultType.ABORT
        assert recovered.get("reason") == "reauth_successful"
        assert entry.data[CONF_PASSWORD] == TEST_PASSWORD
        mock_setup_entry.assert_awaited_once()

    @pytest.mark.parametrize("enable_native_api", [False, True])
    async def test_reconfigure_success_updates_credentials_unique_id_and_reloads(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
        enable_native_api: bool,
    ) -> None:
        new_username = "NewUser@Example.com"
        new_password = "new-password"
        fake_dolphin_cloud.valid_credentials[new_username] = new_password
        if enable_native_api:
            fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())

        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: enable_native_api},
        )
        entry.add_to_hass(hass)

        init_result = await entry.start_reconfigure_flow(hass)
        assert init_result.get("type") is FlowResultType.FORM
        assert init_result.get("step_id") == "reconfigure"
        assert init_result.get("data_schema") is not None
        assert _schema_defaults(init_result.get("data_schema")) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
        }

        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: f"  {new_username}  ",
                CONF_PASSWORD: new_password,
            },
        )
        await hass.async_block_till_done()

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "reconfigure_successful"
        assert entry.unique_id == new_username.lower()
        assert entry.title == new_username
        assert entry.data == {
            CONF_USERNAME: new_username,
            CONF_PASSWORD: new_password,
        }
        mock_setup_entry.assert_awaited_once()
        if enable_native_api:
            assert len(fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN)) == 1
        else:
            assert fake_dolphin_cloud.get_calls(ENDPOINT_LOGIN) == []

    async def test_reconfigure_duplicate_username_aborts_already_configured(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        other_username = "other@example.com"
        fake_dolphin_cloud.valid_credentials[other_username] = TEST_PASSWORD
        fake_dolphin_cloud.valid_credentials[other_username.upper()] = TEST_PASSWORD
        other_entry = MockConfigEntry(
            domain=DOMAIN,
            title=other_username,
            unique_id=other_username.lower(),
            data={CONF_USERNAME: other_username, CONF_PASSWORD: TEST_PASSWORD},
            entry_id="dolphin_other_reconfigure",
        )
        mock_config_entry.add_to_hass(hass)
        other_entry.add_to_hass(hass)

        init_result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: f"  {other_username.upper()}  ",
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )

        assert result.get("type") is FlowResultType.ABORT
        assert result.get("reason") == "already_configured"
        assert mock_config_entry.unique_id == TEST_USERNAME.lower()
        assert mock_config_entry.data[CONF_USERNAME] == TEST_USERNAME

    async def test_reconfigure_invalid_credentials_shows_auth_and_native_auth(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
        mock_setup_entry: AsyncMock,
    ) -> None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=TEST_USERNAME,
            unique_id=TEST_USERNAME.lower(),
            data={CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
            options={CONF_ENABLE_NATIVE_API: True},
        )
        entry.add_to_hass(hass)
        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_failed())

        init_result = await entry.start_reconfigure_flow(hass)
        bad_cloud = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: "wrong-password",
            },
        )
        assert bad_cloud.get("type") is FlowResultType.FORM
        assert bad_cloud.get("step_id") == "reconfigure"
        assert bad_cloud.get("errors") == {"base": "auth"}
        assert bad_cloud.get("data_schema") is not None
        assert _schema_defaults(bad_cloud.get("data_schema")) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
        }

        bad_native = await hass.config_entries.flow.async_configure(
            bad_cloud["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )
        assert bad_native.get("type") is FlowResultType.FORM
        assert bad_native.get("step_id") == "reconfigure"
        assert bad_native.get("errors") == {"base": "native_auth"}
        assert bad_native.get("data_schema") is not None
        assert _schema_defaults(bad_native.get("data_schema")) == {
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: vol.UNDEFINED,
        }

        fake_dolphin_cloud.set_error(ENDPOINT_LOGIN, _native_login_ok())
        recovered = await hass.config_entries.flow.async_configure(
            bad_native["flow_id"],
            user_input={
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            },
        )
        await hass.async_block_till_done()

        assert recovered.get("type") is FlowResultType.ABORT
        assert recovered.get("reason") == "reconfigure_successful"
        mock_setup_entry.assert_awaited_once()

    async def test_reauth_confirm_uses_password_selector(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        mock_config_entry.add_to_hass(hass)

        result = await mock_config_entry.start_reauth_flow(hass)

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "reauth_confirm"
        schema = result.get("data_schema")
        assert schema is not None
        _assert_password_selector(schema)

    async def test_reconfigure_uses_password_selector(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        mock_config_entry.add_to_hass(hass)

        result = await mock_config_entry.start_reconfigure_flow(hass)

        assert result.get("type") is FlowResultType.FORM
        assert result.get("step_id") == "reconfigure"
        schema = result.get("data_schema")
        assert schema is not None
        _assert_password_selector(schema)


def test_strings_and_english_translations_in_sync() -> None:
    """Verify strings.json and translations/en.json are valid JSON and identical."""
    component_dir = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "dolphin_boiler"
    )
    strings_data = json.loads((component_dir / "strings.json").read_text("utf-8"))
    en_data = json.loads(
        (component_dir / "translations" / "en.json").read_text("utf-8")
    )

    assert strings_data == en_data
    config = strings_data["config"]
    assert set(config["step"].keys()) == {
        "user",
        "schedule_label_option",
        "schedule_label",
        "reauth_confirm",
        "reconfigure",
    }
    assert set(config["error"].keys()) == {
        "auth",
        "cannot_connect",
        "native_auth",
        "schedule_label_required",
    }
    assert set(strings_data["exceptions"].keys()) == {
        "sabbath_mode",
        "fixed_temperature",
        "command_failed",
    }
    assert set(config["abort"].keys()) == {
        "already_configured",
        "reauth_successful",
        "reconfigure_successful",
    }
    assert set(strings_data["entity"].keys()) == {
        "binary_sensor",
        "sensor",
        "switch",
    }
    options = strings_data["options"]
    assert set(options["step"].keys()) == {
        "init",
        "settings",
        "schedule_label_option",
        "schedule_label",
        "add_schedule",
        "select_schedule_device",
        "add_fixed_schedule",
        "edit_schedule",
        "edit_schedule_details",
        "edit_fixed_schedule_details",
        "delete_schedule",
    }
    assert set(options["step"]["init"]["menu_options"].keys()) == {
        "settings",
        "add_schedule",
        "edit_schedule",
        "delete_schedule",
    }
    assert set(strings_data["entity"]["binary_sensor"].keys()) == {
        "cloud_connection",
        "ha_cloud_connection",
    }
    assert set(options["error"].keys()) == {
        "native_auth",
        "cannot_connect",
        "schedule_label_required",
        "days_required",
        "invalid_time",
        "invalid_begin_time",
        "end_time_required",
        "invalid_end_time",
        "same_begin_end_time",
        "invalid_quantity",
        "invalid_temperature",
        "invalid_trigger_threshold",
        "schedule_action_failed",
    }
    assert set(options["abort"].keys()) == {
        "native_api_unavailable",
        "no_schedules",
        "schedule_not_found",
        "schedule_mode_changed",
        "schedule_added",
        "schedule_updated",
        "schedule_deleted",
        "reauth_required",
    }
    for step_id in ("add_fixed_schedule", "edit_fixed_schedule_details"):
        step_strings = options["step"][step_id]
        assert (
            step_strings["data"][ATTR_PREHEAT_FOR_START_TIME]
            == "Preheat for start time"
        )
        assert (
            "Preheat for start time"
            in step_strings["data_description"][ATTR_TARGET_TIME_ONLY]
        )
