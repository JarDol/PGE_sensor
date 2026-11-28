"""Constants for the PGE Sensor integration."""
from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

DOMAIN = "pge_sensor"
DEFAULT_TIMEOUT = 15
CONF_ACCOUNT_ID = "account_id"
CONF_PPE = "ppe"
CONF_PPE_ENTITY_NAMES = "ppe_entity_names"

__all__ = [
    "DOMAIN", "CONF_USERNAME", "CONF_PASSWORD", "DEFAULT_TIMEOUT",
    "CONF_ACCOUNT_ID", "CONF_PPE", "CONF_PPE_ENTITY_NAMES",
]
