"""DataUpdateCoordinator for the PGE Sensor integration."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import BalanceInfo, PgeScraper, PgeScraperError
from .const import DEFAULT_TIMEOUT
from .repairs import async_check_account_replacement

SCAN_INTERVAL = timedelta(hours=8)
RETRY_INTERVAL = timedelta(minutes=30)
_LOGGER = logging.getLogger(__name__)


class PgeEbokCoordinator(DataUpdateCoordinator[BalanceInfo]):
    """Coordinator responsible for fetching balance information."""

    def __init__(
        self,
        hass: HomeAssistant,
        username: str,
        password: str,
        account_id: int | None = None,
        entry: ConfigEntry | None = None,
    ) -> None:
        self._api = PgeScraper(username, password, timeout=DEFAULT_TIMEOUT)
        self._username = username
        self._account_id = account_id
        self._entry = entry
        name = f"PGE Sensor ({username})" if account_id is None else f"PGE Sensor ({username} / {account_id})"
        super().__init__(
            hass,
            _LOGGER,
            name=name,
            update_interval=SCAN_INTERVAL,
        )

    async def _async_update_data(self) -> BalanceInfo:
        if self._entry is not None and self._account_id is not None:
            try:
                accounts = await self.hass.async_add_executor_job(self._api.get_billing_accounts)
            except (PgeScraperError, ValueError, TypeError) as err:
                _LOGGER.warning("Unable to check billing account replacement: %s", err)
            else:
                async_check_account_replacement(self.hass, self._entry, accounts)
        try:
            data = await self.hass.async_add_executor_job(self._api.get_balance_details, self._account_id)
            self._ensure_interval(SCAN_INTERVAL)
            return data
        except PgeScraperError as err:
            self._ensure_interval(RETRY_INTERVAL)
            raise UpdateFailed(str(err)) from err
        except Exception as err:  # pragma: no cover - defensive guard
            self._ensure_interval(RETRY_INTERVAL)
            raise UpdateFailed(f"Unexpected coordinator error: {err}") from err

    @property
    def username(self) -> str:
        return self._username

    def _ensure_interval(self, interval: timedelta) -> None:
        if self.update_interval != interval:
            self.update_interval = interval
