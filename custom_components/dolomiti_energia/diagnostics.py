"""Diagnostica: mostra la STRUTTURA dei dati, senza dati personali.

Serve per adattare l'integrazione se il portale usa nomi di campo diversi.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import DolomitiConfigEntry

_SENSITIVE = re.compile(
    r"fiscal|codicefiscale|cf$|address|indirizzo|street|via|city|cap|zip|pod|pdr|"
    r"name|nome|cognome|surname|email|mail|phone|tel|iban|account|partner|customer|"
    r"user|token|matricola|meter|contatore|cod|contract|asset|offer|number|url|file",
    re.IGNORECASE,
)


def _shape(obj: Any, key: str = "", depth: int = 0) -> Any:
    if depth > 6:
        return "…"
    if isinstance(obj, dict):
        return {k: _shape(v, k, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_shape(x, key, depth + 1) for x in obj[:2]] + (
            [f"... ({len(obj)} elementi)"] if len(obj) > 2 else []
        )
    if key and _SENSITIVE.search(key):
        return f"<{type(obj).__name__} oscurato>"
    if isinstance(obj, str):
        # tieni stringhe corte tipo stati/enum/date, oscura il resto
        if len(obj) <= 25 and not re.search(r"[A-Z]{6}\d{2}", obj):
            return obj
        return f"<testo {len(obj)} caratteri>"
    return obj


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DolomitiConfigEntry
) -> dict[str, Any]:
    data = entry.runtime_data.data
    return {
        "bollette_trovate": len(data.raw_bills),
        "esempio_bollette_raw": _shape(data.raw_bills[:3]),
        "bollette_normalizzate": [
            {k: (str(v) if v is not None else None) for k, v in b.items() if k != "number"}
            for b in data.bills[:6]
        ],
        "consumi_raw": _shape(data.consumption_raw),
    }
