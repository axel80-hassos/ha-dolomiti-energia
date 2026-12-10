"""Vista HTTP autenticata che restituisce i PDF delle bollette.

URL: /api/dolomiti_energia/bill/<numero>[?download=1]
Serve solo a utenti già autenticati su Home Assistant (requires_auth = True),
anche tramite link firmato (authSig) per il download dall'app Android.
I PDF vengono archiviati in Media: dolomiti/fatture/<conto>/<anno>/AAAA-MM-GG-bolletta-...pdf
"""

from __future__ import annotations

import logging
import re

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_HASS

from .api import DolomitiApiError, DolomitiAuthError
from .bill_files import async_get_pdf, download_name
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_SAFE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


class DolomitiBillPdfView(HomeAssistantView):
    url = "/api/dolomiti_energia/bill/{number}"
    name = "api:dolomiti_energia:bill"
    requires_auth = True

    async def get(self, request: web.Request, number: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app[KEY_HASS]
        if not _SAFE.match(number):
            return web.Response(status=400, text="Numero bolletta non valido")

        # Trova la bolletta tra quelle scaricate dalle integrazioni attive
        bill, coordinator = None, None
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            coord = entry.runtime_data
            for raw in coord.data.raw_bills if coord.data else []:
                if str(raw.get("billNumber")) == number:
                    bill, coordinator = raw, coord
                    break
            if bill:
                break
        if not bill:
            return web.Response(status=404, text="Bolletta non trovata")

        try:
            pdf = await async_get_pdf(hass, coordinator, bill)
        except (DolomitiApiError, DolomitiAuthError) as err:
            _LOGGER.warning("PDF bolletta %s non disponibile: %s", number, err)
            return web.Response(status=502, text=f"PDF non disponibile: {err}")

        disposition = "attachment" if request.query.get("download") == "1" else "inline"
        return web.Response(
            body=pdf,
            content_type="application/pdf",
            headers={
                "Content-Disposition": f'{disposition}; filename="{download_name(bill)}"',
                "Cache-Control": "no-store, private",
                "X-Content-Type-Options": "nosniff",
            },
        )
