"""Offer a safe switch when PGE replaces an archived billing account."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import slugify

from .accounts import describe_billing_account, find_account_successor
from .api import PgeScraper, PgeScraperError
from .const import CONF_ACCOUNT_ID, CONF_ENTITY_SLUG, CONF_PASSWORD, CONF_USERNAME, DOMAIN

_LOGGER = logging.getLogger(__name__)


def _issue_id(entry_id: str) -> str:
    return f"account_replaced_{entry_id}"


@callback
def async_delete_account_issue(hass: HomeAssistant, entry: Any) -> None:
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry.entry_id))


@callback
def async_check_account_replacement(hass: HomeAssistant, entry: Any, accounts: list[dict]) -> None:
    match = find_account_successor(accounts, entry.data.get(CONF_ACCOUNT_ID))
    if match is None:
        async_delete_account_issue(hass, entry)
        return
    ppe, successor = match
    ir.async_create_issue(
        hass, DOMAIN, _issue_id(entry.entry_id),
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="account_replaced",
        translation_placeholders={
            "title": entry.title,
            "ppe": ppe,
            "old_account": str(entry.data.get("account_number") or entry.data[CONF_ACCOUNT_ID]),
            "new_account": str(successor.get("accountNumber") or successor["id"]),
        },
        data={"entry_id": entry.entry_id, "account_id": successor["id"], "ppe": ppe},
    )


def _conflicting_entry(hass: HomeAssistant, entry: Any, account_id: Any) -> Any | None:
    username = entry.data[CONF_USERNAME].lower()
    unique_id = f"{username}_{account_id}"
    return next((
        other for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id and (
            other.unique_id == unique_id or (
                other.data.get(CONF_USERNAME, "").lower() == username
                and str(other.data.get(CONF_ACCOUNT_ID)) == str(account_id)
            )
        )
    ), None)


class AccountReplacedRepairFlow(RepairsFlow):
    def __init__(self, data: dict[str, Any]) -> None:
        self._entry_id = data["entry_id"]
        self._account_id = data["account_id"]
        self._ppe = data["ppe"]

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_unavailable")
        scraper = PgeScraper(entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
        try:
            accounts = await self.hass.async_add_executor_job(scraper.get_billing_accounts)
        except (PgeScraperError, ValueError, TypeError) as err:
            _LOGGER.warning("Unable to recheck billing account replacement: %s", err)
            return self.async_abort(reason="cannot_connect")
        match = find_account_successor(accounts, entry.data.get(CONF_ACCOUNT_ID))
        if match is None or match[0] != self._ppe or str(match[1]["id"]) != str(self._account_id):
            return self.async_abort(reason="account_unavailable")
        ppe, account = match
        if other := _conflicting_entry(self.hass, entry, account["id"]):
            return self.async_abort(reason="new_account_configured", description_placeholders={"other": other.title})

        if user_input is None:
            return self.async_show_form(
                step_id="confirm", data_schema=vol.Schema({}),
                description_placeholders={
                    "title": entry.title, "ppe": ppe,
                    "old_account": str(entry.data.get("account_number") or entry.data[CONF_ACCOUNT_ID]),
                    "new_account": str(account.get("accountNumber") or account["id"]),
                },
            )

        old_id = entry.data[CONF_ACCOUNT_ID]
        slug = entry.data.get(CONF_ENTITY_SLUG) or slugify(f"{entry.data[CONF_USERNAME]}_{old_id}")
        data = {**entry.data, CONF_ACCOUNT_ID: account["id"], CONF_ENTITY_SLUG: slug}
        data.pop("account_number", None)
        if account.get("accountNumber"):
            data["account_number"] = str(account["accountNumber"])
        self.hass.config_entries.async_update_entry(
            entry, data=data, title=describe_billing_account(account),
            unique_id=f"{entry.data[CONF_USERNAME].lower()}_{account['id']}",
        )
        if not await self.hass.config_entries.async_reload(entry.entry_id):
            return self.async_abort(reason="reload_failed")
        async_delete_account_issue(self.hass, entry)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    return AccountReplacedRepairFlow(data or {})
