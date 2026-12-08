"""Constants for the Tandoor Groceries integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "tandoor_groceries"

DEFAULT_URL: Final = "https://tandoor.example.com"

# Tandoor's largest page size (DefaultPagination.max_page_size in Tandoor 2.7.9).
PAGE_SIZE: Final = 200

# Tandoor returns at most this many shopping-list entries (ShoppingListEntryViewSet slices at 1000).
SHOPPING_LIST_CAP: Final = 1000

# The Tandoor unit for counted things. A Pantry entry must have a unit, so "3 onions" with no unit
# on the shopping list is the same as 3 "piece" in the Pantry.
COUNT_UNIT: Final = "piece"

# Seconds before a single request to Tandoor gives up.
REQUEST_TIMEOUT: Final = 30
