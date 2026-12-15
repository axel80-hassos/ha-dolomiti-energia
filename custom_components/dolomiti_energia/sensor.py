"""Sensori Dolomiti Energia."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import _to_number, parse_date
from .const import DOMAIN
from .coordinator import DolomitiConfigEntry, DolomitiCoordinator, DolomitiData, SupplyData

EUR = "EUR"
KWH = UnitOfEnergy.KILO_WATT_HOUR
M3 = UnitOfVolume.CUBIC_METERS
MONTHS = ["", "Gen", "Feb", "Mar", "Apr", "Mag", "Giu", "Lug", "Ago", "Set", "Ott", "Nov", "Dic"]


# ---------------------------------------------------------------------------
#  Funzioni di supporto
# ---------------------------------------------------------------------------
def _r(value: Any, digits: int = 3) -> float | None:
    if value is None:
        return None
    n = value if isinstance(value, (int, float)) else _to_number(value)
    return round(float(n), digits) if n is not None else None


def _iso(d) -> str | None:
    return d.isoformat() if d else None


def _bill_attrs(bill: dict | None) -> dict[str, Any]:
    if not bill:
        return {}
    return {
        "numero": bill["number"],
        "periodo": bill["period"],
        "periodo_dal": _iso(bill.get("period_from")),
        "periodo_al": _iso(bill.get("period_to")),
        "scadenza": _iso(bill["due_date"]),
        "emissione": _iso(bill["issue_date"]),
        "stato": bill["status"],
        "pagata": bill["paid"],
        "fornitura": bill["commodity"],
    }


def _amount(bill: dict | None) -> float | None:
    return bill["amount"] if bill else None


def _kwh(d: DolomitiData, which: str) -> float | None:
    month = d.consumption(which)
    return _r(month.get("total")) if month else None


def _kwh_attrs(d: DolomitiData, which: str) -> dict[str, Any]:
    month = d.consumption(which)
    if not month:
        return {}
    return {"mese": month.get("month"), "dal_giorno": month.get("firstDay"), "al_giorno": month.get("lastDay")}


def _monthly_attrs(sd: SupplyData | None, band: str = "total") -> dict[str, Any]:
    if not sd:
        return {}
    attrs = {
        "anno": sd.billed_year,
        "media_mensile": _r(sd.billed.get("average")),
        "mesi": {MONTHS[m]: _r(c.get(band)) for m, c in sorted(sd.monthly.items())},
    }
    if sd.billed_prev:
        attrs |= {
            "anno_precedente": sd.billed_prev_year,
            "totale_anno_precedente": _r(sd.billed_prev.get(band)),
            "mesi_anno_precedente": {MONTHS[m]: _r(c.get(band)) for m, c in sorted(sd.monthly_prev.items())},
        }
    return attrs


def _last_month_value(sd: SupplyData | None) -> float | None:
    return _r(sd.last_month.get("total")) if sd and sd.last_month else None


def _last_month_attrs(sd: SupplyData | None) -> dict[str, Any]:
    if not sd or not sd.last_month:
        return {}
    c = sd.last_month
    attrs = {"mese": c.get("descMonth"), "media_giornaliera": _r(c.get("average"))}
    if sd.kind == "luce":
        attrs |= {"f1": _r(c.get("f1")), "f2": _r(c.get("f2")), "f3": _r(c.get("f3"))}
    return attrs


def _reading(sd: SupplyData | None, band: str) -> float | None:
    if not sd or not sd.last_reading:
        return None
    if band == "totale":
        return _r(sum(sd.last_reading.get(b, 0) for b in ("f1", "f2", "f3")), 0)
    return _r(sd.last_reading.get(band), 0)


def _reading_attrs(sd: SupplyData | None) -> dict[str, Any]:
    if not sd or not sd.last_reading:
        return {}
    last = sd.last_reading
    return {
        "data_lettura": _iso(last["date"]),
        "tipo": "rilevata" if last.get("type") == "ACTUAL_READING" else last.get("type"),
        "storico": {r["date"].strftime("%d/%m"): r.get("f0") or sum(r.get(b, 0) for b in ("f1", "f2", "f3"))
                    for r in sd.readings},
    }


def _gas_kwh(d: DolomitiData) -> float | None:
    gas = d.gas
    if not gas:
        return None
    smc = gas.billed_total("total")
    pcs = _to_number(gas.detail("calorificPower"))
    return round(smc * pcs / 3.6, 1) if smc is not None and pcs else None


def _detail_date(sd: SupplyData | None, key: str):
    return parse_date(sd.detail(key)) if sd else None


def _contract_attrs(sd: SupplyData | None) -> dict[str, Any]:
    if not sd:
        return {}
    keys = {
        "offerStartDate": "inizio_offerta",
        "offerEndDate": "fine_offerta",
        "supplyStatus": "stato_fornitura",
        "billStatus": "stato_pagamenti",
        "rate": "tariffa",
        "paymentMethod": "pagamento",
        "billSendMethod": "invio_bolletta",
        "reducedVat": "iva",
        "useType": "uso",
        "voltagePhase": "tensione",
        "conversionCoefficient": "coefficiente_conversione",
        "calorificPower": "potere_calorifico",
        "lastConsumptionDate": "ultimo_dato_consumi",
    }
    return {name: sd.detail(key) for key, name in keys.items() if sd.detail(key) is not None}


def _m2g(d: DolomitiData, section: str, key: str) -> Any:
    return getattr(d, section, {}).get(key) if getattr(d, section, None) else None


def _day_attrs(d: DolomitiData) -> dict[str, Any]:
    if not d.m2g_day:
        return {}
    return {
        "data": _iso(d.m2g_day_date),
        "orari": {f"{int(h['hour']):02d}": _r(h.get("total")) for h in d.m2g_day.get("hourlyConsumptions") or []},
        "picco_potenza_kw": _r(d.m2g_day.get("powerPeak")),
        "fascia_picco": d.m2g_day.get("rangePeakPower"),
    }


def _week_attrs(d: DolomitiData) -> dict[str, Any]:
    if not d.m2g_week:
        return {}
    return {
        "giorni": {g.get("label"): _r(g.get("total")) for g in d.m2g_week.get("dailyConsumptions") or []},
        "media_giornaliera": _r(d.m2g_week.get("dailyAverage")),
        "picco_potenza_kw": _r(d.m2g_week.get("powerPeak")),
    }


def _month2g_attrs(d: DolomitiData) -> dict[str, Any]:
    if not d.m2g_month:
        return {}
    return {
        "giorni": {f"{int(g['day']):02d}": _r(g.get("total")) for g in d.m2g_month.get("dailyConsumptions") or []},
        "picco_potenza_kw": _r(d.m2g_month.get("powerPeak")),
        "fascia_picco": d.m2g_month.get("rangePeakPower"),
    }


def _due_attrs(d: DolomitiData, bill: dict | None) -> dict[str, Any]:
    if not bill:
        return {}
    sd = d.supply_by_key(bill.get("supply_key") or "")
    attrs = _bill_attrs(bill) | {"importo": bill["amount"]}
    if sd is not None:
        attrs["addebito_automatico"] = sd.auto_payment
        if len(d.supplies) > 1:
            attrs["utenza"] = sd.label
    return attrs


def _payments_attrs(d: DolomitiData) -> dict[str, Any]:
    p = d.payments or {}
    return {
        "bollette": len(d.unpaid),
        "pagamenti_scaduti": p.get("expired"),
        "pagamenti_in_scadenza": p.get("expiring"),
        "rateizzazioni": p.get("inInstallments"),
    }


_STATI = {"PAYED": "Pagata", "PAID": "Pagata", "NOT_PAYED": "Da pagare", "EXPIRED": "Scaduta"}


def _utenza(d: DolomitiData, bill: dict) -> dict[str, Any]:
    """Con più utenze dello stesso tipo, a quale appartiene la bolletta."""
    if not d.is_multi(bill["commodity"] or ""):
        return {}
    sd = d.supply_by_key(bill.get("supply_key") or "")
    return {"utenza": sd.label if sd else None, "utenza_id": sd.key if sd else None}


def _history_attrs(d: DolomitiData) -> dict[str, Any]:
    """Elenco completo delle bollette per la card dello storico."""
    bollette, anni = [], {}
    carried = d.carried_over
    for b in d.bills:
        riportata = str(b["number"]) in carried
        ref = b["issue_date"] or b["due_date"]
        anno = ref.year if ref else None
        stato = _STATI.get(str(b["status"]).upper(), "Pagata" if b["paid"] else "Da pagare")
        bollette.append({
            "numero": b["number"],
            "fornitura": b["commodity"],
            "periodo": b["period"],
            "anno": anno,
            "emissione": _iso(b["issue_date"]),
            "scadenza": _iso(b["due_date"]),
            "importo": b["amount"],
            "stato": stato,
            "pagata": b["paid"],
            "riportata": riportata,
            **_utenza(d, b),
        })
        if anno and not riportata:
            t = anni.setdefault(str(anno), {"luce": 0.0, "gas": 0.0, "totale": 0.0, "numero": 0})
            t[b["commodity"] or "altro"] = round(t.get(b["commodity"] or "altro", 0) + (b["amount"] or 0), 2)
            t["totale"] = round(t["totale"] + (b["amount"] or 0), 2)
            t["numero"] += 1
    utenze = [{"id": sd.key, "nome": sd.label, "fornitura": sd.kind} for sd in d.supplies]
    return {"bollette": bollette, "anni": anni, "utenze": utenze}


def _price_attrs(d: DolomitiData, kind: str) -> dict[str, Any]:
    return _price_attrs_of(d.prices.get(kind))


def _price_attrs_of(p: dict | None) -> dict[str, Any]:
    if not p:
        return {}
    return {
        "dalla_bolletta": p.get("periodo"),
        "emissione": _iso(p.get("emissione")),
        "prezzo_consumi_senza_iva": p.get("prezzo_consumi"),
        "imposte_per_unita": p.get("imposte"),
        "iva_percento": p.get("iva"),
        "quota_fissa_mese_iva_inclusa": p.get("quota_fissa_mese"),
        "prezzo_medio_tutto_compreso": p.get("prezzo_medio"),
        "nota": "costo variabile = consumi + imposte, IVA inclusa (senza quote fisse)",
    } | ({"costo_per_fascia": p["fasce"]} if p.get("fasce") else {})


def _band(d: DolomitiData, band: str) -> float | None:
    return ((d.prices.get("luce") or {}).get("fasce") or {}).get(band)


_BAND_INFO = {
    "F1": "lun-ven 8-19",
    "F2": "lun-ven 7-8 e 19-23, sabato 7-23",
    "F3": "notte 23-7, domenica e festivi",
    "F23": "lun-ven 19-8, sabato, domenica e festivi",
}


# ---------------------------------------------------------------------------
#  Descrizioni dei sensori
# ---------------------------------------------------------------------------
@dataclass(frozen=True, kw_only=True)
class DolomitiSensorDescription(SensorEntityDescription):
    value_fn: Callable[[DolomitiData], Any]
    attrs_fn: Callable[[DolomitiData], dict[str, Any]] = lambda d: {}
    exists_fn: Callable[[DolomitiData], bool] = lambda d: True


def _money(key: str, icon: str, value_fn, attrs_fn=lambda d: {}, **kw) -> DolomitiSensorDescription:
    return DolomitiSensorDescription(
        key=key, translation_key=key, device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=EUR, icon=icon, value_fn=value_fn, attrs_fn=attrs_fn, **kw,
    )


def _energy(key: str, icon: str, value_fn, attrs_fn=lambda d: {}, total=False, **kw) -> DolomitiSensorDescription:
    return DolomitiSensorDescription(
        key=key, translation_key=key, device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING if total else None,
        native_unit_of_measurement=KWH, icon=icon, value_fn=value_fn, attrs_fn=attrs_fn, **kw,
    )


def _gas(key: str, icon: str, value_fn, attrs_fn=lambda d: {}, total=False, **kw) -> DolomitiSensorDescription:
    return DolomitiSensorDescription(
        key=key, translation_key=key, device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.TOTAL_INCREASING if total else None,
        native_unit_of_measurement=M3, icon=icon, value_fn=value_fn, attrs_fn=attrs_fn, **kw,
    )


def _has_luce(d: DolomitiData) -> bool:
    return d.luce is not None


def _has_gas(d: DolomitiData) -> bool:
    return d.gas is not None


def _has_2g(d: DolomitiData) -> bool:
    return bool(d.luce and d.luce.detail("meterType2G"))


SENSORS: tuple[DolomitiSensorDescription, ...] = (
    # ------------------------- Bollette -------------------------
    _money("ultima_bolletta", "mdi:file-document-outline",
           lambda d: _amount(d.last_bill()), lambda d: _bill_attrs(d.last_bill())),
    _money("ultima_bolletta_luce", "mdi:flash",
           lambda d: _amount(d.last_bill("luce")), lambda d: _bill_attrs(d.last_bill("luce"))),
    _money("ultima_bolletta_gas", "mdi:fire",
           lambda d: _amount(d.last_bill("gas")), lambda d: _bill_attrs(d.last_bill("gas"))),
    _money("da_pagare", "mdi:cash-clock", lambda d: d.unpaid_total, _payments_attrs),
    DolomitiSensorDescription(
        key="bollette_non_pagate", translation_key="bollette_non_pagate",
        icon="mdi:alert-circle-outline", value_fn=lambda d: len(d.unpaid),
    ),
    DolomitiSensorDescription(
        key="prossima_scadenza", translation_key="prossima_scadenza",
        device_class=SensorDeviceClass.DATE, icon="mdi:calendar-alert",
        value_fn=lambda d: (d.next_due() or {}).get("due_date"),
        attrs_fn=lambda d: _due_attrs(d, d.next_due()),
    ),
    DolomitiSensorDescription(
        key="prossima_scadenza_luce", translation_key="prossima_scadenza_luce",
        device_class=SensorDeviceClass.DATE, icon="mdi:calendar-alert",
        value_fn=lambda d: (d.next_due("luce") or {}).get("due_date"),
        attrs_fn=lambda d: _due_attrs(d, d.next_due("luce")),
        exists_fn=lambda d: _has_luce(d) or bool(d.bills_of(commodity="luce")),
    ),
    DolomitiSensorDescription(
        key="prossima_scadenza_gas", translation_key="prossima_scadenza_gas",
        device_class=SensorDeviceClass.DATE, icon="mdi:calendar-alert",
        value_fn=lambda d: (d.next_due("gas") or {}).get("due_date"),
        attrs_fn=lambda d: _due_attrs(d, d.next_due("gas")),
        exists_fn=lambda d: _has_gas(d) or bool(d.bills_of(commodity="gas")),
    ),
    _money("fatturato_anno", "mdi:sigma", lambda d: d.year_total(dt_util.now().year),
           lambda d: {"bollette_totali_scaricate": len(d.bills)}),
    _money("spesa_luce_anno", "mdi:flash", lambda d: d.year_total(dt_util.now().year, "luce")),
    _money("spesa_gas_anno", "mdi:fire", lambda d: d.year_total(dt_util.now().year, "gas")),
    _money("costo_medio_luce", "mdi:chart-line", lambda d: d.monthly_cost("luce"),
           lambda d: {"calcolo": "media al mese, ultimi 12 mesi"}),
    _money("costo_medio_gas", "mdi:chart-line", lambda d: d.monthly_cost("gas"),
           lambda d: {"calcolo": "media al mese, ultimi 12 mesi"}),

    DolomitiSensorDescription(
        key="storico_bollette", translation_key="storico_bollette",
        icon="mdi:file-document-multiple-outline",
        value_fn=lambda d: len(d.bills), attrs_fn=_history_attrs,
    ),

    # ---------------------- Luce: contatore 2G ----------------------
    _energy("consumo_luce_mese", "mdi:flash-outline",
            lambda d: _kwh(d, "currentMonth"),
            lambda d: _kwh_attrs(d, "currentMonth") | _month2g_attrs(d), total=True),
    _energy("consumo_luce_mese_precedente", "mdi:history",
            lambda d: _kwh(d, "previousMonth"), lambda d: _kwh_attrs(d, "previousMonth")),
    _energy("luce_consumo_giorno", "mdi:calendar-today",
            lambda d: _r(_m2g(d, "m2g_day", "total")), _day_attrs, exists_fn=_has_2g),
    _energy("luce_consumo_settimana", "mdi:calendar-week",
            lambda d: _r(_m2g(d, "m2g_week", "total")), _week_attrs, exists_fn=_has_2g),
    _energy("luce_media_giornaliera", "mdi:chart-bell-curve",
            lambda d: _r(_m2g(d, "m2g_month", "dailyAverage")),
            lambda d: {"periodo": "mese corrente"}, exists_fn=_has_2g),
    DolomitiSensorDescription(
        key="luce_picco_giorno", translation_key="luce_picco_giorno",
        device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.KILO_WATT,
        icon="mdi:flash-alert", value_fn=lambda d: _r(_m2g(d, "m2g_day", "powerPeak")),
        attrs_fn=lambda d: {"data": _iso(d.m2g_day_date), "fascia": _m2g(d, "m2g_day", "rangePeakPower")},
        exists_fn=_has_2g,
    ),
    DolomitiSensorDescription(
        key="luce_picco_mese", translation_key="luce_picco_mese",
        device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.KILO_WATT,
        icon="mdi:flash-alert-outline", value_fn=lambda d: _r(_m2g(d, "m2g_month", "powerPeak")),
        attrs_fn=lambda d: {"fascia": _m2g(d, "m2g_month", "rangePeakPower")},
        exists_fn=_has_2g,
    ),

    # ---------------------- Luce: fatturati e letture ----------------------
    _energy("luce_consumo_anno", "mdi:lightning-bolt",
            lambda d: d.luce.billed_total("total") if d.luce else None,
            lambda d: _monthly_attrs(d.luce), exists_fn=_has_luce),
    _energy("luce_consumo_ultimo_mese", "mdi:lightning-bolt-outline",
            lambda d: _last_month_value(d.luce), lambda d: _last_month_attrs(d.luce), exists_fn=_has_luce),
    _energy("luce_f1_anno", "mdi:numeric-1-box",
            lambda d: d.luce.billed_total("f1") if d.luce else None,
            lambda d: _monthly_attrs(d.luce, "f1") | {"fascia": "lun-ven 8-19"}, exists_fn=_has_luce),
    _energy("luce_f2_anno", "mdi:numeric-2-box",
            lambda d: d.luce.billed_total("f2") if d.luce else None,
            lambda d: _monthly_attrs(d.luce, "f2") | {"fascia": "lun-ven 7-8 e 19-23, sab 7-23"}, exists_fn=_has_luce),
    _energy("luce_f3_anno", "mdi:numeric-3-box",
            lambda d: d.luce.billed_total("f3") if d.luce else None,
            lambda d: _monthly_attrs(d.luce, "f3") | {"fascia": "notte, domenica e festivi"}, exists_fn=_has_luce),
    _energy("lettura_luce_totale", "mdi:meter-electric",
            lambda d: _reading(d.luce, "totale"), lambda d: _reading_attrs(d.luce), total=True, exists_fn=_has_luce),
    _energy("lettura_luce_f1", "mdi:meter-electric-outline", lambda d: _reading(d.luce, "f1"),
            lambda d: _reading_attrs(d.luce), total=True, exists_fn=_has_luce, entity_registry_enabled_default=False),
    _energy("lettura_luce_f2", "mdi:meter-electric-outline", lambda d: _reading(d.luce, "f2"),
            lambda d: _reading_attrs(d.luce), total=True, exists_fn=_has_luce, entity_registry_enabled_default=False),
    _energy("lettura_luce_f3", "mdi:meter-electric-outline", lambda d: _reading(d.luce, "f3"),
            lambda d: _reading_attrs(d.luce), total=True, exists_fn=_has_luce, entity_registry_enabled_default=False),

    # ------------------------- Gas -------------------------
    _gas("consumo_gas_anno", "mdi:fire",
         lambda d: d.gas.billed_total("total") if d.gas else None,
         lambda d: _monthly_attrs(d.gas) | {"unita_portale": "Smc"}, exists_fn=_has_gas),
    _gas("consumo_gas_ultimo_mese", "mdi:fire-circle",
         lambda d: _last_month_value(d.gas), lambda d: _last_month_attrs(d.gas), exists_fn=_has_gas),
    _gas("lettura_contatore_gas", "mdi:meter-gas",
         lambda d: _reading(d.gas, "f0"), lambda d: _reading_attrs(d.gas), total=True, exists_fn=_has_gas),
    _energy("gas_kwh_anno", "mdi:fire-alert", _gas_kwh,
            lambda d: {"formula": "Smc x potere calorifico / 3,6",
                       "potere_calorifico": d.gas.detail("calorificPower") if d.gas else None},
            exists_fn=_has_gas),

    # ------------------------- Prezzi (dal PDF dell'ultima bolletta) -------------------------
    DolomitiSensorDescription(
        key="luce_prezzo_variabile", translation_key="luce_prezzo_variabile",
        native_unit_of_measurement="EUR/kWh", suggested_display_precision=4, icon="mdi:cash-plus",
        value_fn=lambda d: (d.prices.get("luce") or {}).get("costo_variabile"),
        attrs_fn=lambda d: _price_attrs(d, "luce") | {"storico": d.price_series("luce")}, exists_fn=_has_luce,
    ),
    DolomitiSensorDescription(
        key="luce_quota_fissa", translation_key="luce_quota_fissa",
        device_class=SensorDeviceClass.MONETARY, native_unit_of_measurement=EUR, icon="mdi:cash-lock",
        value_fn=lambda d: (d.prices.get("luce") or {}).get("quota_fissa_mese"),
        attrs_fn=lambda d: _price_attrs(d, "luce"), exists_fn=_has_luce,
    ),
    DolomitiSensorDescription(
        key="luce_prezzo_medio", translation_key="luce_prezzo_medio",
        native_unit_of_measurement="EUR/kWh", suggested_display_precision=4, icon="mdi:cash-multiple",
        value_fn=lambda d: (d.prices.get("luce") or {}).get("prezzo_medio"),
        attrs_fn=lambda d: _price_attrs(d, "luce"), exists_fn=_has_luce,
    ),
    *(
        DolomitiSensorDescription(
            key=f"luce_costo_{band.lower()}", translation_key=f"luce_costo_{band.lower()}",
            native_unit_of_measurement="EUR/kWh", suggested_display_precision=4, icon="mdi:cash-clock",
            value_fn=lambda d, band=band: _band(d, band),
            attrs_fn=lambda d, band=band: {"fascia": _BAND_INFO[band],
                                           "dalla_bolletta": (d.prices.get("luce") or {}).get("periodo")},
            exists_fn=lambda d, band=band: _band(d, band) is not None,
        )
        for band in ("F1", "F2", "F3", "F23")
    ),
    DolomitiSensorDescription(
        key="gas_prezzo_variabile", translation_key="gas_prezzo_variabile",
        native_unit_of_measurement="EUR/m³", suggested_display_precision=4, icon="mdi:cash-plus",
        value_fn=lambda d: (d.prices.get("gas") or {}).get("costo_variabile"),
        attrs_fn=lambda d: _price_attrs(d, "gas") | {"storico": d.price_series("gas")}, exists_fn=_has_gas,
    ),
    DolomitiSensorDescription(
        key="gas_quota_fissa", translation_key="gas_quota_fissa",
        device_class=SensorDeviceClass.MONETARY, native_unit_of_measurement=EUR, icon="mdi:cash-lock",
        value_fn=lambda d: (d.prices.get("gas") or {}).get("quota_fissa_mese"),
        attrs_fn=lambda d: _price_attrs(d, "gas"), exists_fn=_has_gas,
    ),
    DolomitiSensorDescription(
        key="gas_prezzo_medio", translation_key="gas_prezzo_medio",
        native_unit_of_measurement="EUR/m³", suggested_display_precision=4, icon="mdi:cash-multiple",
        value_fn=lambda d: (d.prices.get("gas") or {}).get("prezzo_medio"),
        attrs_fn=lambda d: _price_attrs(d, "gas"), exists_fn=_has_gas,
    ),

    # ------------------------- Contratti -------------------------
    DolomitiSensorDescription(
        key="luce_offerta", translation_key="luce_offerta", icon="mdi:file-sign",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.luce.detail("offerName") if d.luce else None,
        attrs_fn=lambda d: _contract_attrs(d.luce), exists_fn=_has_luce,
    ),
    DolomitiSensorDescription(
        key="gas_offerta", translation_key="gas_offerta", icon="mdi:file-sign",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.gas.detail("offerName") if d.gas else None,
        attrs_fn=lambda d: _contract_attrs(d.gas), exists_fn=_has_gas,
    ),
    DolomitiSensorDescription(
        key="luce_scadenza_offerta", translation_key="luce_scadenza_offerta",
        device_class=SensorDeviceClass.DATE, icon="mdi:calendar-end",
        value_fn=lambda d: _detail_date(d.luce, "offerEndDate"),
        attrs_fn=lambda d: {"inizio": _iso(_detail_date(d.luce, "offerStartDate"))}, exists_fn=_has_luce,
    ),
    DolomitiSensorDescription(
        key="gas_scadenza_offerta", translation_key="gas_scadenza_offerta",
        device_class=SensorDeviceClass.DATE, icon="mdi:calendar-end",
        value_fn=lambda d: _detail_date(d.gas, "offerEndDate"),
        attrs_fn=lambda d: {"inizio": _iso(_detail_date(d.gas, "offerStartDate"))}, exists_fn=_has_gas,
    ),
    DolomitiSensorDescription(
        key="luce_potenza_contrattuale", translation_key="luce_potenza_contrattuale",
        device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.KILO_WATT,
        icon="mdi:gauge", entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: _r(d.luce.detail("powerContract"), 2) if d.luce else None, exists_fn=_has_luce,
    ),
    DolomitiSensorDescription(
        key="luce_potenza_disponibile", translation_key="luce_potenza_disponibile",
        device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.KILO_WATT,
        icon="mdi:gauge-full", entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: _r(d.luce.detail("powerAvailable"), 2) if d.luce else None,
        attrs_fn=lambda d: {"tensione": d.luce.detail("voltagePhase") if d.luce else None}, exists_fn=_has_luce,
    ),
)


# ---------------------------------------------------------------------------
#  Sensori per singola utenza (solo con più forniture dello stesso tipo)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, kw_only=True)
class SupplySensorDescription(SensorEntityDescription):
    value_fn: Callable[[SupplyData, DolomitiData], Any]
    attrs_fn: Callable[[SupplyData, DolomitiData], dict[str, Any]] = lambda sd, d: {}
    exists_fn: Callable[[SupplyData, DolomitiData], bool] = lambda sd, d: True


def _sd_price(sd: SupplyData, key: str) -> Any:
    return (sd.prices or {}).get(key)


def _supply_sensors(kind: str) -> tuple[SupplySensorDescription, ...]:
    luce = kind == "luce"
    unit = KWH if luce else M3
    volume = dict(device_class=SensorDeviceClass.ENERGY if luce else SensorDeviceClass.GAS,
                  native_unit_of_measurement=unit)
    money = dict(device_class=SensorDeviceClass.MONETARY, native_unit_of_measurement=EUR)
    is_2g = lambda sd, d: sd.has_2g  # noqa: E731
    sensors = [
        SupplySensorDescription(
            key="ultima_bolletta", translation_key="utenza_ultima_bolletta", icon="mdi:file-document-outline",
            value_fn=lambda sd, d: _amount(d.last_bill(supply=sd)),
            attrs_fn=lambda sd, d: _bill_attrs(d.last_bill(supply=sd)), **money,
        ),
        SupplySensorDescription(
            key="prossima_scadenza", translation_key="utenza_prossima_scadenza", icon="mdi:calendar-alert",
            device_class=SensorDeviceClass.DATE,
            value_fn=lambda sd, d: (d.next_due(supply=sd) or {}).get("due_date"),
            attrs_fn=lambda sd, d: _due_attrs(d, d.next_due(supply=sd)),
        ),
        SupplySensorDescription(
            key="spesa_anno", translation_key="utenza_spesa_anno", icon="mdi:sigma",
            value_fn=lambda sd, d: d.year_total(dt_util.now().year, supply=sd), **money,
        ),
        SupplySensorDescription(
            key="costo_medio", translation_key="utenza_costo_medio", icon="mdi:chart-line",
            value_fn=lambda sd, d: d.monthly_cost(supply=sd),
            attrs_fn=lambda sd, d: {"calcolo": "media al mese, ultimi 12 mesi"}, **money,
        ),
        SupplySensorDescription(
            key="consumo_anno", translation_key="utenza_consumo_anno",
            icon="mdi:lightning-bolt" if luce else "mdi:fire",
            value_fn=lambda sd, d: sd.billed_total("total"),
            attrs_fn=lambda sd, d: _monthly_attrs(sd), **volume,
        ),
        SupplySensorDescription(
            key="consumo_ultimo_mese", translation_key="utenza_consumo_ultimo_mese",
            icon="mdi:lightning-bolt-outline" if luce else "mdi:fire-circle",
            value_fn=lambda sd, d: _last_month_value(sd),
            attrs_fn=lambda sd, d: _last_month_attrs(sd), **volume,
        ),
        SupplySensorDescription(
            key="lettura", translation_key="utenza_lettura", icon="mdi:meter-electric" if luce else "mdi:meter-gas",
            state_class=SensorStateClass.TOTAL_INCREASING,
            value_fn=lambda sd, d: _reading(sd, "totale" if luce else "f0"),
            attrs_fn=lambda sd, d: _reading_attrs(sd), **volume,
        ),
        SupplySensorDescription(
            key="costo_unita", translation_key="utenza_costo_kwh" if luce else "utenza_costo_smc",
            native_unit_of_measurement="EUR/kWh" if luce else "EUR/m³", suggested_display_precision=4,
            icon="mdi:cash-plus",
            value_fn=lambda sd, d: _sd_price(sd, "costo_variabile"),
            attrs_fn=lambda sd, d: _price_attrs_of(sd.prices) | {"storico": d.price_series(supply=sd)},
        ),
        SupplySensorDescription(
            key="quota_fissa", translation_key="utenza_quota_fissa", icon="mdi:cash-lock",
            value_fn=lambda sd, d: _sd_price(sd, "quota_fissa_mese"), **money,
        ),
        SupplySensorDescription(
            key="offerta", translation_key="utenza_offerta", icon="mdi:file-sign",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda sd, d: sd.detail("offerName"),
            attrs_fn=lambda sd, d: _contract_attrs(sd),
        ),
        SupplySensorDescription(
            key="scadenza_offerta", translation_key="utenza_scadenza_offerta", icon="mdi:calendar-end",
            device_class=SensorDeviceClass.DATE,
            value_fn=lambda sd, d: _detail_date(sd, "offerEndDate"),
            attrs_fn=lambda sd, d: {"inizio": _iso(_detail_date(sd, "offerStartDate"))},
        ),
    ]
    if luce:
        sensors += [
            *(
                SupplySensorDescription(
                    key=f"{band}_anno", translation_key=f"utenza_{band}_anno",
                    icon=f"mdi:numeric-{band[1]}-box",
                    value_fn=lambda sd, d, band=band: sd.billed_total(band),
                    attrs_fn=lambda sd, d, band=band: _monthly_attrs(sd, band), **volume,
                )
                for band in ("f1", "f2", "f3")
            ),
            SupplySensorDescription(
                key="consumo_giorno", translation_key="utenza_consumo_giorno", icon="mdi:calendar-today",
                value_fn=lambda sd, d: _r(_m2g(sd, "m2g_day", "total")),
                attrs_fn=lambda sd, d: _day_attrs(sd), exists_fn=is_2g, **volume,
            ),
            SupplySensorDescription(
                key="consumo_settimana", translation_key="utenza_consumo_settimana", icon="mdi:calendar-week",
                value_fn=lambda sd, d: _r(_m2g(sd, "m2g_week", "total")),
                attrs_fn=lambda sd, d: _week_attrs(sd), exists_fn=is_2g, **volume,
            ),
            SupplySensorDescription(
                key="consumo_mese", translation_key="utenza_consumo_mese", icon="mdi:flash-outline",
                value_fn=lambda sd, d: _r(_m2g(sd, "m2g_month", "total")),
                attrs_fn=lambda sd, d: _month2g_attrs(sd), exists_fn=is_2g, **volume,
            ),
            SupplySensorDescription(
                key="picco_giorno", translation_key="utenza_picco_giorno", icon="mdi:flash-alert",
                device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.KILO_WATT,
                value_fn=lambda sd, d: _r(_m2g(sd, "m2g_day", "powerPeak")),
                attrs_fn=lambda sd, d: {"data": _iso(sd.m2g_day_date), "fascia": _m2g(sd, "m2g_day", "rangePeakPower")},
                exists_fn=is_2g,
            ),
            SupplySensorDescription(
                key="potenza_disponibile", translation_key="utenza_potenza_disponibile", icon="mdi:gauge-full",
                device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.KILO_WATT,
                entity_category=EntityCategory.DIAGNOSTIC,
                value_fn=lambda sd, d: _r(sd.detail("powerAvailable"), 2),
                attrs_fn=lambda sd, d: {"contrattuale_kw": _r(sd.detail("powerContract"), 2),
                                        "tensione": sd.detail("voltagePhase")},
            ),
            *(
                SupplySensorDescription(
                    key=f"costo_{band.lower()}", translation_key=f"utenza_costo_{band.lower()}",
                    native_unit_of_measurement="EUR/kWh", suggested_display_precision=4, icon="mdi:cash-clock",
                    value_fn=lambda sd, d, band=band: (_sd_price(sd, "fasce") or {}).get(band),
                    attrs_fn=lambda sd, d, band=band: {"fascia": _BAND_INFO[band]},
                    exists_fn=lambda sd, d, band=band: (_sd_price(sd, "fasce") or {}).get(band) is not None,
                )
                for band in ("F1", "F2", "F3", "F23")
            ),
        ]
    return tuple(sensors)


SUPPLY_SENSORS = {"luce": _supply_sensors("luce"), "gas": _supply_sensors("gas")}


def _supply_entities(d: DolomitiData):
    """(fornitura, descrizione) dei sensori per utenza da creare."""
    for sd in d.supplies:
        if not d.is_multi(sd.kind):
            continue
        for desc in SUPPLY_SENSORS[sd.kind]:
            if desc.exists_fn(sd, d):
                yield sd, desc


def entity_signature(d: DolomitiData | None) -> tuple:
    """Quali sensori esistono: se cambia (nuova utenza, nuove fasce...) si ricarica."""
    if d is None:
        return ()
    main = tuple(desc.key for desc in SENSORS if desc.exists_fn(d))
    per_supply = tuple((sd.key, desc.key) for sd, desc in _supply_entities(d))
    return main + per_supply


async def async_setup_entry(
    hass: HomeAssistant, entry: DolomitiConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    data = coordinator.data
    coordinator.signature = entity_signature(data)
    entities: list[SensorEntity] = [
        DolomitiSensor(coordinator, entry, desc) for desc in SENSORS if desc.exists_fn(data)
    ]
    entities += [DolomitiSupplySensor(coordinator, entry, sd, desc) for sd, desc in _supply_entities(data)]
    async_add_entities(entities)


def _account_device(entry: DolomitiConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id)},
        name="Dolomiti Energia",
        manufacturer="Dolomiti Energia",
        model="Area clienti MyDolomiti",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://mydolomiti.dolomitienergia.it",
    )


class DolomitiSensor(CoordinatorEntity[DolomitiCoordinator], SensorEntity):
    _attr_has_entity_name = True
    # Elenchi lunghi: utili alle card, inutili nello storico del database
    _unrecorded_attributes = frozenset({"bollette", "anni", "orari", "giorni", "mesi", "storico", "utenze",
                                        "mesi_anno_precedente"})
    entity_description: DolomitiSensorDescription

    def __init__(
        self,
        coordinator: DolomitiCoordinator,
        entry: DolomitiConfigEntry,
        description: DolomitiSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        self._attr_device_info = _account_device(entry)

    @property
    def native_value(self) -> Any:
        try:
            return self.entity_description.value_fn(self.coordinator.data)
        except (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        try:
            return self.entity_description.attrs_fn(self.coordinator.data)
        except (KeyError, TypeError, ValueError, AttributeError):
            return {}


class DolomitiSupplySensor(CoordinatorEntity[DolomitiCoordinator], SensorEntity):
    """Sensore di una singola utenza: un dispositivo per fornitura (es. "Luce – Via Roma 12")."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"orari", "giorni", "mesi", "storico", "mesi_anno_precedente"})
    entity_description: SupplySensorDescription

    def __init__(
        self,
        coordinator: DolomitiCoordinator,
        entry: DolomitiConfigEntry,
        sd: SupplyData,
        description: SupplySensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._key = sd.key
        self._attr_unique_id = f"{entry.unique_id}_{sd.key}_{description.key}"
        name = f"{'Luce' if sd.kind == 'luce' else 'Gas'} – {sd.label}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.unique_id}_{sd.key}")},
            name=name,
            manufacturer="Dolomiti Energia",
            model=f"Fornitura {sd.kind}" + (" (contatore 2G)" if sd.has_2g else ""),
            entry_type=DeviceEntryType.SERVICE,
            via_device=(DOMAIN, entry.unique_id),
            configuration_url="https://mydolomiti.dolomitienergia.it",
        )

    @property
    def _sd(self) -> SupplyData | None:
        return self.coordinator.data.supply_by_key(self._key) if self.coordinator.data else None

    @property
    def available(self) -> bool:
        return super().available and self._sd is not None

    @property
    def native_value(self) -> Any:
        sd = self._sd
        if sd is None:
            return None
        try:
            return self.entity_description.value_fn(sd, self.coordinator.data)
        except (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        sd = self._sd
        if sd is None:
            return {}
        try:
            return {"utenza": sd.label} | self.entity_description.attrs_fn(sd, self.coordinator.data)
        except (KeyError, TypeError, ValueError, AttributeError):
            return {"utenza": sd.label}
