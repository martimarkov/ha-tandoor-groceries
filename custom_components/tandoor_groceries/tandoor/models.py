"""What Tandoor 2.7.9 returns, as small frozen dataclasses.

Each ``from_api`` reads one object as Tandoor's serializers write it (cookbook/serializer.py):

- ``ShoppingEntry``: ShoppingListEntrySerializer (food is FoodShoppingSerializer, unit is
  UnitSerializer or null, provenance in list_recipe_data.meal_plan_data);
- ``PantryEntry``: InventoryEntrySerializer (food is the full FoodSerializer, unit is UnitSerializer,
  inventory_location is InventoryLocationSerializer);
- ``Location``: InventoryLocationSerializer (household nested, plus household_id);
- ``Unit``: UnitSerializer; ``Food``: the fields shared by the food serializers;
- ``UserPreference``: UserPreferenceSerializer; ``UserSpace``: UserSpaceSerializer;
- ``AccessToken``: AccessTokenSerializer; ``ConnectorConfig``: ConnectorConfigSerializer.

Amounts become floats. Tandoor sends shopping amounts as numbers and, depending on its settings,
may send other decimals as strings, so both are accepted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ..const import SHOPPING_LIST_CAP


def _amount(value: Any) -> float:
    """Return a Tandoor decimal (number, string or null) as a float."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, str):
        value = value.replace(",", ".")
    return float(value)


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _date(value: str | None) -> date | None:
    return date.fromisoformat(value[:10]) if value else None


@dataclass(frozen=True, slots=True)
class Unit:
    """A Tandoor unit such as "g", "tin" or "piece"."""

    id: int
    name: str
    plural_name: str | None = None
    base_unit: str | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Unit:
        """Read a UnitSerializer object."""
        return cls(
            id=data["id"],
            name=data["name"],
            plural_name=data.get("plural_name"),
            base_unit=data.get("base_unit"),
        )


@dataclass(frozen=True, slots=True)
class Food:
    """A Tandoor food.

    ``on_hand`` is None when Tandoor didn't say: shopping entries carry a short food object
    (FoodShoppingSerializer) without it; Pantry entries carry the full one with ``food_onhand``.
    """

    id: int
    name: str
    plural_name: str | None = None
    on_hand: bool | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Food:
        """Read a food object from any of Tandoor's food serializers."""
        on_hand = data.get("food_onhand")
        return cls(
            id=data["id"],
            name=data["name"],
            plural_name=data.get("plural_name"),
            on_hand=on_hand if isinstance(on_hand, bool) else None,
        )


@dataclass(frozen=True, slots=True)
class Household:
    """A Tandoor household: the people who share a shopping list and a Pantry."""

    id: int
    name: str

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Household:
        """Read a HouseholdSerializer object."""
        return cls(id=data["id"], name=data["name"])


@dataclass(frozen=True, slots=True)
class Location:
    """A Pantry place (Tandoor's inventory location), such as "Fridge"."""

    id: int
    name: str
    is_freezer: bool
    household_id: int | None
    household_name: str | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Location:
        """Read an InventoryLocationSerializer object."""
        household = data.get("household") or {}
        return cls(
            id=data["id"],
            name=data["name"],
            is_freezer=bool(data.get("is_freezer", False)),
            household_id=data.get("household_id", household.get("id")),
            household_name=household.get("name"),
        )


@dataclass(frozen=True, slots=True)
class Meal:
    """Where a shopping entry comes from: a recipe, usually in a meal plan."""

    name: str
    when: datetime | None = None
    meal_plan_id: int | None = None


@dataclass(frozen=True, slots=True)
class ShoppingEntry:
    """One entry on Tandoor's shopping list."""

    id: int
    food: Food
    unit: Unit | None
    amount: float
    checked: bool
    updated_at: datetime | None
    created_at: datetime | None = None
    completed_at: datetime | None = None
    meal: Meal | None = None
    list_recipe: int | None = None
    """The recipe on the shopping list this entry came from; None for an entry typed in."""

    @property
    def is_manual(self) -> bool:
        """Whether the entry was typed in (by hand or from Home Assistant), not from a recipe."""
        return self.list_recipe is None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> ShoppingEntry:
        """Read a ShoppingListEntrySerializer object."""
        unit = data.get("unit")
        list_recipe = data.get("list_recipe")
        return cls(
            id=data["id"],
            food=Food.from_api(data["food"]),
            unit=Unit.from_api(unit) if unit else None,
            amount=_amount(data.get("amount")),
            checked=bool(data.get("checked", False)),
            updated_at=_datetime(data.get("updated_at")),
            created_at=_datetime(data.get("created_at")),
            completed_at=_datetime(data.get("completed_at")),
            meal=_meal(data.get("list_recipe_data")),
            list_recipe=int(list_recipe) if list_recipe is not None else None,
        )


def _meal(list_recipe: dict[str, Any] | None) -> Meal | None:
    """Read the recipe name and meal date from list_recipe_data (ShoppingListRecipeSerializer)."""
    if not list_recipe:
        return None
    plan = list_recipe.get("meal_plan_data") or {}
    recipe = list_recipe.get("recipe_data") or {}
    name = (
        plan.get("recipe_name")
        or recipe.get("name")
        or list_recipe.get("name")
        or plan.get("title")
    )
    if not name:
        return None
    return Meal(
        name=name,
        when=_datetime(plan.get("from_date")),
        meal_plan_id=plan.get("id", list_recipe.get("mealplan")),
    )


@dataclass(frozen=True, slots=True)
class ShoppingEntries:
    """A full read of the shopping list.

    ``timestamp`` is Tandoor's own clock at the first page, for the next incremental read.
    ``count`` is what Tandoor reported; it never exceeds 1000 (Tandoor's cap).
    """

    entries: tuple[ShoppingEntry, ...]
    timestamp: datetime | None
    count: int

    @property
    def capped(self) -> bool:
        """Whether Tandoor's 1000-entry cap was reached, so entries may be missing."""
        return self.count >= SHOPPING_LIST_CAP


@dataclass(frozen=True, slots=True)
class PantryEntry:
    """One Pantry entry (Tandoor's inventory entry)."""

    id: int
    food: Food | None
    unit: Unit | None
    amount: float
    expires: date | None
    location: Location
    sub_location: str | None = None
    note: str | None = None
    code: str | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> PantryEntry:
        """Read an InventoryEntrySerializer object."""
        food = data.get("food")
        unit = data.get("unit")
        return cls(
            id=data["id"],
            food=Food.from_api(food) if food else None,
            unit=Unit.from_api(unit) if unit else None,
            amount=_amount(data.get("amount")),
            expires=_date(data.get("expires")),
            location=Location.from_api(data["inventory_location"]),
            sub_location=data.get("sub_location"),
            note=data.get("note"),
            code=data.get("code"),
        )


@dataclass(frozen=True, slots=True)
class UserPreference:
    """The token user's Tandoor preferences that matter here."""

    user_id: int
    username: str
    shopping_add_onhand: bool
    shopping_recent_days: int
    mealplan_autoexclude_onhand: bool

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> UserPreference:
        """Read a UserPreferenceSerializer object."""
        user = data.get("user") or {}
        return cls(
            user_id=user.get("id"),
            username=user.get("username", ""),
            shopping_add_onhand=bool(data["shopping_add_onhand"]),
            shopping_recent_days=int(data.get("shopping_recent_days", 7)),
            mealplan_autoexclude_onhand=bool(data.get("mealplan_autoexclude_onhand", True)),
        )


@dataclass(frozen=True, slots=True)
class AccessToken:
    """One of the token user's API tokens, as ``GET /api/access-token/`` lists it.

    Only the last 4 characters are kept. Tandoor masks the rest, except while a token is less
    than 15 seconds old (AccessTokenSerializer.get_token compares ``timedelta.seconds``, which
    ignores days, so that window comes back once a day); the full value is never stored here.
    """

    id: int
    last4: str
    scope: str
    expires: datetime | None
    created: datetime | None

    @property
    def can_write(self) -> bool:
        """Whether the token's scope lets it change things ("read write"); Tandoor needs it."""
        return "write" in self.scope.split()

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> AccessToken:
        """Read an AccessTokenSerializer object, keeping only the token's last 4 characters."""
        return cls(
            id=data["id"],
            last4=str(data.get("token") or "")[-4:],
            scope=data.get("scope") or "",
            expires=_datetime(data.get("expires")),
            created=_datetime(data.get("created")),
        )


@dataclass(frozen=True, slots=True)
class ConnectorConfig:
    """A Tandoor connector (Space settings → Connectors), such as its Home Assistant one."""

    id: int
    name: str
    type: str
    enabled: bool
    todo_entity: str | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> ConnectorConfig:
        """Read a ConnectorConfigSerializer object (its token is write-only, so never sent)."""
        return cls(
            id=data["id"],
            name=data.get("name") or "",
            type=data.get("type") or "",
            enabled=bool(data.get("enabled", True)),
            todo_entity=data.get("todo_entity"),
        )

    @property
    def is_home_assistant(self) -> bool:
        """Whether this is Tandoor's Home Assistant connector (the only kind in 2.7.9)."""
        return self.type.casefold() == "homeassistant"


@dataclass(frozen=True, slots=True)
class UserSpace:
    """The token user's membership of their active Tandoor space."""

    id: int
    user_id: int
    username: str
    display_name: str
    space_id: int
    household: Household | None
    groups: tuple[str, ...]
    active: bool

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> UserSpace:
        """Read a UserSpaceSerializer object."""
        user = data.get("user") or {}
        household = data.get("household")
        return cls(
            id=data["id"],
            user_id=user.get("id"),
            username=user.get("username", ""),
            display_name=user.get("display_name") or user.get("username", ""),
            space_id=data["space"],
            household=Household.from_api(household) if household else None,
            groups=tuple(group["name"] for group in data.get("groups") or ()),
            active=bool(data.get("active", False)),
        )
