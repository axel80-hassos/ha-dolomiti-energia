"""Integrazione Dolomiti Energia (non ufficiale) per Home Assistant."""

from __future__ import annotations

import aiohttp

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import DolomitiEnergiaApi
from .coordinator import DolomitiConfigEntry, DolomitiCoordinator

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: DolomitiConfigEntry) -> bool:
    # Sessione dedicata: il login B2C usa i propri cookie
    session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar(quote_cookie=False))
    api = DolomitiEnergiaApi(session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD])
    coordinator = DolomitiCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DolomitiConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
