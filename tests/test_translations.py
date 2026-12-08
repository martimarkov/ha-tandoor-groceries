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


def _keys(module: object) -> set[str]:
    """A module's string constants that look like translation keys ("changed_in_tandoor")."""
    return {
        value
        for name, value in vars(module).items()
        if name.isupper()
        and name != "DOMAIN"
        and isinstance(value, str)
        and re.fullmatch(r"[a-z_]+", value)
    }


def test_every_exception_and_notice_has_text() -> None:
    from custom_components.tandoor_groceries import const, writer
    from custom_components.tandoor_groceries.shopping import edits

    strings = load("strings.json")
    source = "\n".join(path.read_text() for path in COMPONENT.rglob("*.py"))
    literal = set(re.findall(r'translation_domain=DOMAIN,\s*translation_key="(\w+)"', source))
    assert {"auth_failed", "update_failed"} <= literal  # the pattern still finds them
    issue_keys = {value for name, value in vars(const).items() if name.startswith("ISSUE_")}

    assert literal | _keys(writer) | _keys(edits) <= set(strings["exceptions"]) | issue_keys
    assert issue_keys <= set(strings["issues"])
    for section in ("exceptions", "issues"):
        for key, text in strings[section].items():
            assert all(value.strip() for value in text.values()), (section, key)


def test_every_action_has_text_and_an_icon() -> None:
    import yaml

    services = yaml.safe_load((COMPONENT / "services.yaml").read_text())
    strings = load("strings.json")["services"]
    icons = load("icons.json")["services"]

    assert set(services) == set(strings) == set(icons)
    for name, spec in services.items():
        assert set(spec.get("fields", {})) == set(strings[name].get("fields", {}))
