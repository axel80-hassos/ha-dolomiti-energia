"""Integrazione Dolomiti Energia (non ufficiale) per Home Assistant."""

from __future__ import annotations

from pathlib import Path

import aiohttp

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store

from .api import DolomitiEnergiaApi
from .const import DOMAIN
from .coordinator import STORAGE_VERSION, DolomitiConfigEntry, DolomitiCoordinator
from .pdf_view import DolomitiBillPdfView
from .sensor import entity_signature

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

    cached = await coordinator.async_load_cache()
    if cached is not None:
        # Avvio immediato con gli ultimi dati salvati; il portale si interroga dopo,
        # in background, senza rallentare l'avvio di Home Assistant.
        coordinator.async_set_updated_data(cached)
    else:
        # Prima installazione (o cache non valida): bisogna aspettare il portale
        await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await _async_register_frontend(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def _check_entities() -> None:
        """Nuova utenza, nuove fasce di prezzo...: ricarica per creare i sensori."""
        if coordinator.data is not None and entity_signature(coordinator.data) != coordinator.signature:
            coordinator.signature = entity_signature(coordinator.data)
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(coordinator.async_add_listener(_check_entities))

    if cached is not None:
        entry.async_create_background_task(
            hass, coordinator.async_refresh(), f"{DOMAIN} aggiornamento all'avvio"
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DolomitiConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: DolomitiConfigEntry) -> None:
    """Integrazione rimossa: cancella anche i dati salvati (e la sessione)."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
