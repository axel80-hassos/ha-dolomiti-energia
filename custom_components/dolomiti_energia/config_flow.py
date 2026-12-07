"""Configurazione da interfaccia."""

from __future__ import annotations

import aiohttp

import hashlib
import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import DolomitiApiError, DolomitiAuthError, DolomitiEnergiaApi
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SCHEMA = vol.Schema({vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str})


def _uid(email: str) -> str:
    return hashlib.sha1(email.strip().lower().encode()).hexdigest()[:16]


class DolomitiConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _validate(self, email: str, password: str) -> str | None:
        api = DolomitiEnergiaApi(async_create_clientsession(self.hass, cookie_jar=aiohttp.CookieJar(quote_cookie=False)), email, password)
        try:
            await api.login()
            await api.get_fiscal_code()
        except DolomitiAuthError as err:
            _LOGGER.warning("Login rifiutato da MyDolomiti: %s", err)
            return "invalid_auth"
        except DolomitiApiError as err:
            _LOGGER.warning("Login Dolomiti Energia non riuscito: %s", err)
            return "cannot_connect"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Errore inatteso")
            return "unknown"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            await self.async_set_unique_id(_uid(email))
            self._abort_if_unique_id_configured()
            if (error := await self._validate(email, user_input[CONF_PASSWORD])) is None:
                return self.async_create_entry(
                    title=f"Dolomiti Energia ({email})",
                    data={CONF_EMAIL: email, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
            errors["base"] = error
        return self.async_show_form(step_id="user", data_schema=SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            email = entry.data[CONF_EMAIL]
            if (error := await self._validate(email, user_input[CONF_PASSWORD])) is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
        )
