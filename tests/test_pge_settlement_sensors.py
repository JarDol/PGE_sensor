"""Test sensor values/setup using small HA interfaces, not live credentials."""
import asyncio
from datetime import date, datetime, timezone
from enum import Enum
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parents[1] / "custom_components/pge_sensor"
PACKAGE = "pge_settlement_sensor_test"
pkg = types.ModuleType(PACKAGE);pkg.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = pkg

class SensorEntity:
    _attr_available = None

class CoordinatorEntity:
    def __init__(self, coordinator): self.coordinator = coordinator
    def __class_getitem__(cls, item): return cls

class Disabler(str, Enum):
    INTEGRATION = "integration"
    USER = "user"

class Registry:
    def __init__(self, entries=()): self.entries=list(entries)
    def async_update_entity(self, entity_id, **kwargs):
        entry=next(x for x in self.entries if x.entity_id==entity_id)
        for k,v in kwargs.items():setattr(entry,k,v)
    def async_get_entity_id(self, domain, platform, unique_id):
        return next((x.entity_id for x in self.entries if x.unique_id==unique_id), None)
    def async_remove(self, entity_id):
        self.entries=[x for x in self.entries if x.entity_id!=entity_id]

def module(name, **members):
    m=types.ModuleType(name)
    m.__dict__.update(members)
    return m

stubs={
    'homeassistant': module('homeassistant'),
    'homeassistant.components': module('homeassistant.components'),
    'homeassistant.components.sensor': module('homeassistant.components.sensor', SensorEntity=SensorEntity,
        SensorDeviceClass=types.SimpleNamespace(MONETARY='monetary', ENERGY='energy', DATE='date',
            ENERGY_STORAGE='energy_storage'),
        SensorStateClass=types.SimpleNamespace(TOTAL='total', TOTAL_INCREASING='total_increasing',
            MEASUREMENT='measurement')),
    'homeassistant.config_entries': module('homeassistant.config_entries', ConfigEntry=object),
    'homeassistant.const': module('homeassistant.const', CONF_USERNAME='username', CONF_PASSWORD='password',
        ATTR_UNIT_OF_MEASUREMENT='unit_of_measurement',
        UnitOfEnergy=types.SimpleNamespace(KILO_WATT_HOUR='kWh')),
    'homeassistant.core': module('homeassistant.core', HomeAssistant=object, Event=object, callback=lambda fn:fn),
    'homeassistant.exceptions': module('homeassistant.exceptions', HomeAssistantError=Exception),
    'homeassistant.helpers': module('homeassistant.helpers'),
    'homeassistant.helpers.event': module('homeassistant.helpers.event',
        async_track_state_change_event=None, async_track_time_interval=None),
    'homeassistant.helpers.entity': module('homeassistant.helpers.entity', DeviceInfo=dict),
    'homeassistant.helpers.entity_registry': module('homeassistant.helpers.entity_registry',
        async_get=lambda hass:hass.registry,
        async_entries_for_config_entry=lambda registry, entry_id:registry.entries,
        RegistryEntryDisabler=Disabler),
    'homeassistant.helpers.entity_platform': module('homeassistant.helpers.entity_platform', AddEntitiesCallback=object),
    'homeassistant.helpers.update_coordinator': module('homeassistant.helpers.update_coordinator', CoordinatorEntity=CoordinatorEntity),
    'homeassistant.util': module('homeassistant.util', slugify=lambda value:value, dt=None),
    'homeassistant.util.unit_conversion': module('homeassistant.util.unit_conversion', EnergyConverter=None),
    PACKAGE+'.coordinator': module(PACKAGE+'.coordinator', PgeEbokCoordinator=object),
}
spec=importlib.util.spec_from_file_location(PACKAGE+'.sensor',ROOT/'sensor.py')
sensors=importlib.util.module_from_spec(spec);sys.modules[spec.name]=sensors
with patch.dict(sys.modules, stubs):spec.loader.exec_module(sensors)

def data(**updates):
    values={'prosument':True,'consumed_energy':100,'feed_in_energy':200,
        'settlement_date':'2026-06-30','settlement_invoice':'TEST/1','billing_period':'2026-01-01 / 2026-06-30',
        'settlement_amount':60,'actual_invoice_amount':50,'actual_invoice_number':'TEST/2',
        'actual_invoice_date':'2026-07-01','forecast_energy':300,'forecast_period':'2026-07-01 / 2026-09-30',
        'settled_energy':None,'previous_energy_storage':None,'previous_billing_period':None,
        'energy_storage':{'zones':{'Strefa 1':{'dataWarehouseSummary':{'leftEnergyAmountSum':100,'factor':.8}}}}}
    values.update(updates);return types.SimpleNamespace(**values)

def sensor(cls, values=None, **kwargs):
    coordinator=types.SimpleNamespace(data=values or data(),last_update_success=True)
    return cls(coordinator,'test_1','test','Test',**kwargs)

class SensorTests(unittest.TestCase):
    def test_meter_readings_reject_stale_hour(self):
        midnight=datetime(2026,7,1,tzinfo=timezone.utc)
        records={'sensor.import':[{'start':midnight.timestamp()-3600,'state':100}],
                 'sensor.export':[{'start':midnight.timestamp()-7200,'state':200}]}
        recorder=module('homeassistant.components.recorder')
        stats=module('homeassistant.components.recorder.statistics',
                     statistics_during_period=lambda *args: records)
        with patch.dict(sys.modules, {'homeassistant.components.recorder':recorder,
                                     'homeassistant.components.recorder.statistics':stats}):
            with patch.object(sensors, 'dt_util', types.SimpleNamespace(start_of_local_day=lambda day:midnight)):
                self.assertEqual(sensors._meter_readings(None,('sensor.import','sensor.export'),[midnight.date()]),[])
                records['sensor.export'][0]['start']=midnight.timestamp()-3600
                self.assertEqual(sensors._meter_readings(None,('sensor.import','sensor.export'),[midnight.date()]),
                                 [(midnight.date(),100,200)])

    def meter_bank(self, storage=None, factor=None, step=.1):
        storage = storage if storage is not None else {
            'zones': {'Strefa 1': {
                'dataWarehouseSummary': {'leftEnergyAmountSum': 100, 'factor': .8},
                'dataWarehousePpm': [{'insertToGridDate': '2026-06-01', 'leftEnergyAmount': 100}],
            }}}
        hass=types.SimpleNamespace(config=types.SimpleNamespace(components={'recorder'}))
        coordinator=types.SimpleNamespace(data=data(energy_storage=storage),last_update_success=True)
        entity=sensors.MeterProjection(hass,coordinator,('sensor.import','sensor.export'),factor=factor,step=step)
        entity._start=date(2026,7,1)
        entity._readings=[(date(2026,7,1),1000,500)]
        entity._current_kwh=lambda meter: {'sensor.import':1010,'sensor.export':525}[meter]
        return entity

    def project(self, entity):
        with patch.object(sensors, 'dt_util', types.SimpleNamespace(now=lambda:types.SimpleNamespace(date=lambda:date(2026,7,15)))):
            return entity._project()

    def test_meter_bank_factor_precision_and_fallback(self):
        result,problem=self.project(self.meter_bank(factor=.7,step=.5))
        self.assertIsNone(problem)
        self.assertEqual((result['pozostalo'],result['factor_zrodlo'],result['dokladnosc']),(77.5,'ręczny',.5))
        entity=self.meter_bank()
        del entity.coordinator.data.energy_storage['zones']['Strefa 1']['dataWarehouseSummary']['factor']
        result,problem=self.project(entity)
        self.assertIsNone(problem)
        self.assertEqual((result['pozostalo'],result['factor_zrodlo']),(90,'domyślny'))

    def test_meter_bank_refuses_multizone_and_incomplete_data(self):
        entity=self.meter_bank()
        entity.coordinator.data.energy_storage['zones']['Strefa 2 w sumie']={}
        self.assertIn('dwustrefowe',self.project(entity)[1])
        entity=self.meter_bank(storage={'zones': {}})
        self.assertIn('partii',self.project(entity)[1])
        entity=self.meter_bank()
        entity._readings=[]
        self.assertIn('statystyk',self.project(entity)[1])
        entity=self.meter_bank()
        entity._current_kwh=lambda meter: 0
        self.assertIn('spadek',self.project(entity)[1])
        entity=self.meter_bank()
        entity._readings=[(date(2026,7,1),-1,500)]
        self.assertIn('nieprawidłowe',self.project(entity)[1])
        entity=self.meter_bank()
        entity._current_kwh=lambda meter: None
        self.assertIn('niedostępny',self.project(entity)[1])

    def test_snapshot_energy_has_no_counter_state_class(self):
        for cls in (sensors.PgeConsumedEnergySensor,sensors.PgeFeedInEnergySensor,sensors.PgeForecastEnergySensor,sensors.PgeEnergyStorageSensor,sensors.PgeBankZoneSensor):
            self.assertIsNone(cls._attr_state_class)

    def test_values_have_distinct_units_and_ids(self):
        amount=sensor(sensors.PgeSettlementValueSensor)
        actual=sensor(sensors.PgeActualInvoiceSensor)
        self.assertEqual(amount.native_value,60)
        self.assertEqual(amount._attr_native_unit_of_measurement,'PLN')
        self.assertEqual(actual.native_value,50)
        self.assertNotEqual(amount.unique_id,actual.unique_id)
        self.assertEqual(actual.extra_state_attributes['invoice_number'],'TEST/2')
        self.assertNotIn('settlement_invoice',actual.extra_state_attributes)

    def test_bank_sum_and_zone_match(self):
        bank=sensor(sensors.PgeEnergyStorageSensor)
        zone=sensor(sensors.PgeBankZoneSensor,zone='Strefa 1')
        self.assertEqual(bank.native_value,80)
        self.assertEqual(zone.native_value,80)
        self.assertEqual(bank.extra_state_attributes['factor'],.8)
        self.assertTrue(bank.extra_state_attributes['after_opust'])

    def test_bank_date_requires_valid_bank(self):
        self.assertEqual(sensor(sensors.PgeBankDateSensor).native_value,date(2026,6,30))
        self.assertFalse(sensor(sensors.PgeBankDateSensor,data(energy_storage=None)).available)
        self.assertFalse(sensor(sensors.PgeBankDateSensor,data(settlement_date='bad')).available)

    def test_failed_update_is_unavailable(self):
        entity=sensor(sensors.PgeConsumedEnergySensor)
        entity.coordinator.last_update_success=False
        self.assertFalse(entity.available)

    def test_unknown_is_not_zero(self):
        self.assertFalse(sensor(sensors.PgeSettlementValueSensor,data(settlement_amount=None)).available)
        self.assertTrue(sensor(sensors.PgeSettlementValueSensor,data(settlement_amount=0)).available)

    def setup(self, prosument, registry=(), options=None, entry_data=None, account_count=1):
        registry=Registry(registry)
        coordinator=types.SimpleNamespace(data=data(prosument=prosument),last_update_success=True,
                                          async_add_listener=lambda cb:lambda:None)
        hass=types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=lambda domain:[types.SimpleNamespace(disabled_by=None) for _ in range(account_count)]),registry=registry,data={'pge_sensor':{'test':coordinator}},
                                   async_create_task=lambda coro:coro.close())
        entry=types.SimpleNamespace(entry_id='test',data=entry_data or {'username':'test','account_id':1},title='Test',options=options or {},
                                    async_on_unload=lambda cb:None)
        added=[]
        with patch.object(sensors,'async_track_state_change_event',lambda *args:lambda:None), \
             patch.object(sensors,'async_track_time_interval',lambda *args:lambda:None):
            asyncio.run(sensors.async_setup_entry(hass,entry,added.extend))
        return added,registry

    def test_nonprosumer_bank_and_export_are_disabled_by_default(self):
        added,_=self.setup(False)
        self.assertEqual(len(added),14)
        for e in added:
            if isinstance(e,(sensors.PgeFeedInEnergySensor,sensors.PgeEnergyStorageSensor,sensors.PgeBankDateSensor)):
                self.assertFalse(e._attr_entity_registry_enabled_default)
        self.assertTrue(any(e.unique_id.endswith('_actual_invoice_amount') for e in added))

    def test_unknown_capability_is_not_treated_as_nonprosumer(self):
        added,_=self.setup(None)
        self.assertEqual(len(added),14)

    def test_disable_legacy_preserves_registry_and_user_choices(self):
        records=[types.SimpleNamespace(entity_id='sensor.old',unique_id='test_1_settled_energy',disabled_by=None),
                 types.SimpleNamespace(entity_id='sensor.bank',unique_id='test_1_energy_storage',disabled_by=Disabler.USER)]
        _,registry=self.setup(False,records)
        self.assertEqual(len(registry.entries),2)
        self.assertEqual(records[0].disabled_by,Disabler.INTEGRATION)
        self.assertEqual(records[1].disabled_by,Disabler.USER)

    def test_prosumer_can_reenable_integration_disabled_bank(self):
        record=types.SimpleNamespace(entity_id='sensor.bank',unique_id='test_1_energy_storage',disabled_by=Disabler.INTEGRATION)
        self.setup(True,[record])
        self.assertIsNone(record.disabled_by)

    def test_enabling_meters_preserves_existing_registry_ids(self):
        record=types.SimpleNamespace(entity_id='sensor.my_custom_balance',unique_id='test_1_balance',disabled_by=None)
        added,registry=self.setup(True,[record],{
            'meter_import_entity':'sensor.import',
            'meter_export_entity':'sensor.export',
            'precision':.5,
            'opust_factor':.7,
        })
        self.assertEqual(registry.entries,[record])
        self.assertEqual(record.entity_id,'sensor.my_custom_balance')
        bank=next(e for e in added if isinstance(e,sensors.PgeMeterBankSensor))
        self.assertEqual((bank.unique_id,bank._projection._step,bank._projection._factor_override),('test_1_meter_bank',.5,.7))
        meters=[e for e in added if isinstance(e,sensors.PgeMeterSensor)]
        self.assertEqual(len(meters),3)
        self.assertEqual(len({id(e._projection) for e in meters}),1)

    def test_previous_projection_and_unavailable_data(self):
        projection=self.meter_bank()
        prior={'zones':{'Strefa 1':{'dataWarehouseSummary':{'leftEnergyAmountSum':100,'factor':.8},
               'dataWarehousePpm':[{'insertToGridDate':'2025-12-01','leftEnergyAmount':100}]}}}
        projection.coordinator.data.previous_energy_storage=prior
        projection.coordinator.data.previous_billing_period='2025-07-01 / 2025-12-31'
        projection._previous_readings=[
            (date(2026,1,1),0,0),(date(2026,2,1),20,0),(date(2026,3,1),40,0),
            (date(2026,4,1),60,0),(date(2026,5,1),80,0),(date(2026,6,1),100,0),
            (date(2026,7,1),120,0)]
        with patch.object(sensors, 'dt_util', types.SimpleNamespace(now=lambda:types.SimpleNamespace(date=lambda:date(2026,7,15)))):
            result,problem=projection._project_previous()
            self.assertIsNone(problem)
            self.assertEqual((result['deficyt'],result['pozostalo']), (40,0))
            self.assertEqual((result['pobrana_faktura'],result['magazyn_z_faktury']),(100,80))
            projection._previous_readings.pop()
            self.assertIn('statystyk',projection._project_previous()[1])
            projection._previous_readings.append((date(2026,7,1),120,0))
            prior['zones']['Strefa 2']={}
            self.assertIn('dwustrefowe',projection._project_previous()[1])
            del prior['zones']['Strefa 2']
            prior['zones']['Strefa 1']['dataWarehousePpm']=[]
            self.assertIn('partii',projection._project_previous()[1])

    def test_current_deficit_and_previous_meter_reset(self):
        projection=self.meter_bank()
        projection._current_kwh=lambda meter: {'sensor.import':1100,'sensor.export':500}[meter]
        result,problem=self.project(projection)
        self.assertIsNone(problem)
        self.assertEqual((result['pozostalo'],result['deficyt']),(0,20))
        previous={'zones':{'Strefa 1':{'dataWarehouseSummary':{'leftEnergyAmountSum':0,'factor':.8}}}}
        projection.coordinator.data.previous_energy_storage=previous
        projection._previous_readings=[(date(2026,m,1),100,0) for m in range(1,7)]
        projection._previous_readings.append((date(2026,7,1),1,0))
        with patch.object(sensors, 'dt_util', types.SimpleNamespace(now=lambda:types.SimpleNamespace(date=lambda:date(2026,7,15)))):
            self.assertIn('spadek',projection._project_previous()[1])

    def test_sensors_report_shared_current_and_previous_results(self):
        projection=self.meter_bank()
        projection.current={'pozostalo':0,'deficyt':10,'deficyt_od':'2026-07',
            'liczone_od':'2026-07-01','pobrana_od_startu':90,'oddana_od_startu':0,
            'oddana_po_opuscie':0,'wygaslo':0,'factor':.8,'factor_zrodlo':'PGE','dokladnosc':.1}
        projection.previous={'deficyt':15}
        coordinator=projection.coordinator
        bank,current,previous=[cls(coordinator,'test_1','test','Test',projection) for cls in
            (sensors.PgeMeterBankSensor,sensors.PgeMeterDeficitSensor,sensors.PgeMeterPreviousDeficitSensor)]
        self.assertEqual((bank.native_value,current.native_value,previous.native_value),(0,10,15))
        self.assertEqual(current.extra_state_attributes['liczone_od'],'2026-07-01')
        self.assertEqual(current._attr_state_class,'measurement')
        self.assertIsNone(previous._attr_state_class)
        projection.current=None
        self.assertFalse(bank.available)
        self.assertFalse(current.available)
        self.assertTrue(previous.available)

    def test_new_settlement_invalidates_inflight_refresh(self):
        async def run():
            projection=self.meter_bank()
            started=asyncio.Event()
            release=asyncio.Event()
            async def executor(*args):
                started.set()
                await release.wait()
                return [(date(2026,7,1),1000,500)]
            recorder=module('homeassistant.components.recorder',
                            get_instance=lambda hass:types.SimpleNamespace(async_add_executor_job=executor))
            tasks=[]
            projection.hass.async_create_task=lambda coro:tasks.append(asyncio.create_task(coro))
            clock=types.SimpleNamespace(now=lambda:types.SimpleNamespace(date=lambda:date(2026,7,15)))
            with patch.dict(sys.modules, {'homeassistant.components.recorder':recorder}), \
                 patch.object(sensors,'dt_util',clock):
                task=asyncio.create_task(projection._async_refresh_readings())
                await started.wait()
                projection.coordinator.data.billing_period='2026-02-01 / 2026-07-31'
                projection._handle_coordinator_update()
                self.assertIsNone(projection._start)
                self.assertIsNone(projection.current)
                release.set()
                await task
                await asyncio.gather(*tasks)
                self.assertIsNone(projection.current)
                self.assertEqual(projection._readings,[])
        asyncio.run(run())
    def test_ppe_choice_changes_only_suggestions_for_new_entities(self):
        added,_=self.setup(True,entry_data={
            'username':'test','account_id':1,'account_number':'123',
            'ppe':'590123','ppe_entity_names':True,
        })
        balance=next(entity for entity in added if entity.unique_id.endswith('_balance'))
        self.assertEqual(balance.unique_id,'test_1_balance')
        self.assertEqual(balance.entity_id,'sensor.pge_590123_saldo')

    def test_ppe_applies_to_all_meter_sensors_and_preserves_registry(self):
        record=types.SimpleNamespace(entity_id='sensor.custom_bank',unique_id='test_1_meter_bank',disabled_by=None)
        added,registry=self.setup(True,[record],options={
            'meter_import_entity':'sensor.import',
            'meter_export_entity':'sensor.export',
        },entry_data={
            'username':'test','account_id':1,'account_number':'123',
            'ppe':'590123','ppe_entity_names':True,
        })
        meters={e.unique_id:e for e in added if isinstance(e,sensors.PgeMeterSensor)}
        self.assertEqual(set(meters),{'test_1_meter_bank','test_1_meter_deficit','test_1_meter_deficit_previous'})
        self.assertFalse(hasattr(meters['test_1_meter_bank'],'entity_id'))
        self.assertEqual(record.entity_id,'sensor.custom_bank')
        self.assertEqual(registry.entries,[record])
        self.assertEqual(meters['test_1_meter_deficit'].entity_id,'sensor.pge_590123_zuzycie_do_zaplaty_biezace')
        self.assertEqual(meters['test_1_meter_deficit_previous'].entity_id,'sensor.pge_590123_zuzycie_do_zaplaty_poprzednie')

    def test_multiple_accounts_keep_account_and_ppe_for_meter_sensors(self):
        added,_=self.setup(True,options={
            'meter_import_entity':'sensor.import','meter_export_entity':'sensor.export',
        },entry_data={
            'username':'test','account_id':1,'account_number':'123',
            'ppe':'590123','ppe_entity_names':True,
        },account_count=2)
        meters=[e for e in added if isinstance(e,sensors.PgeMeterSensor)]
        self.assertEqual({e.entity_id for e in meters},{
            'sensor.pge_123_590123_magazyn_biezacy',
            'sensor.pge_123_590123_zuzycie_do_zaplaty_biezace',
            'sensor.pge_123_590123_zuzycie_do_zaplaty_poprzednie',
        })

    def test_ppe_meter_entities_share_live_and_previous_projection(self):
        added,_=self.setup(True,options={
            'meter_import_entity':'sensor.import','meter_export_entity':'sensor.export',
        },entry_data={
            'username':'test','account_id':1,'account_number':'123',
            'ppe':'590123','ppe_entity_names':True,
        })
        meters={e.unique_id:e for e in added if isinstance(e,sensors.PgeMeterSensor)}
        projection=meters['test_1_meter_bank']._projection
        projection.hass.config=types.SimpleNamespace(components={'recorder'})
        projection._start=date(2026,7,1)
        projection._readings=[(date(2026,7,1),1000,500)]
        projection._current_kwh=lambda meter: {'sensor.import':1100,'sensor.export':500}[meter]
        zone={'dataWarehouseSummary':{'leftEnergyAmountSum':100,'factor':.8},
              'dataWarehousePpm':[{'insertToGridDate':'2025-12-01','leftEnergyAmount':100}]}
        projection.coordinator.data.energy_storage={'zones':{'Strefa 1':zone}}
        projection.coordinator.data.previous_energy_storage={'zones':{'Strefa 1':zone}}
        projection._previous_readings=[(date(2026,m,1),20*(m-1),0) for m in range(1,8)]
        with patch.object(sensors,'dt_util',types.SimpleNamespace(now=lambda:types.SimpleNamespace(date=lambda:date(2026,7,15)))):
            projection._recalculate()
        self.assertEqual([meters[key].native_value for key in
            ('test_1_meter_bank','test_1_meter_deficit','test_1_meter_deficit_previous')],[0,20,40])
        self.assertTrue(all(e.available for e in meters.values()))

    def test_existing_manual_entity_id_is_not_overwritten(self):
        record=types.SimpleNamespace(
            entity_id='sensor.my_custom_balance',
            unique_id='test_1_balance',
            disabled_by=None,
        )
        added,registry=self.setup(True,[record],entry_data={
            'username':'test','account_id':1,'account_number':'123',
            'ppe':'590123','ppe_entity_names':True,
        })
        balance=next(entity for entity in added if entity.unique_id.endswith('_balance'))
        self.assertEqual(record.entity_id,'sensor.my_custom_balance')
        self.assertEqual(record.unique_id,'test_1_balance')
        self.assertFalse(hasattr(balance,'entity_id'))
        self.assertEqual(len(registry.entries),1)

    def test_missing_ppe_keeps_existing_entity_naming(self):
        added,_=self.setup(True,entry_data={
            'username':'test','account_id':1,'account_number':'123',
            'ppe_entity_names':True,
        })
        balance=next(entity for entity in added if entity.unique_id.endswith('_balance'))
        self.assertEqual(balance.entity_id,'sensor.pge_saldo')

if __name__=='__main__':unittest.main()
