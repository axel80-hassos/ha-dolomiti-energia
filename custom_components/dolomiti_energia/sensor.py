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
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import DolomitiConfigEntry, DolomitiCoordinator, DolomitiData


def _bill_attrs(bill: dict | None) -> dict[str, Any]:
    if not bill:
        return {}
    return {
        "numero": bill["number"],
        "periodo": bill["period"],
        "periodo_dal": bill["period_from"].isoformat() if bill.get("period_from") else None,
        "periodo_al": bill["period_to"].isoformat() if bill.get("period_to") else None,
        "scadenza": bill["due_date"].isoformat() if bill["due_date"] else None,
        "emissione": bill["issue_date"].isoformat() if bill["issue_date"] else None,
        "stato": bill["status"],
        "pagata": bill["paid"],
        "fornitura": bill["commodity"],
    }


def _kwh(d: DolomitiData, which: str) -> float | None:
    month = d.consumption(which)
    total = month.get("total") if month else None
    return round(float(total), 3) if isinstance(total, (int, float)) else None


def _kwh_attrs(d: DolomitiData, which: str) -> dict[str, Any]:
    month = d.consumption(which)
    if not month:
        return {}
    return {"mese": month.get("month"), "dal_giorno": month.get("firstDay"), "al_giorno": month.get("lastDay")}


def _amount(bill: dict | None) -> float | None:
    return bill["amount"] if bill else None


@dataclass(frozen=True, kw_only=True)
class DolomitiSensorDescription(SensorEntityDescription):
    value_fn: Callable[[DolomitiData], Any]
    attrs_fn: Callable[[DolomitiData], dict[str, Any]] = lambda d: {}


SENSORS: tuple[DolomitiSensorDescription, ...] = (
    DolomitiSensorDescription(
        key="ultima_bolletta",
        translation_key="ultima_bolletta",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        icon="mdi:file-document-outline",
        value_fn=lambda d: _amount(d.last_bill()),
        attrs_fn=lambda d: _bill_attrs(d.last_bill()),
    ),
    DolomitiSensorDescription(
        key="ultima_bolletta_luce",
        translation_key="ultima_bolletta_luce",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        icon="mdi:flash",
        value_fn=lambda d: _amount(d.last_bill("luce")),
        attrs_fn=lambda d: _bill_attrs(d.last_bill("luce")),
    ),
    DolomitiSensorDescription(
        key="ultima_bolletta_gas",
        translation_key="ultima_bolletta_gas",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        icon="mdi:fire",
        value_fn=lambda d: _amount(d.last_bill("gas")),
        attrs_fn=lambda d: _bill_attrs(d.last_bill("gas")),
    ),
    DolomitiSensorDescription(
        key="da_pagare",
        translation_key="da_pagare",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        icon="mdi:cash-clock",
        value_fn=lambda d: d.unpaid_total,
        attrs_fn=lambda d: {"bollette": len(d.unpaid)},
    ),
    DolomitiSensorDescription(
        key="bollette_non_pagate",
        translation_key="bollette_non_pagate",
        icon="mdi:alert-circle-outline",
        value_fn=lambda d: len(d.unpaid),
    ),
    DolomitiSensorDescription(
        key="prossima_scadenza",
        translation_key="prossima_scadenza",
        device_class=SensorDeviceClass.DATE,
        icon="mdi:calendar-alert",
        value_fn=lambda d: d.next_due["due_date"] if d.next_due else None,
        attrs_fn=lambda d: _bill_attrs(d.next_due) | (
            {"importo": d.next_due["amount"]} if d.next_due else {}
        ),
    ),
    DolomitiSensorDescription(
        key="consumo_luce_mese",
        translation_key="consumo_luce_mese",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        icon="mdi:flash-outline",
        value_fn=lambda d: _kwh(d, "currentMonth"),
        attrs_fn=lambda d: _kwh_attrs(d, "currentMonth"),
    ),
    DolomitiSensorDescription(
        key="consumo_luce_mese_precedente",
        translation_key="consumo_luce_mese_precedente",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        icon="mdi:history",
        value_fn=lambda d: _kwh(d, "previousMonth"),
        attrs_fn=lambda d: _kwh_attrs(d, "previousMonth"),
    ),
    DolomitiSensorDescription(
        key="fatturato_anno",
        translation_key="fatturato_anno",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        icon="mdi:sigma",
        value_fn=lambda d: d.year_total(dt_util.now().year),
        attrs_fn=lambda d: {"bollette_totali_scaricate": len(d.bills)},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DolomitiConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(DolomitiSensor(coordinator, entry, desc) for desc in SENSORS)


class DolomitiSensor(CoordinatorEntity[DolomitiCoordinator], SensorEntity):
    _attr_has_entity_name = True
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
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            name="Dolomiti Energia",
            manufacturer="Dolomiti Energia",
            model="Area clienti MyDolomiti",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://mydolomiti.dolomitienergia.it",
        )

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.attrs_fn(self.coordinator.data)
