"""Coordinator: scarica bollette e consumi a intervalli regolari."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import DolomitiApiError, DolomitiAuthError, DolomitiEnergiaApi, normalize_bill
from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)


@dataclass
class DolomitiData:
    bills: list[dict] = field(default_factory=list)
    raw_bills: list[dict] = field(default_factory=list)
    consumption_raw: Any = None

    # ---- valori calcolati usati dai sensori ----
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

    def consumption(self, which: str) -> dict | None:
        """which = currentMonth / previousMonth (consumi luce contatore 2G)."""
        raw = self.consumption_raw
        if not isinstance(raw, dict):
            return None
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        value = data.get(which) if isinstance(data, dict) else None
        return value if isinstance(value, dict) else None

    def year_total(self, year: int) -> float:
        total = 0.0
        for b in self.bills:
            ref: date | None = b["issue_date"] or b["due_date"]
            if ref and ref.year == year:
                total += b["amount"] or 0
        return round(total, 2)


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

    async def _async_update_data(self) -> DolomitiData:
        try:
            raw = await self.api.get_bills_raw()
            consumption = await self.api.get_favourite_consumption_raw()
        except DolomitiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DolomitiApiError as err:
            raise UpdateFailed(str(err)) from err

        bills = [normalize_bill(b) for b in raw]
        bills.sort(
            key=lambda b: (b["issue_date"] or b["due_date"] or date.min),
            reverse=True,
        )
        if raw and all(b["amount"] is None for b in bills):
            _LOGGER.warning(
                "Bollette scaricate ma importi non riconosciuti: scarica la "
                "diagnostica dell'integrazione e apri una issue"
            )
        return DolomitiData(bills=bills, raw_bills=raw, consumption_raw=consumption)
