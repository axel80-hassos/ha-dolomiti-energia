"""Vista HTTP autenticata che restituisce i PDF delle bollette.

URL: /api/dolomiti_energia/bill/<numero>[?download=1]
Serve solo a utenti già autenticati su Home Assistant (requires_auth = True).
I PDF scaricati vengono tenuti in cache in /config/dolomiti_energia/bollette/.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_HASS

from .api import DolomitiApiError, DolomitiAuthError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_SAFE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def cache_dir(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(DOMAIN, "bollette"))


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

        year = (str(bill.get("issueDate") or "")[-4:]) or "altro"
        path = cache_dir(hass) / year / f"{number}.pdf"

        def _read() -> bytes | None:
            return path.read_bytes() if path.is_file() else None

        def _write(data: bytes) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        pdf = await hass.async_add_executor_job(_read)
        if pdf is None:
            try:
                pdf = await coordinator.api.get_bill_pdf(bill.get("billUrl"))
            except (DolomitiApiError, DolomitiAuthError) as err:
                _LOGGER.warning("PDF bolletta %s non disponibile: %s", number, err)
                return web.Response(status=502, text=f"PDF non disponibile: {err}")
            await hass.async_add_executor_job(_write, pdf)

        kind = "GAS" if str(bill.get("supplyType", "")).upper() == "GAS" else "Luce"
        filename = f"Dolomiti_{kind}_{bill.get('shortBilledPeriod') or number}".replace(" ", "_")
        filename = re.sub(r"[^A-Za-z0-9_.-]", "", filename) + ".pdf"
        disposition = "attachment" if request.query.get("download") == "1" else "inline"
        return web.Response(
            body=pdf,
            content_type="application/pdf",
            headers={
                "Content-Disposition": f'{disposition}; filename="{filename}"',
                "Cache-Control": "private, max-age=3600",
            },
        )
