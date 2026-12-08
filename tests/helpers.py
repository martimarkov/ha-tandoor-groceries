"""Helpers shared by the tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"


def load_json(name: str) -> Any:
    """Return tests/fixtures/<name>.json, recorded from the local Tandoor 2.7.9."""
    return json.loads((FIXTURES / f"{name}.json").read_text())
