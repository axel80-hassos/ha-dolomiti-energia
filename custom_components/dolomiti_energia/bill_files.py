"""PDF delle bollette: nomi leggibili e archivio locale in Media.

Archivio: <media>/dolomiti/fatture/<conto contrattuale>/<anno>/
          AAAA-MM-GG-bolletta-<luce|gas>-dolomiti-<numero>.pdf

Lo stesso schema usato dalle integrazioni ATS e Contarina. I PDF scaricati con le
versioni precedenti (/config/dolomiti_energia/bollette/<anno>/<numero>.pdf) vengono
ritrovati e spostati nel nuovo archivio, senza riscaricarli.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from homeassistant.core import HomeAssistant

from .api import normalize_bill
from .const import DOMAIN

_SAFE = re.compile(r"[^A-Za-z0-9_-]+")
_ACCOUNT_KEYS = ("contractualAccount", "contractAccount", "contoContrattuale", "podPdr", "pod", "pdr")


def _clean(value: object, fallback: str) -> str:
    text = _SAFE.sub("-", str(value or "")).strip("-")[:40]
    return text or fallback


def media_root(hass: HomeAssistant) -> Path:
    media = (hass.config.media_dirs or {}).get("local") or hass.config.path("media")
    return Path(media) / "dolomiti" / "fatture"


def legacy_path(hass: HomeAssistant, raw: dict) -> Path:
    """Cache usata fino alla 0.5.x."""
    number = str(raw.get("billNumber") or "")
    year = str(raw.get("issueDate") or "")[-4:] or "altro"
    return Path(hass.config.path(DOMAIN, "bollette")) / year / f"{number}.pdf"


def download_name(raw: dict) -> str:
    """AAAA-MM-GG-bolletta-<luce|gas>-dolomiti-<numero>.pdf"""
    bill = normalize_bill(raw)
    number = _clean(bill["number"], "bolletta")
    kind = "gas" if bill["commodity"] == "gas" else "luce"
    issued = bill["issue_date"]
    if issued is None:
        return f"bolletta-{kind}-dolomiti-{number}.pdf"
    return f"{issued.isoformat()}-bolletta-{kind}-dolomiti-{number}.pdf"


def relative_path(raw: dict) -> str:
    """<conto contrattuale>/<anno>/<download_name>"""
    account = next((raw.get(k) for k in _ACCOUNT_KEYS if raw.get(k)), None)
    issued = normalize_bill(raw)["issue_date"]
    year = str(issued.year) if issued else "altro"
    return f"{_clean(account, 'dolomiti')}/{year}/{download_name(raw)}"


def _store(path: Path, data: bytes) -> None:
    """Scrittura atomica: chi legge non vede mai un PDF a metà."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".dolomiti-", suffix=".part", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


async def async_get_pdf(hass: HomeAssistant, coordinator, raw: dict) -> bytes:
    """PDF dall'archivio; se manca lo recupera (vecchia cache o portale) e lo archivia."""
    root = media_root(hass)
    path = root / relative_path(raw)
    old = legacy_path(hass, raw)

    def _read() -> bytes | None:
        if not path.resolve().is_relative_to(root.resolve()):
            return None
        if path.is_file():
            return path.read_bytes()
        if old.is_file():
            data = old.read_bytes()
            try:
                _store(path, data)
                old.unlink()
            except OSError:
                pass
            return data
        return None

    pdf = await hass.async_add_executor_job(_read)
    if pdf is not None:
        return pdf
    pdf = await coordinator.api.get_bill_pdf(raw.get("billUrl"))
    try:
        await hass.async_add_executor_job(_store, path, pdf)
    except OSError:
        pass  # Media non scrivibile: il PDF viene comunque mostrato
    return pdf
