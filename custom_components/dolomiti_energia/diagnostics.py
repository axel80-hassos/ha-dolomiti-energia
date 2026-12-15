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
    r"user|token|matricola|contatore|cod|contract|asset|number|url|file|point|iban|fiscal|^id$",
    re.IGNORECASE,
)


def _shape(obj: Any, key: str = "", depth: int = 0) -> Any:
    if depth > 9:
        return "…"
    if isinstance(obj, dict):
        return {k: _shape(v, k, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        keep = 30 if obj and not isinstance(obj[0], (dict, list)) else 3
        return [_shape(x, key, depth + 1) for x in obj[:keep]] + (
            [f"... ({len(obj)} elementi)"] if len(obj) > keep else []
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

    def supply(sd) -> Any:
        if sd is None:
            return None
        return {
            "dettaglio": _shape(sd.details),
            "anno_fatturati": sd.billed_year,
            "fatturati": _shape(sd.billed),
            "letture": [
                {k: (str(v) if k == "date" else v) for k, v in r.items()} for r in sd.readings[-3:]
            ],
        }

    coordinator = entry.runtime_data
    supplies = getattr(coordinator, "_supplies", None) or []
    # Per ogni bolletta solo stati, importi e tipo: servono per capire le bollette
    # "non da pagare" (sotto soglia, riportate nella successiva) e le utenze multiple.
    useful = re.compile(r"amount|importo|status|stato|pay|residu|riport|carr|type|commodity|supply|date|period",
                        re.IGNORECASE)

    def bill_summary(raw: dict) -> dict:
        return {k: _shape(v, k) for k, v in raw.items()
                if useful.search(k) and not isinstance(v, (dict, list))}

    return {
        "forniture_trovate": len(supplies),
        "forniture": [_shape(s) for s in supplies],
        "bollette_riepilogo": [bill_summary(r) for r in data.raw_bills],
        "bollette_trovate": len(data.raw_bills),
        "esempio_bollette_raw": _shape(data.raw_bills[:2]),
        "bollette_normalizzate": [
            {k: (str(v) if v is not None else None) for k, v in b.items()
             if k not in ("number", "account", "pod", "supply_key")}
            for b in data.bills[:6]
        ],
        "pagamenti": _shape(data.payments),
        "consumi_mese": _shape(data.consumption_raw),
        "luce": supply(data.luce),
        "gas": supply(data.gas),
        # Una voce per fornitura: quante bollette le sono state abbinate e cosa è stato letto
        "utenze": [
            {
                "tipo": sd.kind,
                "principale": sd is (data.luce if sd.kind == "luce" else data.gas),
                "contatore_2g": sd.has_2g,
                "addebito_automatico": sd.auto_payment,
                "bollette_abbinate": len(data.bills_of(supply=sd)),
                "consumi_fatturati": bool(sd.billed),
                "letture": len(sd.readings),
                "prezzi": sorted(k for k in (sd.prices or {}) if k not in ("bolletta",)),
                "fasce": sorted((sd.prices or {}).get("fasce") or {}),
            }
            for sd in data.supplies
        ],
        "bollette_senza_utenza": sum(1 for b in data.bills if not b.get("supply_key")),
        "2g_giorno": {"data": str(data.m2g_day_date), "dati": _shape(data.m2g_day)},
        "2g_settimana": _shape(data.m2g_week),
        "2g_mese": _shape(data.m2g_month),
    }
