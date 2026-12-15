"""Coordinator: scarica bollette, contratti, consumi e letture a intervalli regolari.

Un account MyDolomiti può avere più forniture (es. due case, o luce e gas in
indirizzi diversi): ogni fornitura ha i suoi dati in SupplyData e le bollette
vengono abbinate alla fornitura tramite il conto contrattuale (o il POD/PDR).

All'avvio vengono mostrati subito gli ultimi dati salvati su disco e
l'aggiornamento dal portale avviene in background.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    DolomitiApiError,
    DolomitiAuthError,
    DolomitiEnergiaApi,
    _to_number,
    classify_commodity,
    normalize_bill,
    parse_bill_prices,
    parse_date,
    pdf_text,
)
from .const import CARRY_OVER_THRESHOLD, DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
CACHE_FORMAT = 2  # cambia se cambia la struttura dei dati salvati
HISTORY_DAYS = 800  # storico prezzi: bollette degli ultimi ~2 anni
BACKFILL_PER_UPDATE = 4  # PDF vecchi letti a ogni aggiornamento (poi restano in archivio)


def _price_summary(prices: dict) -> dict:
    keys = ("costo_variabile", "quota_fissa_mese", "prezzo_medio", "fasce", "unita")
    return {k: prices[k] for k in keys if prices.get(k) is not None}


def _num(value: Any, digits: int = 3) -> float | None:
    n = _to_number(value) if not isinstance(value, (int, float)) else float(value)
    return round(n, digits) if n is not None else None


def _months(bill: dict) -> int:
    start, end = bill.get("period_from") or bill["period_to"], bill["period_to"]
    return (end.year - start.year) * 12 + end.month - start.month + 1


_STREET_RE = re.compile(r"^\s*([^,]+?)(?:\s*,|$)")


@dataclass
class SupplyData:
    """Dati di una fornitura (luce o gas)."""

    kind: str
    supply: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)
    billed: dict = field(default_factory=dict)
    billed_year: int | None = None
    # consumi fatturati dell'anno prima (per il confronto nei grafici)
    billed_prev: dict = field(default_factory=dict)
    billed_prev_year: int | None = None
    readings: list[dict] = field(default_factory=list)
    # contatore 2G (solo luce)
    m2g_day: dict = field(default_factory=dict)
    m2g_day_date: date | None = None
    m2g_week: dict = field(default_factory=dict)
    m2g_month: dict = field(default_factory=dict)
    # prezzi letti dal PDF dell'ultima bolletta di questa fornitura
    prices: dict = field(default_factory=dict)

    # ---- identità ----
    @property
    def account(self) -> str | None:
        return DolomitiEnergiaApi.supply_ids(self.supply)[0]

    @property
    def contract(self) -> str | None:
        return DolomitiEnergiaApi.supply_ids(self.supply)[1]

    @property
    def point(self) -> str | None:
        return DolomitiEnergiaApi.supply_ids(self.supply)[2]

    @property
    def key(self) -> str:
        """Identificativo stabile della fornitura (non contiene dati leggibili)."""
        import hashlib

        raw = self.contract or self.point or self.account or self.kind
        return hashlib.sha1(str(raw).encode()).hexdigest()[:10]

    @property
    def label(self) -> str:
        """Nome leggibile: via dell'indirizzo di fornitura, altrimenti fine del POD."""
        address = self.supply.get("supplyAddress") or self.details.get("supplyAddress") or ""
        m = _STREET_RE.match(str(address))
        if m and m.group(1).strip():
            return m.group(1).strip().title()
        point = self.point or ""
        return f"…{point[-4:]}" if point else self.kind.capitalize()

    # ---- consumi fatturati ----
    @property
    def monthly(self) -> dict[int, dict]:
        return {
            int(c["month"]): c
            for c in self.billed.get("consumptions") or []
            if isinstance(c, dict) and c.get("month") is not None
        }

    def billed_total(self, band: str = "total") -> float | None:
        return _num(self.billed.get(band)) if self.billed else None

    @property
    def monthly_prev(self) -> dict[int, dict]:
        return {
            int(c["month"]): c
            for c in self.billed_prev.get("consumptions") or []
            if isinstance(c, dict) and c.get("month") is not None
        }

    @property
    def last_month(self) -> dict | None:
        months = self.monthly
        return months[max(months)] if months else None

    # ---- letture ----
    @property
    def last_reading(self) -> dict | None:
        return self.readings[-1] if self.readings else None

    # ---- contratto ----
    def detail(self, key: str) -> Any:
        value = self.details.get(key)
        return None if value in (None, "", "-") else value

    @property
    def has_2g(self) -> bool:
        return self.kind == "luce" and bool(self.detail("meterType2G") or self.supply.get("meterType2G"))

    @property
    def auto_payment(self) -> bool | None:
        """True se la bolletta viene addebitata sul conto (RID / SEPA)."""
        method = str(self.detail("paymentMethod") or "")
        if not method:
            return None
        return bool(re.search(r"domicil|sepa|rid\b|sdd|addebit", method, re.IGNORECASE))


@dataclass
class DolomitiData:
    bills: list[dict] = field(default_factory=list)
    raw_bills: list[dict] = field(default_factory=list)
    consumption_raw: Any = None  # mese corrente / precedente della fornitura preferita (2G)
    payments: dict = field(default_factory=dict)
    supplies: list[SupplyData] = field(default_factory=list)
    # prezzi letti dai PDF di ogni bolletta: {numero bolletta: {...}}
    price_history: dict[str, dict] = field(default_factory=dict)

    # ---- forniture ----
    def supplies_of(self, kind: str) -> list[SupplyData]:
        return [s for s in self.supplies if s.kind == kind]

    def _primary(self, kind: str) -> SupplyData | None:
        same = self.supplies_of(kind)
        return same[0] if same else None

    @property
    def luce(self) -> SupplyData | None:
        """Fornitura luce principale (la prima): usata dai sensori storici."""
        return self._primary("luce")

    @property
    def gas(self) -> SupplyData | None:
        return self._primary("gas")

    def is_multi(self, kind: str) -> bool:
        return len(self.supplies_of(kind)) > 1

    def supply_by_key(self, key: str) -> SupplyData | None:
        return next((s for s in self.supplies if s.key == key), None)

    # compatibilità: contatore 2G e prezzi della fornitura principale
    @property
    def m2g_day(self) -> dict:
        return self.luce.m2g_day if self.luce else {}

    @property
    def m2g_day_date(self) -> date | None:
        return self.luce.m2g_day_date if self.luce else None

    @property
    def m2g_week(self) -> dict:
        return self.luce.m2g_week if self.luce else {}

    @property
    def m2g_month(self) -> dict:
        return self.luce.m2g_month if self.luce else {}

    @property
    def prices(self) -> dict:
        return {k: s.prices for k in ("luce", "gas") if (s := self._primary(k)) and s.prices}

    # ---- bollette ----
    def bills_of(self, supply: SupplyData | None = None, commodity: str | None = None) -> list[dict]:
        if supply is not None:
            return [b for b in self.bills if b.get("supply_key") == supply.key]
        return [b for b in self.bills if commodity is None or b["commodity"] == commodity]

    def last_bill(self, commodity: str | None = None, supply: SupplyData | None = None) -> dict | None:
        if supply is None and commodity and self.is_multi(commodity):
            # Più utenze dello stesso tipo: "ultima bolletta luce" è quella della principale
            supply = self._primary(commodity)
        bills = self.bills_of(supply, commodity)
        return bills[0] if bills else None

    @property
    def unpaid(self) -> list[dict]:
        return [b for b in self.bills if not b["paid"]]

    @property
    def unpaid_total(self) -> float:
        return round(sum(b["amount"] or 0 for b in self.unpaid), 2)

    def next_due(self, commodity: str | None = None, supply: SupplyData | None = None) -> dict | None:
        """Prima bolletta con scadenza da oggi in poi.

        Si guarda la data e non lo stato: con l'addebito automatico (RID/SEPA) il
        portale segna spesso la bolletta come pagata appena emessa, ma l'addebito
        avviene alla scadenza. Le bollette sotto soglia riportate nella successiva
        non contano.
        """
        today = dt_util.now().date()
        carried = self.carried_over
        upcoming = [
            b for b in self.bills_of(supply, commodity)
            if b["due_date"] and b["due_date"] >= today and str(b["number"]) not in carried
        ]
        return min(upcoming, key=lambda b: b["due_date"]) if upcoming else None

    @property
    def carried_over(self) -> set[str]:
        """Numeri delle bollette sotto soglia riportate nella successiva.

        Il portale non le distingue: si riconoscono dall'importo. Una bolletta conta
        come riportata solo se della stessa fornitura ne esiste già una successiva,
        che ne comprende l'importo; l'ultima resta nel conto finché non arriva l'altra.
        """
        carried: set[str] = set()
        groups: dict[str, list[dict]] = {}
        for b in self.bills:
            if b["issue_date"] or b["due_date"]:
                groups.setdefault(b.get("supply_key") or b["commodity"] or "", []).append(b)
        for same in groups.values():
            same.sort(key=lambda b: b["issue_date"] or b["due_date"])
            for bill, nxt in zip(same, same[1:]):
                amount = bill["amount"]
                if amount is not None and 0 < amount < CARRY_OVER_THRESHOLD and nxt and bill["number"]:
                    carried.add(str(bill["number"]))
        return carried

    def is_carried_over(self, bill: dict) -> bool:
        return str(bill.get("number")) in self.carried_over

    def year_total(self, year: int, commodity: str | None = None, supply: SupplyData | None = None) -> float:
        total = 0.0
        carried = self.carried_over
        for b in self.bills_of(supply, commodity):
            if str(b["number"]) in carried:
                continue
            ref: date | None = b["issue_date"] or b["due_date"]
            if ref and ref.year == year:
                total += b["amount"] or 0
        return round(total, 2)

    def monthly_cost(self, commodity: str | None = None, supply: SupplyData | None = None) -> float | None:
        """Costo medio al mese negli ultimi 12 mesi (in base ai periodi fatturati).

        Con più utenze dello stesso tipo è la spesa mensile complessiva.
        """
        limit = dt_util.now().date() - timedelta(days=365)
        carried = self.carried_over
        groups: dict[str, tuple[float, int]] = {}
        for b in self.bills_of(supply, commodity):
            if not b.get("period_to") or b["period_to"] < limit:
                continue
            key = b.get("supply_key") or ""
            amount, months = groups.get(key, (0.0, 0))
            months += _months(b)
            if str(b["number"]) not in carried:  # importo già compreso nella successiva
                amount += b["amount"] or 0
            groups[key] = (amount, months)
        values = [a / m for a, m in groups.values() if m]
        return round(sum(values), 2) if values else None

    def price_series(self, commodity: str | None = None, supply: SupplyData | None = None) -> list[dict]:
        """Prezzi bolletta per bolletta (dal più vecchio), per i grafici dell'andamento."""
        if supply is None and commodity and self.is_multi(commodity):
            supply = self._primary(commodity)
        out = []
        for b in self.bills_of(supply, commodity):
            p = self.price_history.get(str(b["number"]))
            if not p or p.get("costo_variabile") is None:
                continue
            start = b.get("period_from") or b["issue_date"]
            out.append({
                "dal": start.isoformat() if start else None,
                "periodo": b["period"],
                "costo": p.get("costo_variabile"),
                "quota_fissa": p.get("quota_fissa_mese"),
                "prezzo_medio": p.get("prezzo_medio"),
                **({"fasce": p["fasce"]} if p.get("fasce") else {}),
            })
        return sorted(out, key=lambda x: x["dal"] or "")

    # ---- consumi luce (contatore 2G, fornitura preferita) ----
    def consumption(self, which: str) -> dict | None:
        """which = currentMonth / previousMonth."""
        raw = self.consumption_raw
        if not isinstance(raw, dict):
            return None
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        value = data.get(which) if isinstance(data, dict) else None
        return value if isinstance(value, dict) else None

    # ---- salvataggio su disco ----
    def to_dict(self) -> dict:
        return _encode({
            "bills": self.bills, "raw_bills": self.raw_bills,
            "consumption_raw": self.consumption_raw, "payments": self.payments,
            "supplies": [s.__dict__ for s in self.supplies],
            "price_history": self.price_history,
        })

    @classmethod
    def from_dict(cls, raw: dict) -> DolomitiData:
        raw = _decode(raw)
        return cls(
            bills=raw["bills"], raw_bills=raw["raw_bills"],
            consumption_raw=raw.get("consumption_raw"), payments=raw.get("payments") or {},
            supplies=[SupplyData(**s) for s in raw.get("supplies") or []],
            price_history=raw.get("price_history") or {},
        )


def _encode(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return {"__dt": obj.isoformat()}
    if isinstance(obj, date):
        return {"__d": obj.isoformat()}
    if isinstance(obj, dict):
        return {str(k): _encode(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_encode(v) for v in obj]
    return obj


def _decode(obj: Any) -> Any:
    if isinstance(obj, dict):
        if set(obj) == {"__d"}:
            return date.fromisoformat(obj["__d"])
        if set(obj) == {"__dt"}:
            return datetime.fromisoformat(obj["__dt"])
        return {k: _decode(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode(v) for v in obj]
    return obj


def assign_bills(bills: list[dict], supplies: list[SupplyData]) -> None:
    """Abbina ogni bolletta alla sua fornitura: conto contrattuale, poi POD/PDR,
    poi (se c'è una sola fornitura di quel tipo) il tipo luce/gas."""
    by_account: dict[str, list[SupplyData]] = {}
    by_point = {s.point: s for s in supplies if s.point}
    for s in supplies:
        if s.account:
            by_account.setdefault(str(s.account), []).append(s)
    for b in bills:
        match: SupplyData | None = None
        if b.get("pod") and b["pod"] in by_point:
            match = by_point[b["pod"]]
        if match is None and b.get("account"):
            same = by_account.get(str(b["account"])) or []
            same_kind = [s for s in same if s.kind == b["commodity"]]
            if len(same_kind) == 1:
                match = same_kind[0]
            elif len(same) == 1:
                match = same[0]
        if match is None:
            same_kind = [s for s in supplies if s.kind == b["commodity"]]
            if len(same_kind) == 1:
                match = same_kind[0]
        b["supply_key"] = match.key if match else None


type DolomitiConfigEntry = ConfigEntry[DolomitiCoordinator]


class DolomitiCoordinator(DataUpdateCoordinator[DolomitiData]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: DolomitiEnergiaApi) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api
        self._supplies: list[dict] | None = None
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        # Sensori creati all'avvio: se cambiano (nuova fornitura, nuove fasce) si ricarica
        self.signature: tuple | None = None

    # ------------------------------ cache ----------------------------------
    async def async_load_cache(self) -> DolomitiData | None:
        """Ultimi dati salvati: permettono di avviare subito, senza aspettare il portale."""
        try:
            saved = await self._store.async_load()
        except Exception as err:  # noqa: BLE001 - file rovinato: si riparte da zero
            _LOGGER.debug("Cache non leggibile: %s", err)
            return None
        if not saved:
            return None
        self.api.import_session(saved.get("session"))
        if saved.get("format") != CACHE_FORMAT or not saved.get("data"):
            return None
        try:
            data = DolomitiData.from_dict(saved["data"])
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Cache non compatibile: %s", err)
            return None
        self._supplies = saved.get("supplies_raw")
        return data

    async def _async_save(self, data: DolomitiData) -> None:
        try:
            await self._store.async_save({
                "format": CACHE_FORMAT,
                "session": self.api.export_session(),
                "supplies_raw": self._supplies,
                "data": data.to_dict(),
            })
        except Exception as err:  # noqa: BLE001 - la cache non deve mai bloccare
            _LOGGER.debug("Cache non salvata: %s", err)

    async def async_remove_cache(self) -> None:
        await self._store.async_remove()

    # ---------------------------- aggiornamento -----------------------------
    async def _async_update_data(self) -> DolomitiData:
        try:
            await self.api.get_fiscal_code()
            raw, supplies = await asyncio.gather(self.api.get_bills_raw(), self.api.get_active_supplies())
        except DolomitiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DolomitiApiError as err:
            raise UpdateFailed(str(err)) from err

        if supplies:
            self._supplies = supplies
        sds = []
        for supply in self._supplies or []:
            kind = classify_commodity(supply.get("supplyType"))
            if kind in ("luce", "gas"):
                sds.append(SupplyData(kind=kind, supply=supply))

        bills = [normalize_bill(b) for b in raw]
        bills.sort(key=lambda b: (b["issue_date"] or b["due_date"] or date.min), reverse=True)
        assign_bills(bills, sds)
        previous = self.data
        data = DolomitiData(bills=bills, raw_bills=raw, supplies=sds,
                            price_history=dict(previous.price_history) if previous else {})

        # Le sezioni aggiuntive non devono mai bloccare le bollette: vanno in
        # parallelo e se una non risponde si tengono i suoi dati precedenti.
        steps = [("pagamenti", self._update_payments(data)),
                 ("consumi del mese", self._update_favourite(data))]
        for i, sd in enumerate(sds, 1):  # niente indirizzi nei log
            steps.append((f"fornitura {i} ({sd.kind})", self._update_supply(sd, previous)))
        results = await asyncio.gather(*(s for _, s in steps), return_exceptions=True)
        for (name, _), result in zip(steps, results):
            if isinstance(result, DolomitiAuthError):
                raise ConfigEntryAuthFailed(str(result)) from result
            if isinstance(result, BaseException):
                if not isinstance(result, (DolomitiApiError, ValueError, KeyError, TypeError,
                                           AttributeError, TimeoutError)):
                    _LOGGER.exception("Errore inatteso (%s)", name, exc_info=result)
                else:
                    _LOGGER.warning("Dati %s non disponibili: %s", name, result)

        # PDF e prezzi dopo le forniture (servono le bollette già abbinate)
        try:
            await self._update_prices(data, previous)
        except DolomitiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except (DolomitiApiError, ValueError, KeyError, TypeError, AttributeError, TimeoutError) as err:
            _LOGGER.warning("Prezzi dalle bollette non disponibili: %s", err)

        await self._async_save(data)
        return data

    @staticmethod
    def _old(previous: DolomitiData | None, sd: SupplyData) -> SupplyData | None:
        return previous.supply_by_key(sd.key) if previous else None

    async def _update_payments(self, data: DolomitiData) -> None:
        try:
            data.payments = await self.api.get_payments()
        except DolomitiApiError:
            data.payments = (self.data.payments if self.data else {}) or {}
            raise

    async def _update_favourite(self, data: DolomitiData) -> None:
        data.consumption_raw = await self.api.get_favourite_consumption_raw()
        if data.consumption_raw is None and self.data:
            data.consumption_raw = self.data.consumption_raw

    async def _update_supply(self, sd: SupplyData, previous: DolomitiData | None) -> None:
        """Contratto, consumi fatturati, letture e contatore 2G di una fornitura."""
        old = self._old(previous, sd)
        year = dt_util.now().year

        async def billed() -> None:
            current, previous = await asyncio.gather(
                self.api.get_billed_consumption(sd.supply, year),
                self.api.get_billed_consumption(sd.supply, year - 1),
            )
            if current.get("consumptions"):
                sd.billed, sd.billed_year = current, year
                sd.billed_prev, sd.billed_prev_year = previous, year - 1
            else:  # a inizio anno: si mostra l'anno precedente
                sd.billed, sd.billed_year = previous, year - 1
                if old and old.billed_year == year - 2:
                    sd.billed_prev, sd.billed_prev_year = old.billed, old.billed_year
                else:
                    sd.billed_prev = await self.api.get_billed_consumption(sd.supply, year - 2)
                    sd.billed_prev_year = year - 2

        async def readings() -> None:
            sd.readings = await self.api.get_meter_reads(sd.supply, year)
            if not sd.readings:
                sd.readings = await self.api.get_meter_reads(sd.supply, year - 1)

        async def details() -> None:
            sd.details = await self.api.get_supply_details(sd.supply)

        results = await asyncio.gather(details(), billed(), readings(), return_exceptions=True)
        if old:  # quello che non è arrivato resta com'era
            sd.details = sd.details or old.details
            if not sd.billed:
                sd.billed, sd.billed_year = old.billed, old.billed_year
            if not sd.billed_prev:
                sd.billed_prev, sd.billed_prev_year = old.billed_prev, old.billed_prev_year
            sd.readings = sd.readings or old.readings
        errors = [r for r in results if isinstance(r, BaseException)]

        if sd.has_2g:
            try:
                await self._update_meter2g(sd)
            except (DolomitiApiError, TimeoutError) as err:
                errors.append(err)
                if old:
                    sd.m2g_day, sd.m2g_day_date = old.m2g_day, old.m2g_day_date
                    sd.m2g_week, sd.m2g_month = old.m2g_week, old.m2g_month
        if errors:
            raise next((e for e in errors if isinstance(e, DolomitiAuthError)), errors[0])

    async def _update_meter2g(self, sd: SupplyData) -> None:
        contract = sd.contract
        last = parse_date(sd.detail("lastConsumptionDate")) or (dt_util.now().date() - timedelta(days=2))
        sd.m2g_day_date = last
        sd.m2g_day, sd.m2g_week, sd.m2g_month = await asyncio.gather(
            self.api.get_meter2g(contract, "DAILY", last),
            self.api.get_meter2g(contract, "WEEKLY", last),
            self.api.get_meter2g(contract, "MONTHLY", last.replace(day=1)),
        )

    async def _update_prices(self, data: DolomitiData, previous: DolomitiData | None) -> None:
        """Legge i prezzi unitari dal PDF dell'ultima bolletta di ogni fornitura."""
        from .bill_files import async_get_pdf

        async def one(sd: SupplyData) -> None:
            bill = data.last_bill(supply=sd)
            old = self._old(previous, sd)
            if not bill or not bill["number"]:
                return
            number = str(bill["number"])
            if old and old.prices.get("bolletta") == number:
                sd.prices = old.prices  # già letti: il PDF non si rilegge
                return
            raw = next((r for r in data.raw_bills if str(r.get("billNumber")) == number), None)
            if not raw or not raw.get("billUrl"):
                return
            try:
                pdf = await async_get_pdf(self.hass, self, raw)
            except (DolomitiApiError, TimeoutError):
                if old:
                    sd.prices = old.prices
                raise
            text = await self.hass.async_add_executor_job(pdf_text, pdf)
            prices = parse_bill_prices(text)
            if not prices:
                _LOGGER.warning("Prezzi non trovati nel PDF della bolletta %s (%s)", number, sd.kind)
                return
            prices |= {"bolletta": number, "periodo": bill["period"], "emissione": bill["issue_date"]}
            sd.prices = prices

        results = await asyncio.gather(*(one(sd) for sd in data.supplies), return_exceptions=True)
        for result in results:
            if isinstance(result, DolomitiAuthError):
                raise result
            if isinstance(result, BaseException):
                _LOGGER.warning("Prezzi non disponibili: %s", result)

        # Storico dei prezzi: l'ultima bolletta di ogni fornitura più, un po' alla
        # volta, le bollette precedenti (PDF già archiviati o scaricati una volta sola)
        for sd in data.supplies:
            if sd.prices.get("bolletta"):
                data.price_history[str(sd.prices["bolletta"])] = _price_summary(sd.prices)
        await self._backfill_prices(data)

    async def _backfill_prices(self, data: DolomitiData) -> None:
        from .bill_files import async_get_pdf

        limit = dt_util.now().date() - timedelta(days=HISTORY_DAYS)
        todo = [
            b for b in data.bills
            if b["number"] and str(b["number"]) not in data.price_history
            and b["commodity"] in ("luce", "gas")
            and (b["issue_date"] or b["due_date"] or date.min) >= limit
        ][:BACKFILL_PER_UPDATE]
        for b in todo:
            number = str(b["number"])
            raw = next((r for r in data.raw_bills if str(r.get("billNumber")) == number), None)
            if not raw or not raw.get("billUrl"):
                continue
            try:
                pdf = await async_get_pdf(self.hass, self, raw)
                text = await self.hass.async_add_executor_job(pdf_text, pdf)
            except DolomitiAuthError:
                raise
            except Exception as err:  # noqa: BLE001 - si riprova al giro dopo
                _LOGGER.debug("Storico prezzi: bolletta non letta (%s)", err)
                continue
            prices = parse_bill_prices(text)
            # anche se il PDF non ha i prezzi si segna, per non riscaricarlo ogni volta
            data.price_history[number] = _price_summary(prices) if prices else {}
