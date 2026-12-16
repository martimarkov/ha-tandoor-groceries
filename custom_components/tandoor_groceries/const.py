"""Constants for the Tandoor Groceries integration."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Final

DOMAIN: Final = "tandoor_groceries"

LOGGER = logging.getLogger(__package__)

DEFAULT_URL: Final = "https://tandoor.example.com"

# Saved in the config entry next to the URL and token (CONF_URL, CONF_API_TOKEN): whose token it
# is. Reauth and reconfigure refuse a token that belongs to anyone else.
CONF_USER_ID: Final = "user_id"
CONF_USERNAME: Final = "username"

# The groceries gateway (PLAN.md 3.2, 4.3), saved in the config entry too; both absent when it
# was skipped. A gateway reauth is started with REAUTH_GATEWAY set in its data, so the flow asks
# for the gateway's token rather than Tandoor's.
CONF_GATEWAY_URL: Final = "gateway_url"
CONF_GATEWAY_TOKEN: Final = "gateway_token"
DEFAULT_GATEWAY_URL: Final = "http://groceries.example.com:7880"
REAUTH_GATEWAY: Final = "gateway"

# Options: how often the shopping list is read, in seconds.
DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 300
# Options for the Pantry (PLAN.md 3.2): the count unit (a unit name, default COUNT_UNIT), the
# Pantry place things are booked into when none is given (a place id, or None), and the places
# whose entries are taken off the list (place ids; empty means all of our household's).
CONF_COUNT_UNIT: Final = "count_unit"
CONF_DEFAULT_LOCATION: Final = "default_location"
CONF_COUNTED_LOCATIONS: Final = "counted_locations"
# Options for the basket (PLAN.md 5.5, answer 35), shown only when a gateway is set: the mode,
# the shop a basket is built for, and how packs are chosen. Their defaults are in options.py.
CONF_MODE: Final = "mode"
CONF_RETAILER: Final = "retailer"
CONF_PACK_CHOICE: Final = "pack_choice"
# Options for approving the basket (PLAN.md 5.6): the spending limit in pounds, the Home Assistant
# users who may approve it, each with the notify service of their phone, and how long an approval
# stays valid, in minutes from the Approve tap. Their defaults are in options.py.
CONF_LIMIT: Final = "limit"
CONF_APPROVERS: Final = "approvers"
CONF_APPROVAL_EXPIRY: Final = "approval_expiry"
# One approver in the saved options: ``{"user_id": <Home Assistant user id>, "notify": <the
# notify service's name, such as mobile_app_phone_a, or None>}``.
CONF_USER: Final = "user_id"
CONF_NOTIFY: Final = "notify"
DEFAULT_LIMIT: Final = 120
MIN_LIMIT: Final = 1
MAX_LIMIT: Final = 1000
DEFAULT_APPROVAL_EXPIRY: Final = 30
MIN_APPROVAL_EXPIRY: Final = 5
MAX_APPROVAL_EXPIRY: Final = 240
MAX_APPROVERS: Final = 4
# The delivery charge of a basket under the shop's free-delivery threshold (the slot list shows
# the price for a basket over it): the threshold and the charge, in pounds, and the shops this
# applies to, by the gateway's id. Other shops' slot prices are used as listed.
CONF_LOW_BASKET_THRESHOLD: Final = "low_basket_threshold"
CONF_LOW_BASKET_CHARGE: Final = "low_basket_charge"
DEFAULT_LOW_BASKET_THRESHOLD: Final = 50
MIN_LOW_BASKET_THRESHOLD: Final = 0
MAX_LOW_BASKET_THRESHOLD: Final = 1000
DEFAULT_LOW_BASKET_CHARGE: Final = 7.5
MIN_LOW_BASKET_CHARGE: Final = 0
MAX_LOW_BASKET_CHARGE: Final = 50
LOW_BASKET_RETAILERS: Final = frozenset({"sainsburys"})
# The foods that are never shopping (PLAN.md 4.22): patterns matched against a food's name, one
# per line in the options form (fnmatch style: * stands for anything, case ignored). A food
# that matches is left out of the basket as "skipped": it is never searched or priced.
CONF_SKIP_FOODS: Final = "skip_foods"
DEFAULT_SKIP_FOODS: Final = ("water", "water for *", "reserved *water")
MAX_SKIP_FOODS: Final = 100
MAX_SKIP_LENGTH: Final = 100
# The optional AI check of the basket's product matches (basket/ai_check.py), made through Home
# Assistant's own AI Task, so no key is kept here: ``ai_entity`` is an ``ai_task`` entity, empty (the
# default) for no check; ``ai_timeout`` is how many seconds one check may take before it is given up.
CONF_AI_ENTITY: Final = "ai_entity"
CONF_AI_TIMEOUT: Final = "ai_timeout"
AI_TASK_DOMAIN: Final = "ai_task"
DEFAULT_AI_TIMEOUT: Final = 60
MIN_AI_TIMEOUT: Final = 10
MAX_AI_TIMEOUT: Final = 300
# The modes HA may ask for, lowest first. The gateway's GATEWAY_MAX_MODE caps them, and may
# also be "pay", which comes later (C6).
MODES: Final = ("dry", "trolley", "live")
GATEWAY_MODES: Final = ("dry", "trolley", "live", "pay")
# The gateway's built-in pretend shop (GATEWAY_FAKE_SHOP); never a real supermarket.
FAKE_RETAILER: Final = "fake"

# Polling (PLAN.md 3.3). Every FULL_READ_EVERY-th shopping-list read is a full read, which
# catches deleted entries; the others ask only for entries changed since the cursor: Tandoor's
# own clock at the previous read, minus CURSOR_MARGIN.
FULL_READ_EVERY: Final = 10
CURSOR_MARGIN: Final = timedelta(seconds=2)
PANTRY_INTERVAL: Final = timedelta(minutes=5)
LOCATIONS_INTERVAL: Final = timedelta(hours=1)
TOKEN_INTERVAL: Final = timedelta(days=1)
# Tandoor's own Home Assistant connector, and the user's "add to on hand when ticked" setting.
HOURLY_CHECKS_INTERVAL: Final = timedelta(hours=1)
# The nightly check of the foods Home Assistant marked on hand (answer 29), local time.
ON_HAND_SYNC_TIME: Final = (3, 10)
# The gateway's /v1/health, which never contacts a shop.
GATEWAY_INTERVAL: Final = timedelta(minutes=5)

# The basket card (frontend/groceries-basket-card.js): served here, and loaded on every dashboard
# with the integration's version added (?v=0.2.0), so a browser fetches it again after an update.
CARD_URL: Final = "/tandoor_groceries/groceries-basket-card.js"

# Repair issues (their ids get the config entry id appended).
ISSUE_CONNECTOR: Final = "connector_enabled"
ISSUE_LIST_FULL: Final = "shopping_list_full"
ISSUE_ADD_ONHAND: Final = "add_onhand_on"
ISSUE_TOKEN_READ_ONLY: Final = "token_read_only"
ISSUE_TOKEN_EXPIRING: Final = "token_expiring"

# The notice "token_expiring" appears this long before the token's expiry date.
TOKEN_EXPIRY_WARNING: Final = timedelta(days=14)

# Tandoor's largest page size (DefaultPagination.max_page_size in Tandoor 2.7.9).
PAGE_SIZE: Final = 200

# Tandoor returns at most this many shopping-list entries (ShoppingListEntryViewSet slices at 1000).
SHOPPING_LIST_CAP: Final = 1000

# The Tandoor unit for counted things, unless the options name another. A Pantry entry must have a
# unit, so "3 onions" with no unit on the shopping list is the same as 3 "piece" in the Pantry.
COUNT_UNIT: Final = "piece"

# Seconds before a single request to Tandoor gives up.
REQUEST_TIMEOUT: Final = 30
