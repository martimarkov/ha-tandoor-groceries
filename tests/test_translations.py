"""strings.json and translations/en.json say the same, and every key the code uses has text."""

from __future__ import annotations

import json
import re
from pathlib import Path

COMPONENT = Path(__file__).parent.parent / "custom_components" / "tandoor_groceries"


def load(name: str) -> dict:
    return json.loads((COMPONENT / name).read_text())


def test_english_translation_matches_strings() -> None:
    """Custom integrations load translations/en.json; strings.json is the source we edit."""
    assert load("translations/en.json") == load("strings.json")


def test_every_flow_error_and_abort_has_text() -> None:
    source = (COMPONENT / "config_flow.py").read_text()
    used_errors = set(re.findall(r'CheckFailed\("(\w+)"\)', source)) | {"unknown"}
    used_aborts = set(re.findall(r'async_abort\(reason="(\w+)"\)', source)) | {
        "already_configured"
    }
    config = load("strings.json")["config"]

    assert used_errors <= set(config["error"])
    assert used_aborts <= set(config["abort"])
