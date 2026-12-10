"""Integrazione Dolomiti Energia (non ufficiale) per Home Assistant."""

from __future__ import annotations

from pathlib import Path

import aiohttp

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import DolomitiEnergiaApi
from .const import DOMAIN
from .coordinator import DolomitiConfigEntry, DolomitiCoordinator
from .pdf_view import DolomitiBillPdfView

PLATFORMS = [Platform.SENSOR]

CARD_URL = "/dolomiti_energia/dolomiti-bills-card.js"
CARD_FILE = Path(__file__).parent / "www" / "dolomiti-bills-card.js"
PDFJS_URL = "/dolomiti_energia/pdfjs"


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Registra una sola volta la vista dei PDF e la card della plancia."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("frontend_registered"):
        return
    hass.http.register_view(DolomitiBillPdfView())
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False),
            # pdf.js incluso nell'integrazione (Apache-2.0): nessun CDN, funziona offline
            StaticPathConfig(PDFJS_URL, str(Path(__file__).parent / "www" / "pdfjs"), True),
        ]
    )
    # Il parametro ?v= costringe il browser a ricaricare la card dopo ogni aggiornamento
    version = (await hass.async_add_executor_job(CARD_FILE.stat)).st_mtime_ns
    add_extra_js_url(hass, f"{CARD_URL}?v={version}")
    data["frontend_registered"] = True


async def async_setup_entry(hass: HomeAssistant, entry: DolomitiConfigEntry) -> bool:
    # Sessione dedicata: il login B2C usa i propri cookie
    session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar(quote_cookie=False))
    api = DolomitiEnergiaApi(session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD])
    coordinator = DolomitiCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await _async_register_frontend(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DolomitiConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
