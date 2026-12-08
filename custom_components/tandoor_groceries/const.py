"""Constants for the Tandoor Groceries integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "tandoor_groceries"

LOGGER = logging.getLogger(__package__)

DEFAULT_URL: Final = "https://tandoor.example.com"

# Saved in the config entry next to the URL and token (CONF_URL, CONF_API_TOKEN): whose token it
# is. Reauth and reconfigure refuse a token that belongs to anyone else.
CONF_USER_ID: Final = "user_id"
CONF_USERNAME: Final = "username"

# Options: how often the shopping list is read, in seconds.
DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 300

# Tandoor's largest page size (DefaultPagination.max_page_size in Tandoor 2.7.9).
PAGE_SIZE: Final = 200

# Tandoor returns at most this many shopping-list entries (ShoppingListEntryViewSet slices at 1000).
SHOPPING_LIST_CAP: Final = 1000

# The Tandoor unit for counted things. A Pantry entry must have a unit, so "3 onions" with no unit
# on the shopping list is the same as 3 "piece" in the Pantry.
COUNT_UNIT: Final = "piece"

# Seconds before a single request to Tandoor gives up.
REQUEST_TIMEOUT: Final = 30
