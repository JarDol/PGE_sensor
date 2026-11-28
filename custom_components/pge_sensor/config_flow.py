"""Config flow for the PGE Sensor integration."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from .accounts import single_ppe_for_entity_names
from .api import PgeScraper, PgeScraperError, describe_billing_account
from .const import CONF_ACCOUNT_ID, CONF_PPE, CONF_PPE_ENTITY_NAMES, DOMAIN

ALL_POINTS_KEY = "__all__"


def _ppe_name_data(account: dict[str, Any], enabled: bool) -> dict[str, Any]:
    """Persist the choice and only use a PPE when PGE identifies exactly one."""
    data: dict[str, Any] = {CONF_PPE_ENTITY_NAMES: enabled}
    ppe = single_ppe_for_entity_names(account)
    if enabled and ppe:
        data[CONF_PPE] = ppe
    return data


async def _async_fetch_accounts(hass: HomeAssistant, data: dict[str, Any]) -> list[dict]:
    def _fetch() -> list[dict]:
        scraper = PgeScraper(data[CONF_USERNAME], data[CONF_PASSWORD])
        return scraper.get_billing_accounts()

    return await hass.async_add_executor_job(_fetch)


class PgeEbokConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for PGE Sensor."""

    VERSION = 1

    def __init__(self) -> None:
        self._username: str | None = None
        self._password: str | None = None
        self._accounts: list[dict] = []
        self._available: list[dict] = []
        self._use_ppe_entity_names = False

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME]
            self._use_ppe_entity_names = user_input.get(CONF_PPE_ENTITY_NAMES, False)
            try:
                accounts = await _async_fetch_accounts(self.hass, user_input)
            except PgeScraperError as exc:
                if "incorrect credentials" in str(exc):
                    errors["base"] = "invalid_auth"
                else:
                    errors["base"] = "cannot_connect"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._username = username
                self._password = user_input[CONF_PASSWORD]
                self._accounts = accounts

                existing_ids = {
                    entry.data.get(CONF_ACCOUNT_ID)
                    for entry in self._async_current_entries()
                    if entry.data[CONF_USERNAME].lower() == username.lower()
                }
                self._available = [acc for acc in accounts if acc.get("id") not in existing_ids]

                if not accounts:
                    # No billing accounts reported at all; fall back to a single
                    # entry without an account id (legacy single-account behavior).
                    return await self._async_finish({})
                if not self._available:
                    return self.async_abort(reason="already_configured")
                if len(self._available) == 1:
                    return await self._async_finish(self._available[0])
                return await self.async_step_select_point()

        data_schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): str,
                vol.Optional(CONF_PPE_ENTITY_NAMES, default=False): bool,
            }
        )

        return self.async_show_form(step_id="user", data_schema=data_schema, errors=errors)

    async def async_step_select_point(self, user_input: dict[str, str] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        options = {ALL_POINTS_KEY: f"Wszystkie konta rozliczeniowe ({len(self._available)})"}
        options.update({str(acc["id"]): describe_billing_account(acc) for acc in self._available})

        if user_input is not None:
            choice = user_input["point"]
            if choice == ALL_POINTS_KEY:
                first, *rest = self._available
                for acc in rest:
                    self.hass.async_create_task(
                        self.hass.config_entries.flow.async_init(
                            DOMAIN,
                            context={"source": config_entries.SOURCE_IMPORT},
                            data={
                                CONF_USERNAME: self._username,
                                CONF_PASSWORD: self._password,
                                CONF_ACCOUNT_ID: acc["id"],
                                "label": describe_billing_account(acc),
                                "account_number": acc.get("accountNumber"),
                                **_ppe_name_data(acc, self._use_ppe_entity_names),
                            },
                        )
                    )
                return await self._async_finish(first)

            chosen = next((acc for acc in self._available if str(acc["id"]) == choice), None)
            if chosen is None:
                errors["base"] = "unknown"
            else:
                return await self._async_finish(chosen)

        data_schema = vol.Schema({vol.Required("point", default=ALL_POINTS_KEY): vol.In(options)})
        return self.async_show_form(step_id="select_point", data_schema=data_schema, errors=errors)

    async def async_step_import(self, import_data: dict[str, Any]) -> FlowResult:
        """Create an entry queued by the "all points" selection, without further prompts."""
        username = import_data[CONF_USERNAME]
        account_id = import_data[CONF_ACCOUNT_ID]

        await self.async_set_unique_id(f"{username.lower()}_{account_id}")
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=import_data.get("label") or f"{username} ({account_id})",
            data={
                CONF_USERNAME: username,
                CONF_PASSWORD: import_data[CONF_PASSWORD],
                CONF_ACCOUNT_ID: account_id,
                "account_number": import_data.get("account_number"),
                **{
                    key: import_data[key]
                    for key in (CONF_PPE, CONF_PPE_ENTITY_NAMES)
                    if key in import_data
                },
            },
        )

    async def _async_finish(self, account: dict) -> FlowResult:
        account_id = account.get("id")
        unique_id = f"{self._username.lower()}_{account_id}" if account_id is not None else self._username.lower()
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        data: dict[str, Any] = {CONF_USERNAME: self._username, CONF_PASSWORD: self._password}
        if account_id is not None:
            data[CONF_ACCOUNT_ID] = account_id
            if account.get("accountNumber"):
                data["account_number"] = str(account["accountNumber"])
        data.update(_ppe_name_data(account, self._use_ppe_entity_names))

        title = describe_billing_account(account) if account else self._username
        return self.async_create_entry(title=title, data=data)
