"""Tests for the Dolphin integration config flow."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dolphin_boiler.const import CONF_PASSWORD, CONF_USERNAME, DOMAIN
from tests.conftest import FakeDolphinCloud
from tests.fixtures.api_responses import (
    API_ENDPOINTS,
    HTML_ERROR_BODY,
    TEST_PASSWORD,
    TEST_USERNAME,
)


class TestConfigFlow:
    """Tests for ConfigFlow user step, validation, and deduplication."""

    async def test_user_form_initial_defaults_are_empty(
        self, hass: HomeAssistant
    ) -> None:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {}

        schema = result["data_schema"]
        assert schema is not None
        defaults = {key.schema: key.default for key in schema.schema}
        assert defaults == {
            CONF_USERNAME: vol.UNDEFINED,
            CONF_PASSWORD: vol.UNDEFINED,
        }

    async def test_user_flow_success_creates_entry_with_trimmed_username(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        mixed_username = "User@Example.com"
        fake_dolphin_cloud.valid_credentials[mixed_username] = TEST_PASSWORD

        with patch(
            "custom_components.dolphin_boiler.async_setup_entry",
            new=AsyncMock(return_value=True),
        ) as mock_setup:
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

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == mixed_username
        assert result["data"] == {
            CONF_USERNAME: mixed_username,
            CONF_PASSWORD: TEST_PASSWORD,
        }
        entry = result["result"]
        assert entry is not None
        assert entry.unique_id == mixed_username.lower()
        mock_setup.assert_awaited_once()

        calls = fake_dolphin_cloud.get_calls(API_ENDPOINTS["get_api_key"])
        assert len(calls) == 1
        assert calls[0].data == {
            "email": mixed_username,
            "password": TEST_PASSWORD,
        }

    async def test_user_flow_invalid_credentials_shows_auth_error_and_recovers(
        self,
        hass: HomeAssistant,
        fake_dolphin_cloud: FakeDolphinCloud,
    ) -> None:
        with patch(
            "custom_components.dolphin_boiler.async_setup_entry",
            new=AsyncMock(return_value=True),
        ):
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

            assert failed_result["type"] is FlowResultType.FORM
            assert failed_result["step_id"] == "user"
            assert failed_result["errors"] == {"base": "auth"}
            failed_schema = failed_result["data_schema"]
            assert failed_schema is not None
            preserved = {key.schema: key.default() for key in failed_schema.schema}
            assert preserved == {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: "wrong-password",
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

        assert recovered_result["type"] is FlowResultType.CREATE_ENTRY
        assert recovered_result["title"] == TEST_USERNAME

    @pytest.mark.parametrize(
        "override",
        [
            (200, HTML_ERROR_BODY),
            (500, "Internal Server Error"),
            TimeoutError("request timed out"),
            aiohttp.ClientConnectionError("network unreachable"),
        ],
    )
    async def test_user_flow_cloud_errors_show_auth_error(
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

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": "auth"}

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

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert fake_dolphin_cloud.calls == []

    async def test_test_credentials_uses_ha_shared_session(
        self,
        hass: HomeAssistant,
        mock_dolphin: MagicMock,
    ) -> None:
        shared_session = async_get_clientsession(hass)
        with (
            patch(
                "custom_components.dolphin_boiler.config_flow.Dolphin",
                return_value=mock_dolphin,
            ) as mock_dolphin_cls,
            patch(
                "custom_components.dolphin_boiler.async_setup_entry",
                new=AsyncMock(return_value=True),
            ),
        ):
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

        assert result["type"] is FlowResultType.CREATE_ENTRY
        mock_dolphin_cls.assert_called_once_with(shared_session)
        assert not shared_session.closed
