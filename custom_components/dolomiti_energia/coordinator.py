"""Coordinator: scarica bollette, contratti, consumi e letture a intervalli regolari."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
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


def _num(value: Any, digits: int = 3) -> float | None:
    n = _to_number(value) if not isinstance(value, (int, float)) else float(value)
    return round(n, digits) if n is not None else None


@dataclass
class SupplyData:
    """Dati di una fornitura (luce o gas)."""

    kind: str
    supply: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)
    billed: dict = field(default_factory=dict)
    billed_year: int | None = None
    readings: list[dict] = field(default_factory=list)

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


@dataclass
class DolomitiData:
    bills: list[dict] = field(default_factory=list)
    raw_bills: list[dict] = field(default_factory=list)
    consumption_raw: Any = None  # mese corrente / precedente (contatore 2G)
    payments: dict = field(default_factory=dict)
    luce: SupplyData | None = None
    gas: SupplyData | None = None
    m2g_day: dict = field(default_factory=dict)
    m2g_day_date: date | None = None
    m2g_week: dict = field(default_factory=dict)
    m2g_month: dict = field(default_factory=dict)
    prices: dict = field(default_factory=dict)  # {'luce': {...}, 'gas': {...}}

    # ---- bollette ----
    def last_bill(self, commodity: str | None = None) -> dict | None:
        for bill in self.bills:
            if commodity is None or bill["commodity"] == commodity:
                return bill
        return None

    @property
    def unpaid(self) -> list[dict]:
        return [b for b in self.bills if not b["paid"]]

    @property
    def unpaid_total(self) -> float:
        return round(sum(b["amount"] or 0 for b in self.unpaid), 2)

    @property
    def next_due(self) -> dict | None:
        today = dt_util.now().date()
        upcoming = [b for b in self.unpaid if b["due_date"] and b["due_date"] >= today]
        return min(upcoming, key=lambda b: b["due_date"]) if upcoming else None

    @property
    def carried_over(self) -> set[str]:
        """Numeri delle bollette sotto soglia riportate nella successiva.

        Il portale non le distingue: si riconoscono dall'importo. Una bolletta conta
        come riportata solo se della stessa fornitura ne esiste già una successiva,
        che ne comprende l'importo; l'ultima resta nel conto finché non arriva l'altra.
        """
        carried: set[str] = set()
        for kind in {b["commodity"] for b in self.bills}:
            same = sorted(
                (b for b in self.bills if b["commodity"] == kind and (b["issue_date"] or b["due_date"])),
                key=lambda b: b["issue_date"] or b["due_date"],
            )
            for bill, nxt in zip(same, same[1:]):
                amount = bill["amount"]
                if amount is not None and 0 < amount < CARRY_OVER_THRESHOLD and nxt and bill["number"]:
                    carried.add(str(bill["number"]))
        return carried

    def is_carried_over(self, bill: dict) -> bool:
        return str(bill.get("number")) in self.carried_over

    def year_total(self, year: int, commodity: str | None = None) -> float:
        total = 0.0
        carried = self.carried_over
        for b in self.bills:
            if commodity and b["commodity"] != commodity:
                continue
            if str(b["number"]) in carried:
                continue
            ref: date | None = b["issue_date"] or b["due_date"]
            if ref and ref.year == year:
                total += b["amount"] or 0
        return round(total, 2)

    def monthly_cost(self, commodity: str) -> float | None:
        """Costo medio al mese negli ultimi 12 mesi (in base ai periodi fatturati)."""
        limit = dt_util.now().date() - timedelta(days=365)
        amount, months = 0.0, 0
        carried = self.carried_over
        for b in self.bills:
            if b["commodity"] != commodity or not b.get("period_to") or b["period_to"] < limit:
                continue
            if str(b["number"]) in carried:
                # Importo già compreso nella bolletta successiva: contano solo i suoi mesi
                start, end = b.get("period_from") or b["period_to"], b["period_to"]
                months += (end.year - start.year) * 12 + end.month - start.month + 1
                continue
            start, end = b.get("period_from") or b["period_to"], b["period_to"]
            months += (end.year - start.year) * 12 + end.month - start.month + 1
            amount += b["amount"] or 0
        return round(amount / months, 2) if months else None

    # ---- consumi luce (contatore 2G) ----
    def consumption(self, which: str) -> dict | None:
        """which = currentMonth / previousMonth."""
        raw = self.consumption_raw
        if not isinstance(raw, dict):
            return None
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        value = data.get(which) if isinstance(data, dict) else None
        return value if isinstance(value, dict) else None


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
        self._prices: dict[str, tuple[str, dict]] = {}

    async def _async_update_data(self) -> DolomitiData:
        try:
            raw = await self.api.get_bills_raw()
            consumption = await self.api.get_favourite_consumption_raw()
        except DolomitiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DolomitiApiError as err:
            raise UpdateFailed(str(err)) from err

        bills = [normalize_bill(b) for b in raw]
        bills.sort(key=lambda b: (b["issue_date"] or b["due_date"] or date.min), reverse=True)
        data = DolomitiData(bills=bills, raw_bills=raw, consumption_raw=consumption)

        # Le sezioni aggiuntive non devono mai bloccare le bollette
        for name, step in (
            ("pagamenti", self._update_payments),
            ("forniture", self._update_supplies),
            ("contatore 2G", self._update_meter2g),
            ("prezzi dalle bollette", self._update_prices),
        ):
            try:
                await step(data)
            except DolomitiAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except (DolomitiApiError, ValueError, KeyError, TypeError, AttributeError) as err:
                _LOGGER.warning("Dati %s non disponibili: %s", name, err)
        return data

    async def _update_prices(self, data: DolomitiData) -> None:
        """Legge i prezzi unitari dal PDF dell'ultima bolletta di luce e gas."""
        from .bill_files import async_get_pdf

        for kind in ("luce", "gas"):
            bill = data.last_bill(kind)
            if not bill or not bill["number"]:
                continue
            number = str(bill["number"])
            cached = self._prices.get(kind)
            if cached and cached[0] == number:
                data.prices[kind] = cached[1]
                continue
            raw = next((r for r in data.raw_bills if str(r.get("billNumber")) == number), None)
            if not raw or not raw.get("billUrl"):
                continue
            pdf = await async_get_pdf(self.hass, self, raw)
            text = await self.hass.async_add_executor_job(pdf_text, pdf)
            prices = parse_bill_prices(text)
            if not prices:
                _LOGGER.warning("Prezzi non trovati nel PDF della bolletta %s (%s)", number, kind)
                continue
            prices |= {"bolletta": number, "periodo": bill["period"], "emissione": bill["issue_date"]}
            self._prices[kind] = (number, prices)
            data.prices[kind] = prices

    async def _update_payments(self, data: DolomitiData) -> None:
        data.payments = await self.api.get_payments()

    async def _update_supplies(self, data: DolomitiData) -> None:
        if self._supplies is None:
            self._supplies = await self.api.get_active_supplies()
        year = dt_util.now().year
        for supply in self._supplies:
            kind = classify_commodity(supply.get("supplyType"))
            if kind not in ("luce", "gas") or getattr(data, kind) is not None:
                continue
            sd = SupplyData(kind=kind, supply=supply)
            sd.details = await self.api.get_supply_details(supply)

            # Consumi fatturati dell'anno (a inizio anno: l'anno precedente)
            sd.billed = await self.api.get_billed_consumption(supply, year)
            sd.billed_year = year
            if not sd.billed.get("consumptions"):
                sd.billed = await self.api.get_billed_consumption(supply, year - 1)
                sd.billed_year = year - 1

            sd.readings = await self.api.get_meter_reads(supply, year)
            if not sd.readings:
                sd.readings = await self.api.get_meter_reads(supply, year - 1)
            setattr(data, kind, sd)

    async def _update_meter2g(self, data: DolomitiData) -> None:
        luce = data.luce
        if not luce or not luce.detail("meterType2G"):
            return
        _, contract, _ = self.api.supply_ids(luce.supply)
        last = parse_date(luce.detail("lastConsumptionDate")) or (
            dt_util.now().date() - timedelta(days=2)
        )
        data.m2g_day_date = last
        data.m2g_day = await self.api.get_meter2g(contract, "DAILY", last)
        data.m2g_week = await self.api.get_meter2g(contract, "WEEKLY", last)
        data.m2g_month = await self.api.get_meter2g(contract, "MONTHLY", last.replace(day=1))
