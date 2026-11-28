"""Exercise account repair without a live PGE account or Home Assistant."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parents[1] / "custom_components" / "pge_sensor"
PACKAGE = "pge_repairs_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = pkg


def module(name, **members):
    result = types.ModuleType(name)
    result.__dict__.update(members)
    return result


class Flow:
    def async_abort(self, **kwargs):
        return {"type": "abort", **kwargs}

    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}

    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}


class ScraperError(Exception):
    pass


class Scraper:
    accounts = []
    error = None

    def __init__(self, *args, **kwargs):
        pass

    def get_billing_accounts(self):
        if self.error:
            raise self.error
        return self.accounts


issues = {}
stubs = {
    "voluptuous": module("voluptuous", Schema=lambda value: value),
    "homeassistant": module("homeassistant"),
    "homeassistant.components": module("homeassistant.components"),
    "homeassistant.components.repairs": module("homeassistant.components.repairs", RepairsFlow=Flow),
    "homeassistant.core": module("homeassistant.core", HomeAssistant=object, callback=lambda fn: fn),
    "homeassistant.const": module("homeassistant.const", CONF_USERNAME="username", CONF_PASSWORD="password"),
    "homeassistant.data_entry_flow": module("homeassistant.data_entry_flow", FlowResult=dict),
    "homeassistant.helpers": module("homeassistant.helpers"),
    "homeassistant.helpers.issue_registry": module(
        "homeassistant.helpers.issue_registry",
        IssueSeverity=types.SimpleNamespace(WARNING="warning"),
        async_create_issue=lambda hass, domain, issue_id, **kwargs: issues.update({issue_id: kwargs}),
        async_delete_issue=lambda hass, domain, issue_id: issues.pop(issue_id, None),
    ),
    "homeassistant.util": module("homeassistant.util", slugify=lambda value: value.lower()),
    PACKAGE + ".api": module(PACKAGE + ".api", PgeScraper=Scraper, PgeScraperError=ScraperError),
}
spec = importlib.util.spec_from_file_location(PACKAGE + ".repairs", ROOT / "repairs.py")
repairs = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = repairs
with patch.dict(sys.modules, stubs):
    spec.loader.exec_module(repairs)

from pge_repairs_test.accounts import find_account_successor


class ConfigFlowStub:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__()


config_stubs = {
    **stubs,
    "homeassistant.config_entries": module("homeassistant.config_entries", ConfigFlow=ConfigFlowStub),
}
config_stubs[PACKAGE + ".api"].describe_billing_account = lambda account: "account"
config_spec = importlib.util.spec_from_file_location(PACKAGE + ".config_flow", ROOT / "config_flow.py")
config_flow = importlib.util.module_from_spec(config_spec)
sys.modules[config_spec.name] = config_flow
with patch.dict(sys.modules, config_stubs):
    config_spec.loader.exec_module(config_flow)


class CoordinatorStub:
    def __init__(self, hass, logger, *, name, update_interval):
        self.hass = hass
        self.update_interval = update_interval

    def __class_getitem__(cls, item):
        return cls


class UpdateFailed(Exception):
    pass


coordinator_stubs = {
    **stubs,
    "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=object),
    "homeassistant.helpers.update_coordinator": module(
        "homeassistant.helpers.update_coordinator",
        DataUpdateCoordinator=CoordinatorStub, UpdateFailed=UpdateFailed,
    ),
}
coordinator_stubs[PACKAGE + ".api"].BalanceInfo = object
coordinator_spec = importlib.util.spec_from_file_location(PACKAGE + ".coordinator", ROOT / "coordinator.py")
coordinator = importlib.util.module_from_spec(coordinator_spec)
sys.modules[coordinator_spec.name] = coordinator
with patch.dict(sys.modules, coordinator_stubs):
    coordinator_spec.loader.exec_module(coordinator)


def account(account_id, archived, ppes=("ppe1",)):
    return {"id": account_id, "archived": archived, "accountNumber": str(account_id * 100),
            "ppms": [{"number": ppe} for ppe in ppes]}


class Entries:
    def __init__(self, entries):
        self.entries = entries
        self.reloaded = []
        self.reload_result = True

    def async_entries(self, domain):
        return self.entries

    def async_get_entry(self, entry_id):
        return next((entry for entry in self.entries if entry.entry_id == entry_id), None)

    def async_update_entry(self, entry, **kwargs):
        for key, value in kwargs.items():
            setattr(entry, key, value)

    async def async_reload(self, entry_id):
        self.reloaded.append(entry_id)
        return self.reload_result


def entry(account_id=1, unique_id="user_1", entry_id="old"):
    return types.SimpleNamespace(entry_id=entry_id, title="Original",
                                 unique_id=unique_id,
                                 data={"username": "User", "password": "secret", "account_id": account_id,
                                       "account_number": str(account_id * 100)})


class RepairTests(unittest.TestCase):
    def setUp(self):
        issues.clear()
        Scraper.error = None
        Scraper.accounts = [account(1, True), account(2, False)]
        self.entry = entry()
        self.entries = Entries([self.entry])
        self.hass = types.SimpleNamespace(config_entries=self.entries)

        async def executor(func):
            return func()
        self.hass.async_add_executor_job = executor

    def flow(self):
        result = repairs.AccountReplacedRepairFlow({"entry_id": "old", "account_id": 2, "ppe": "ppe1"})
        result.hass = self.hass
        return result

    def test_detects_only_explicit_unambiguous_single_ppe_replacement(self):
        self.assertEqual(find_account_successor(Scraper.accounts, 1)[1]["id"], 2)
        variants = [
            [account(1, False), account(2, False)],
            [account(2, False)],
            [account(1, True, ()), account(2, False)],
            [account(1, True, ("ppe1", "ppe2")), account(2, False)],
            [account(1, True), account(2, False, ("ppe1", "ppe2"))],
            [account(1, True), account(2, False), account(3, False)],
            [account(1, True), account(2, False), account(3, None)],
            [account(1, True), account(2, None)],
            [account(1, True), account(1, True), account(2, False)],
        ]
        for accounts in variants:
            with self.subTest(accounts=accounts):
                self.assertIsNone(find_account_successor(accounts, 1))

    def test_issue_created_and_removed_when_match_disappears(self):
        repairs.async_check_account_replacement(self.hass, self.entry, Scraper.accounts)
        self.assertEqual(issues["account_replaced_old"]["data"]["ppe"], "ppe1")
        repairs.async_check_account_replacement(self.hass, self.entry, [account(1, False)])
        self.assertFalse(issues)

    def test_issue_is_detected_even_when_old_account_balance_fails(self):
        async def executor(func, *args):
            return func(*args)
        self.hass.async_add_executor_job = executor
        instance = coordinator.PgeEbokCoordinator(self.hass, "User", "secret", 1, self.entry)
        def fail_balance(account_id):
            raise ScraperError("archived")
        instance._api.get_balance_details = fail_balance
        with self.assertRaises(UpdateFailed):
            asyncio.run(instance._async_update_data())
        self.assertIn("account_replaced_old", issues)

    def test_confirmation_keeps_slug_and_updates_only_entry(self):
        flow = self.flow()
        self.assertEqual(asyncio.run(flow.async_step_init())["type"], "form")
        result = asyncio.run(flow.async_step_confirm({}))
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(self.entry.data["entity_slug"], "user_1")
        self.assertEqual(self.entry.data["account_id"], 2)
        self.assertEqual(self.entry.unique_id, "user_2")
        self.assertEqual(self.entries.reloaded, ["old"])

    def test_repeated_replacement_preserves_original_slug(self):
        self.entry.data.update(account_id=2, entity_slug="user_1")
        Scraper.accounts = [account(2, True), account(3, False)]
        flow = repairs.AccountReplacedRepairFlow({"entry_id": "old", "account_id": 3, "ppe": "ppe1"})
        flow.hass = self.hass
        asyncio.run(flow.async_step_confirm({}))
        self.assertEqual(self.entry.data["entity_slug"], "user_1")

    def test_original_slug_stays_reserved_against_future_account_creation(self):
        self.entry.data.update(account_id=2, entity_slug="user_1")
        self.assertTrue(config_flow._slug_in_use([self.entry], "User", 1))
        self.assertFalse(config_flow._slug_in_use([self.entry], "User", 3))

    def test_conflict_detected_even_without_matching_entry_unique_id(self):
        self.entries.entries.append(entry(2, "legacy", "other"))
        result = asyncio.run(self.flow().async_step_confirm({}))
        self.assertEqual(result["reason"], "new_account_configured")
        self.assertEqual(self.entry.data["account_id"], 1)

    def test_revalidates_before_confirmation(self):
        flow = self.flow()
        asyncio.run(flow.async_step_init())
        Scraper.accounts.append(account(3, False))
        self.assertEqual(asyncio.run(flow.async_step_confirm({}))["reason"], "account_unavailable")
        self.assertEqual(self.entry.data["account_id"], 1)

    def test_connection_and_reload_failures_are_reported(self):
        Scraper.error = ScraperError("offline")
        self.assertEqual(asyncio.run(self.flow().async_step_confirm({}))["reason"], "cannot_connect")
        Scraper.error = None
        self.entries.reload_result = False
        self.assertEqual(asyncio.run(self.flow().async_step_confirm({}))["reason"], "reload_failed")
        self.assertEqual(self.entry.data["entity_slug"], "user_1")


if __name__ == "__main__":
    unittest.main()
