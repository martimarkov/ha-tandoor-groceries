"""A stand-in for Home Assistant's AI Task action ``ai_task.generate_data``.

The real one can't be loaded in these tests (its conversation integration needs a package this
project doesn't install), so this registers the same action on the test Home Assistant, with the
same fields (homeassistant/components/ai_task/services.py): ``task_name`` and ``instructions``
are required, ``entity_id`` and ``structure`` optional, anything else is refused; ``structure`` is
checked and turned into a schema as the real action does it, with Home Assistant's own selector
validation; and the action answers ``{"conversation_id": ..., "data": ...}`` and nothing without
``return_response``. The model behind it is a function of the lines asked about.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from typing import Any

import probatio
from homeassistant.const import CONF_DESCRIPTION, CONF_SELECTOR
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import config_validation as cv, selector

from custom_components.tandoor_groceries.basket import ai_check

ENTITY = "ai_task.fake_model"
MARKER = "The lines, one JSON object each:\n"

STRUCTURE_FIELD_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_DESCRIPTION): str,
        probatio.Optional("required"): bool,
        probatio.Required(CONF_SELECTOR): selector.validate_selector,
    }
)


def validate_structure_fields(value: dict[str, Any]) -> probatio.Schema:
    """The structure as a schema: ai_task/services.py ``_validate_structure_fields``."""
    fields = {}
    for key, field in value.items():
        marker = probatio.Required if field.get("required", False) else probatio.Optional
        fields[marker(key, description=field.get(CONF_DESCRIPTION))] = selector.selector(
            field[CONF_SELECTOR]
        )
    return probatio.Schema(fields, extra=probatio.PREVENT_EXTRA)


SCHEMA = probatio.Schema(
    {
        probatio.Required("task_name"): cv.string,
        probatio.Optional("entity_id"): cv.entity_id,
        probatio.Required("instructions"): cv.string,
        probatio.Optional("structure"): probatio.All(
            probatio.Schema({str: STRUCTURE_FIELD_SCHEMA}), validate_structure_fields
        ),
    }
)


def asked_lines(instructions: str) -> list[dict[str, Any]]:
    """The lines a call's instructions ask about, read back from their JSON."""
    _, _, data = instructions.partition(MARKER)
    return [json.loads(text) for text in data.splitlines() if text.strip()]


def model(
    verdicts: Mapping[int, tuple[str, str, str | None]] | None = None,
    *,
    default: tuple[str, str, str | None] = ("right", "Fine.", None),
) -> Callable[[list[dict[str, Any]]], Any]:
    """A model answering from a table: food id → (verdict, reason, better), else ``default``."""
    table = verdicts or {}

    def answer(lines: list[dict[str, Any]]) -> Any:
        out = []
        for line in lines:
            verdict, reason, better = table.get(line["food_id"], default)
            entry: dict[str, Any] = {
                "food_id": line["food_id"],
                "verdict": verdict,
                "reason": reason,
            }
            if better is not None:
                entry["better"] = better
            out.append(entry)
        return {"lines": out}

    return answer


class FakeAiTask:
    """``ai_task.generate_data`` on a test Home Assistant, with an entity that exists."""

    def __init__(
        self, hass: HomeAssistant, answer: Callable[[list[dict[str, Any]]], Any] | None = None
    ) -> None:
        self.hass = hass
        self.answer = answer or model()
        """The model: a function of the lines asked about (a list of dicts) giving the ``data``."""
        self.delay = 0.0
        """Seconds the model takes before it answers."""
        self.error: Exception | None = None
        """Raised by the action instead of answering."""
        self.calls: list[dict[str, Any]] = []
        """The data of every call, as the action took it: the structure is already a schema."""
        self.release: asyncio.Event | None = None
        """When set, the action waits for it before answering (a check held open)."""
        self.started = asyncio.Event()
        """Set when a call has arrived."""

    def register(self, entity_id: str = ENTITY, state: str | None = "unknown") -> FakeAiTask:
        """Add the action, and the entity (``state`` None: no entity)."""
        self.hass.services.async_register(
            ai_check.AI_TASK_DOMAIN,
            ai_check.SERVICE,
            self._handle,
            schema=SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
        if state is not None:
            self.hass.states.async_set(entity_id, state)
        return self

    async def _handle(self, call: ServiceCall) -> dict[str, Any]:
        self.calls.append(dict(call.data))
        self.started.set()
        if self.release is not None:
            await self.release.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        lines = asked_lines(call.data["instructions"])
        return {"conversation_id": "fake-conversation", "data": self.answer(lines)}

    @property
    def instructions(self) -> list[str]:
        """The instructions of every call."""
        return [call["instructions"] for call in self.calls]

    def asked(self) -> list[dict[str, Any]]:
        """Every line asked about, over all the calls."""
        return [line for text in self.instructions for line in asked_lines(text)]
