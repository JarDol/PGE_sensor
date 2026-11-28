"""PPE entity-name choices are kept across new account entries."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "pge_sensor"
PACKAGE = "pge_config_flow_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = pkg


class Marker:
    def __init__(self, key, default=None):
        self.key = key
        self.default = default

    def __hash__(self):
        return hash(self.key)

    def __eq__(self, other):
        return self.key == getattr(other, "key", other)


class Schema:
    def __init__(self, schema):
        self.schema = schema


class ConfigFlow:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__()

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        return None

    def _async_current_entries(self):
        return []

    def async_show_form(self, **kwargs):
        return kwargs

    def async_create_entry(self, **kwargs):
        return kwargs


def module(name, **members):
    result = types.ModuleType(name)
    result.__dict__.update(members)
    return result


vol = module(
    "voluptuous",
    Required=lambda key, default=None: Marker(key, default),
    Optional=lambda key, default=None, description=None: Marker(key, default),
    Schema=Schema,
    In=lambda values: values,
)
config_entries = module(
    "homeassistant.config_entries",
    ConfigFlow=ConfigFlow,
    OptionsFlow=ConfigFlow,
    SOURCE_IMPORT="import",
)
stubs = {
    "voluptuous": vol,
    "homeassistant": module("homeassistant"),
    "homeassistant.components": module("homeassistant.components"),
    "homeassistant.components.sensor": module(
        "homeassistant.components.sensor", SensorDeviceClass=types.SimpleNamespace(ENERGY="energy")
    ),
    "homeassistant.config_entries": config_entries,
    "homeassistant.const": module(
        "homeassistant.const", CONF_USERNAME="username", CONF_PASSWORD="password"
    ),
    "homeassistant.core": module("homeassistant.core", HomeAssistant=object, callback=lambda fn: fn),
    "homeassistant.data_entry_flow": module("homeassistant.data_entry_flow", FlowResult=dict),
    "homeassistant.helpers": module("homeassistant.helpers"),
    "homeassistant.helpers.selector": module(
        "homeassistant.helpers.selector",
        EntitySelector=lambda config: config, EntitySelectorConfig=lambda **kwargs: kwargs,
        NumberSelector=lambda config: config, NumberSelectorConfig=lambda **kwargs: kwargs,
        NumberSelectorMode=types.SimpleNamespace(BOX="box"),
        SelectSelector=lambda config: config, SelectSelectorConfig=lambda **kwargs: kwargs,
        SelectSelectorMode=types.SimpleNamespace(DROPDOWN="dropdown"),
    ),
    PACKAGE + ".api": module(
        PACKAGE + ".api",
        PgeScraper=object,
        PgeScraperError=RuntimeError,
        describe_billing_account=lambda account: account.get("label", "PGE"),
    ),
}
spec = importlib.util.spec_from_file_location(PACKAGE + ".config_flow", ROOT / "config_flow.py")
config_flow = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = config_flow
with patch.dict(sys.modules, stubs):
    spec.loader.exec_module(config_flow)


class ConfigFlowTests(unittest.TestCase):
    def test_choice_is_optional_and_defaults_to_existing_naming(self):
        flow = config_flow.PgeEbokConfigFlow()
        result = asyncio.run(flow.async_step_user())
        choice = next(
            key for key in result["data_schema"].schema
            if getattr(key, "key", key) == "ppe_entity_names"
        )
        self.assertFalse(choice.default)

    def test_finish_persists_choice_and_only_one_known_ppe(self):
        flow = config_flow.PgeEbokConfigFlow()
        flow._username = "user"
        flow._password = "secret"
        flow._use_ppe_entity_names = True
        asyncio.run(flow._async_finish({
            "id": 12,
            "accountNumber": "123",
            "ppms": [{"ppmNumber": "590123"}],
        }))
        data = asyncio.run(flow.async_step_meters({}))
        self.assertTrue(data["data"]["ppe_entity_names"])
        self.assertEqual(data["data"]["ppe"], "590123")
        self.assertEqual(data["data"]["account_id"], 12)

    def test_disabled_choice_is_persisted_without_a_ppe(self):
        flow = config_flow.PgeEbokConfigFlow()
        flow._username = "user"
        flow._password = "secret"
        asyncio.run(flow._async_finish({
            "id": 12,
            "ppms": [{"number": "590123"}],
        }))
        data = asyncio.run(flow.async_step_meters({}))
        self.assertFalse(data["data"]["ppe_entity_names"])
        self.assertNotIn("ppe", data["data"])

    def test_multiple_or_missing_points_do_not_guess_a_ppe(self):
        flow = config_flow.PgeEbokConfigFlow()
        flow._username = "user"
        flow._password = "secret"
        flow._use_ppe_entity_names = True

        for account in (
            {"id": 12, "ppms": [{"number": "1"}, {"number": "2"}]},
            {"id": 12, "ppms": []},
            {"id": 12, "ppms": [{"number": "1"}, {}]},
        ):
            asyncio.run(flow._async_finish(account))
            data = asyncio.run(flow.async_step_meters({}))
            self.assertTrue(data["data"]["ppe_entity_names"])
            self.assertNotIn("ppe", data["data"])

    def test_all_accounts_import_carries_ppe_choice(self):
        flow = config_flow.PgeEbokConfigFlow()
        flow._username = "user"
        flow._password = "secret"
        flow._use_ppe_entity_names = True
        flow._available = [
            {"id": 1, "accountNumber": "101", "ppms": [{"number": "5901"}]},
            {"id": 2, "accountNumber": "102", "ppms": [{"number": "5902"}]},
        ]
        queued = []

        class FlowManager:
            async def async_init(self, domain, context, data):
                return data

        flow.hass = types.SimpleNamespace(
            config_entries=types.SimpleNamespace(flow=FlowManager()),
            async_create_task=queued.append,
        )

        async def select_all():
            await flow.async_step_select_point({"point": config_flow.ALL_POINTS_KEY})
            self.assertEqual(queued, [])
            invalid = await flow.async_step_meters({"meter_import_entity": "sensor.import"})
            self.assertEqual(invalid["errors"]["base"], "meters_incomplete")
            self.assertEqual(queued, [])
            first = await flow.async_step_meters({})
            return first, await queued[0]

        first, queued_entry = asyncio.run(select_all())
        self.assertEqual(first["data"]["ppe"], "5901")
        self.assertTrue(first["data"]["ppe_entity_names"])
        self.assertEqual(queued_entry["ppe"], "5902")
        self.assertTrue(queued_entry["ppe_entity_names"])

        imported = config_flow.PgeEbokConfigFlow()
        entry = asyncio.run(imported.async_step_import({
            "username": "user",
            "password": "secret",
            "account_id": 2,
            "ppe_entity_names": True,
            "ppe": "5902",
        }))
        self.assertTrue(entry["data"]["ppe_entity_names"])
        self.assertEqual(entry["data"]["ppe"], "5902")

    def test_meter_options_are_per_account_and_clearable(self):
        entry = types.SimpleNamespace(options={
            "meter_import_entity": "sensor.import", "meter_export_entity": "sensor.export",
            "precision": 0.5, "opust_factor": 0.7,
        })
        flow = config_flow.PgeOptionsFlow(entry)
        invalid = asyncio.run(flow.async_step_init({
            "meter_import_entity": "sensor.same", "meter_export_entity": "sensor.same",
        }))
        self.assertEqual(invalid["errors"]["base"], "meters_identical")
        cleared = asyncio.run(flow.async_step_init({"precision": "0.1"}))
        self.assertEqual(cleared["data"], {"precision": 0.1})


if __name__ == "__main__":
    unittest.main()
