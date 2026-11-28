"""Sensor platform for the PGE Sensor integration."""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, CONF_USERNAME, UnitOfEnergy
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import EnergyConverter

from .entity_ids import account_number_for_entry, default_entity_id
from .const import (
    CONF_ACCOUNT_ID, CONF_METER_EXPORT, CONF_METER_IMPORT, CONF_OPUST_FACTOR, CONF_PRECISION, DOMAIN,
    CONF_PPE, CONF_PPE_ENTITY_NAMES,
)
from .local_bank import (
    DEFAULT_FACTOR, DEFAULT_STEP, period_reading_days, projection_start, reading_days,
    settled_history, simulate_bank,
)
from .settlement import bank_total, bank_zones, numeric
from .coordinator import PgeEbokCoordinator

MONETARY_UNIT = "PLN"
METER_STATISTICS_INTERVAL = timedelta(hours=1)
_LOGGER = logging.getLogger(__name__)


@dataclass
class PgeSensorDescription:
    name: str
    key: str


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: PgeEbokCoordinator = hass.data[DOMAIN][entry.entry_id]
    username = entry.data[CONF_USERNAME]
    account_id = entry.data.get(CONF_ACCOUNT_ID)
    # Include the account/point id in the slug so multiple points for the same
    # user get distinct entities and devices instead of colliding.
    slug = slugify(f"{username}_{account_id}") if account_id is not None else slugify(username)
    device_name = entry.title or f"PGE Sensor ({username})"

    # Retire the legacy sensor: its source field is PLN, not energy. Keep the
    # registry entry and history; expose the corrected value through a new ID.
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered.unique_id == f"{slug}_settled_energy" and registered.disabled_by is None:
            registry.async_update_entity(
                registered.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
            )

    # An explicit False means these capabilities do not apply. Preserve
    # existing registry entries/history, but stop advertising bank/export.
    prosumer_suffixes = ("_feed_in_energy", "_energy_storage", "_energy_storage_1",
                         "_energy_storage_2", "_bank_date")
    prosument = coordinator.data.prosument if coordinator.data else None
    not_prosumer = prosument is False
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered.unique_id.endswith(prosumer_suffixes):
            if not_prosumer and registered.disabled_by is None:
                registry.async_update_entity(registered.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION)
            elif prosument is True and registered.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
                registry.async_update_entity(registered.entity_id, disabled_by=None)

    entities: list[SensorEntity] = [
        PgeBalanceSensor(coordinator, slug, username, device_name),
        PgeInvoiceAmountSensor(coordinator, slug, username, device_name),
        PgeConsumedEnergySensor(coordinator, slug, username, device_name),
        PgeFeedInEnergySensor(coordinator, slug, username, device_name),
        PgeActualInvoiceSensor(coordinator, slug, username, device_name),
        PgeSettlementValueSensor(coordinator, slug, username, device_name),
        PgeForecastEnergySensor(coordinator, slug, username, device_name),
        PgeBankDateSensor(coordinator, slug, username, device_name),
        PgeBankZoneSensor(coordinator, slug, username, device_name, "Strefa 1"),
        PgeBankZoneSensor(coordinator, slug, username, device_name, "Strefa 2"),
        PgeEnergyStorageSensor(coordinator, slug, username, device_name),
        PgeBillingPeriodSensor(coordinator, slug, username, device_name),
        PgeCurrentPaymentSensor(coordinator, slug, username, device_name),
        PgeDueDateSensor(coordinator, slug, username, device_name),
    ]

    meters = (entry.options.get(CONF_METER_IMPORT), entry.options.get(CONF_METER_EXPORT))
    if all(meters):
        projection = MeterProjection(
            hass, coordinator, meters,
            step=entry.options.get(CONF_PRECISION, DEFAULT_STEP),
            factor=entry.options.get(CONF_OPUST_FACTOR))
        entities.extend(cls(coordinator, slug, username, device_name, projection) for cls in
                        (PgeMeterBankSensor, PgeMeterDeficitSensor, PgeMeterPreviousDeficitSensor))
        entry.async_on_unload(projection.async_start())
    multiple_accounts = sum(
        item.disabled_by is None for item in hass.config_entries.async_entries(DOMAIN)
    ) > 1
    account_number = account_number_for_entry(entry.data, entry.title)
    registered_unique_ids = {
        item.unique_id for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    ppe = entry.data.get(CONF_PPE) if entry.data.get(CONF_PPE_ENTITY_NAMES) else None
    for entity in entities:
        if entity.unique_id not in registered_unique_ids:
            key = entity.unique_id.removeprefix(f"{slug}_")
            entity.entity_id = default_entity_id(
                account_number, key, multiple_accounts=multiple_accounts, ppe=ppe
            )

    async_add_entities(entities)


class PgeBaseSensor(CoordinatorEntity[PgeEbokCoordinator], SensorEntity):
    def __init__(
        self,
        coordinator: PgeEbokCoordinator,
        slug: str,
        username: str,
        device_name: str = "PGE Sensor",
    ) -> None:
        super().__init__(coordinator)
        self._slug = slug
        self._username = username
        self._device_name = device_name
        if (coordinator.data and coordinator.data.prosument is False
                and isinstance(self, (PgeFeedInEnergySensor, PgeEnergyStorageSensor, PgeBankDateSensor))):
            self._attr_entity_registry_enabled_default = False

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._slug)},
            name=self._device_name,
            manufacturer="PGE",
        )

    @property
    def available(self) -> bool:
        if self._attr_available is False:
            return False
        return self.coordinator.last_update_success and self.coordinator.data is not None

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if not data or self.unique_id.endswith(("_invoice_amount", "_current_payment", "_due_date", "_forecast_energy")):
            return {}
        return {"pge_energy_details_available": data.consumed_energy is not None,
                "prosument": data.prosument,
                "settlement_date": data.settlement_date,
                "settlement_invoice": data.settlement_invoice,
                "billing_period": data.billing_period,
                "historical_settlement": True}


class PgeBalanceSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = MONETARY_UNIT
    _attr_name = "PGE Saldo"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_balance"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data:
            return round(self.coordinator.data.amount, 2)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        if not self.coordinator.data:
            return None
        attributes = {}
        data = self.coordinator.data
        if data.invoice_number:
            attributes["invoice_number"] = data.invoice_number
        if data.issue_date:
            attributes["issue_date"] = data.issue_date.isoformat()
        if data.paid_date:
            attributes["paid_date"] = data.paid_date.isoformat()
        if data.payment_status:
            attributes["payment_status"] = data.payment_status
        if data.ppe:
            attributes["ppe"] = data.ppe
        return attributes or None


class PgeDueDateSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.DATE
    _attr_name = "PGE Termin płatności"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_due_date"

    @property
    def native_value(self) -> date | None:
        if self.coordinator.data:
            return self.coordinator.data.due_date
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.data and self.coordinator.data.due_date is None:
            self._attr_available = False
        else:
            self._attr_available = True
        super()._handle_coordinator_update()


class PgeInvoiceAmountSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = MONETARY_UNIT
    _attr_name = "PGE Kwota ostatniego dokumentu płatności"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_invoice_amount"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data and self.coordinator.data.invoice_amount is not None:
            return round(self.coordinator.data.invoice_amount, 2)
        return None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.data.invoice_amount is not None


class PgeConsumedEnergySensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = None
    _attr_name = "PGE Pobór w ostatnim rzeczywistym rozliczeniu"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_consumed_energy"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data and self.coordinator.data.consumed_energy is not None:
            return self.coordinator.data.consumed_energy
        return None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.data.consumed_energy is not None


class PgeFeedInEnergySensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = None
    _attr_name = "PGE Oddanie w ostatnim rzeczywistym rozliczeniu"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_feed_in_energy"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data and self.coordinator.data.feed_in_energy is not None:
            return self.coordinator.data.feed_in_energy
        return None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.data.feed_in_energy is not None


class PgeSettledEnergySensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_name = "PGE Zużycie po rozliczeniu (wycofany błędny odczyt)"
    _attr_entity_registry_enabled_default = False

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_settled_energy"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data and self.coordinator.data.settled_energy is not None:
            return self.coordinator.data.settled_energy
        return None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.data.settled_energy is not None


class PgeEnergyStorageSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = None
    _attr_name = "PGE Bank po opuście — ostatnie rozliczenie"

    @property
    def unique_id(self):
        return f"{self._slug}_energy_storage"

    @property
    def native_value(self):
        return bank_total(self.coordinator.data.energy_storage) if self.coordinator.data else None

    @property
    def extra_state_attributes(self):
        attrs = super().extra_state_attributes
        attrs.update({"after_opust": True, "zones": bank_zones(self.coordinator.data.energy_storage) if self.coordinator.data else {}})
        # Preserve the author's attribute names for existing templates/cards.
        storage = self.coordinator.data.energy_storage if self.coordinator.data else None
        zones = (storage or {}).get("zones", {})
        first = zones.get("Strefa 1") or zones.get("Strefa 1 w sumie") or next(iter(zones.values()), {})
        summary = first.get("dataWarehouseSummary") or {}
        for original, attribute in (("settledEnergyAmountSumWithFactor", "settled_energy_sum_with_factor"),
                                    ("settledEnergyAmountSum", "settled_energy_sum"), ("factor", "factor")):
            if original in summary:
                attrs[attribute] = summary[original]
        if first.get("dataWarehousePpm"):
            attrs["history"] = sorted(first["dataWarehousePpm"], key=lambda x: x.get("insertToGridDate", ""), reverse=True)
        return attrs

    @property
    def available(self):
        return super().available and self.native_value is not None


class PgeBankZoneSensor(PgeEnergyStorageSensor):
    def __init__(self, coordinator, slug, username, device_name, zone):
        super().__init__(coordinator, slug, username, device_name)
        self.zone = zone
        self._attr_name = f"PGE Bank {zone} po opuście — ostatnie rozliczenie"

    @property
    def unique_id(self):
        return f"{self._slug}_energy_storage_{self.zone[-1]}"

    @property
    def native_value(self):
        if not self.coordinator.data:
            return None
        return bank_zones(self.coordinator.data.energy_storage).get(self.zone, {}).get("available_kwh")


class PgeBankDateSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.DATE
    _attr_name = "PGE Data potwierdzonego salda banku"

    @property
    def unique_id(self):
        return f"{self._slug}_bank_date"

    @property
    def native_value(self):
        value = self.coordinator.data.settlement_date if self.coordinator.data else None
        if not value or bank_total(self.coordinator.data.energy_storage) is None:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None

    @property
    def available(self):
        return super().available and self.native_value is not None


class PgeSettlementValueSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "PLN"
    _attr_name = "PGE Wartość rozliczenia energii (PLN)"

    @property
    def unique_id(self):
        return f"{self._slug}_settlement_value_pln"

    @property
    def native_value(self):
        return self.coordinator.data.settlement_amount if self.coordinator.data else None

    @property
    def available(self):
        return super().available and self.native_value is not None

    @property
    def extra_state_attributes(self):
        attrs = super().extra_state_attributes
        attrs["source_field"] = "valueSettledEnergyConsumed"
        return attrs


class PgeForecastEnergySensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = None
    _attr_name = "PGE Prognozowany pobór — dokument płatności"

    @property
    def unique_id(self):
        return f"{self._slug}_forecast_energy"

    @property
    def native_value(self):
        return self.coordinator.data.forecast_energy if self.coordinator.data else None

    @property
    def available(self):
        return super().available and self.native_value is not None

    @property
    def extra_state_attributes(self):
        return {"forecast": True, "billing_period": self.coordinator.data.forecast_period if self.coordinator.data else None}


class PgeBillingPeriodSensor(PgeBaseSensor):
    _attr_device_class = None
    _attr_icon = "mdi:calendar-range"
    _attr_name = "PGE Okres rozliczeniowy"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_billing_period"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data:
            return self.coordinator.data.billing_period
        return None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.data.billing_period is not None

class PgeCurrentPaymentSensor(PgeBaseSensor):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = MONETARY_UNIT
    _attr_name = "PGE Bieżąca płatność"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_current_payment"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data and self.coordinator.data.current_payment is not None:
            return round(self.coordinator.data.current_payment, 2)
        return None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.data.current_payment is not None


class PgeActualInvoiceSensor(PgeSettlementValueSensor):
    _attr_name = "PGE Kwota rzeczywistej faktury rozliczeniowej"

    @property
    def unique_id(self):
        return f"{self._slug}_actual_invoice_amount"

    @property
    def native_value(self):
        return self.coordinator.data.actual_invoice_amount if self.coordinator.data else None

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        return {"invoice_number": data.actual_invoice_number if data else None,
                "issue_date": data.actual_invoice_date if data else None,
                "historical_invoice": True}


def _meter_readings(
    hass: HomeAssistant, meters: tuple[str, str], days: list[date]
) -> list[tuple[date, float, float]]:
    """Cumulative kWh at local midnight of each day, from hourly long-term statistics.

    Runs in the recorder executor. Missing boundary readings are not estimated.
    """
    from homeassistant.components.recorder.statistics import statistics_during_period

    readings = []
    for day in days:
        moment = dt_util.start_of_local_day(day)
        stats = statistics_during_period(
            hass, moment - timedelta(days=1), moment, set(meters), "hour",
            {"energy": UnitOfEnergy.KILO_WATT_HOUR}, {"state"},
        )
        rows = [(stats.get(meter) or [{}])[-1] for meter in meters]
        starts = [numeric(row.get("start")) for row in rows]
        if any(start is None or start < moment.timestamp() - 3600 for start in starts):
            continue
        values = [numeric(row.get("state")) for row in rows]
        if None not in values:
            readings.append((day, float(values[0]), float(values[1])))
    return readings


class MeterProjection:
    """Share validated meter projections across the three sensors."""

    def __init__(
        self, hass: HomeAssistant, coordinator: PgeEbokCoordinator, meters: tuple[str, str],
        *, step: float = DEFAULT_STEP, factor: float | None = None,
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self._meters = meters
        self._step = step
        self._factor_override = factor
        self._start: date | None = None
        self._readings: list[tuple[date, float, float]] = []
        self._previous_readings: list[tuple[date, float, float]] = []
        self.current: dict[str, Any] | None = None
        self.previous: dict[str, Any] | None = None
        self._problems: dict[str, str | None] = {}
        self._listeners: list[Callable[[], None]] = []
        self._refresh_generation = 0
        self._stopped = False

    @callback
    def async_start(self) -> Callable[[], None]:
        unsubs = [
            async_track_state_change_event(self.hass, list(self._meters), self._handle_meter_change),
            async_track_time_interval(self.hass, self._async_refresh_readings, METER_STATISTICS_INTERVAL),
            self.coordinator.async_add_listener(self._handle_coordinator_update),
        ]
        self.hass.async_create_task(self._async_refresh_readings())

        def stop() -> None:
            self._stopped = True
            self._refresh_generation += 1
            for unsub in unsubs:
                unsub()
        return stop

    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._refresh_generation += 1
        self._start = None
        self._readings = []
        self._previous_readings = []
        self.current = self.previous = None
        self._notify()
        self.hass.async_create_task(self._async_refresh_readings())

    @callback
    def _handle_meter_change(self, _event: Event) -> None:
        self._recalculate()
        self._notify()

    async def _async_refresh_readings(self, _now: datetime | None = None) -> None:
        data = self.coordinator.data
        period = data.billing_period if data else None
        start = projection_start(period)
        self._refresh_generation += 1
        generation = self._refresh_generation
        self._start = start
        self._readings = []
        self._previous_readings = []
        self._recalculate()
        self._notify()
        if start and start <= dt_util.now().date() and "recorder" in self.hass.config.components:
            from homeassistant.components.recorder import get_instance

            days = reading_days(start, dt_util.now().date())
            executor = get_instance(self.hass).async_add_executor_job
            readings = await executor(
                _meter_readings, self.hass, self._meters, days)
            if generation != self._refresh_generation:
                return
            self._readings = readings
            previous_days = period_reading_days(period)
            if previous_days and data.previous_energy_storage is not None:
                previous = await executor(_meter_readings, self.hass, self._meters, previous_days)
                if generation != self._refresh_generation:
                    return
                self._previous_readings = previous
        if self._stopped:
            return
        self._recalculate()
        self._notify()

    def _current_kwh(self, entity_id: str) -> float | None:
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            value = EnergyConverter.convert(
                float(state.state), state.attributes.get(ATTR_UNIT_OF_MEASUREMENT),
                UnitOfEnergy.KILO_WATT_HOUR)
            return value if isfinite(value) and value >= 0 else None
        except (TypeError, ValueError, HomeAssistantError):
            return None

    def _recalculate(self) -> None:
        self.current, current_problem = self._project()
        self.previous, previous_problem = self._project_previous()
        for kind, problem in (("bieżący okres", current_problem), ("poprzedni okres", previous_problem)):
            if problem and problem != self._problems.get(kind):
                _LOGGER.warning("PGE %s: %s", kind, problem)
            self._problems[kind] = problem

    def _simulate(self, storage, readings, today):
        advertised = (storage or {}).get("zones") or {}
        if any(name.startswith("Strefa 2") for name in advertised):
            return None, "taryfy dwustrefowe nie są obsługiwane"
        zone = advertised.get("Strefa 1") or advertised.get("Strefa 1 w sumie")
        if not isinstance(zone, dict) or (history := settled_history(zone)) is None:
            return None, "brak pełnych danych partii magazynu z rozliczenia"
        if any(not isfinite(value) or value < 0 for _, imp, exp in readings for value in (imp, exp)):
            return None, "nieprawidłowe statystyki liczników"
        if any(next_imp < imp or next_exp < exp
               for (_, imp, exp), (_, next_imp, next_exp) in zip(readings, readings[1:])):
            return None, "wykryto spadek wartości licznika; nie można obliczyć magazynu"
        pge_factor = numeric((zone.get("dataWarehouseSummary") or {}).get("factor"))
        if pge_factor is not None and not 0 < pge_factor <= 1:
            return None, "nieprawidłowy współczynnik opustu PGE"
        if self._factor_override is not None:
            factor, source = self._factor_override, "ręczny"
        elif pge_factor is not None:
            factor, source = pge_factor, "PGE"
        else:
            factor, source = DEFAULT_FACTOR, "domyślny"
        result = simulate_bank(history, factor, readings, today, self._step)
        result.update({"factor_zrodlo": source, "factor_pge": pge_factor, "dokladnosc": self._step})
        return result, None

    def _project(self) -> tuple[dict[str, Any] | None, str | None]:
        data = self.coordinator.data
        if not data:
            return None, None
        if self._start is None:
            return None, "brak okresu ostatniego rzeczywistego rozliczenia"
        today = dt_util.now().date()
        if self._start > today:
            return None, "okres ostatniego rozliczenia jeszcze się nie zakończył"
        if "recorder" not in self.hass.config.components:
            return None, "integracja recorder jest wyłączona — brak statystyk liczników"
        if [reading[0] for reading in self._readings] != reading_days(self._start, today):
            return None, f"brak statystyk liczników {', '.join(self._meters)} na początku okresu lub miesiąca"
        current = [self._current_kwh(meter) for meter in self._meters]
        if None in current:
            return None, "bieżący odczyt licznika jest niedostępny lub nieprawidłowy"

        readings = [*self._readings, (today, current[0], current[1])]
        result, problem = self._simulate(data.energy_storage, readings, today)
        if result is None:
            return None, problem
        settled = bank_total(data.energy_storage)
        result.update({
            "liczone_od": self._start.isoformat(),
            "bank_z_rozliczenia": round(settled, 1) if settled is not None else None,
            "licznik_pobrana": self._meters[0],
            "licznik_oddana": self._meters[1],
        })
        return result, None

    def _project_previous(self) -> tuple[dict[str, Any] | None, str | None]:
        data = self.coordinator.data
        if not data or not self._start or self._start > dt_util.now().date():
            return None, None
        if "recorder" not in self.hass.config.components:
            return None, None
        if data.previous_energy_storage is None:
            return None, "brak magazynu z poprzedniej faktury tego samego PPE"
        zones = (data.energy_storage or {}).get("zones") or {}
        if any(name.startswith("Strefa 2") for name in zones):
            return None, "taryfy dwustrefowe nie są obsługiwane"
        if not (zones.get("Strefa 1") or zones.get("Strefa 1 w sumie")):
            return None, "brak danych strefy ostatniego rozliczenia"
        days = period_reading_days(data.billing_period)
        if not days or [item[0] for item in self._previous_readings] != days:
            return None, "brak statystyk liczników na cały poprzedni okres"
        result, problem = self._simulate(data.previous_energy_storage, self._previous_readings,
                                         days[-1] - timedelta(days=1))
        if result is not None:
            result.update({
                "okres": data.billing_period,
                "magazyn_z_okresu": data.previous_billing_period,
                "pobrana_faktura": data.consumed_energy,
                "oddana_faktura": data.feed_in_energy,
                "magazyn_wyliczony_na_koniec": result["pozostalo"],
                "magazyn_z_faktury": bank_total(data.energy_storage),
            })
        return result, problem


class PgeMeterSensor(PgeBaseSensor):
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _ATTRIBUTES: tuple[str, ...] = ()

    def __init__(self, coordinator, slug, username, device_name, projection: MeterProjection) -> None:
        super().__init__(coordinator, slug, username, device_name)
        self._projection = projection
        self._attr_suggested_display_precision = len(f"{projection._step:g}".partition(".")[2])

    @property
    def _result(self):
        return self._projection.current

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._projection.async_add_listener(self.async_write_ha_state))

    @callback
    def _handle_coordinator_update(self) -> None:
        """The shared projection notifies entities after recalculation."""

    @property
    def available(self) -> bool:
        return super().available and self._result is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        if self._result:
            attrs.update({key: self._result[key] for key in self._ATTRIBUTES})
        return attrs


class PgeMeterBankSensor(PgeMeterSensor):
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:home-battery"
    _attr_name = "PGE Magazyn energii — bieżący z licznika"

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_meter_bank"

    @property
    def native_value(self) -> float | None:
        return self._result["pozostalo"] if self._result else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        if self._result:
            attrs.update({k: v for k, v in self._result.items() if k != "pozostalo"})
        return attrs


class PgeMeterDeficitSensor(PgeMeterSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:transmission-tower-import"
    _attr_name = "PGE Zużycie do zapłaty — bieżący okres"
    _ATTRIBUTES = ("deficyt_od", "liczone_od", "pobrana_od_startu", "oddana_od_startu",
                   "oddana_po_opuscie", "wygaslo", "factor", "factor_zrodlo", "dokladnosc")

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_meter_deficit"

    @property
    def native_value(self) -> float | None:
        return self._result["deficyt"] if self._result else None


class PgeMeterPreviousDeficitSensor(PgeMeterSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = None
    _attr_icon = "mdi:file-compare"
    _attr_name = "PGE Zużycie do zapłaty — poprzedni okres"
    _ATTRIBUTES = ("okres", "magazyn_z_okresu", "deficyt_od", "pobrana_od_startu", "pobrana_faktura",
                   "oddana_od_startu", "oddana_faktura", "oddana_po_opuscie", "magazyn_wyliczony_na_koniec",
                   "magazyn_z_faktury", "wygaslo", "factor", "factor_zrodlo", "dokladnosc")

    @property
    def unique_id(self) -> str:
        return f"{self._slug}_meter_deficit_previous"

    @property
    def _result(self):
        return self._projection.previous

    @property
    def native_value(self) -> float | None:
        return self._result["deficyt"] if self._result else None
