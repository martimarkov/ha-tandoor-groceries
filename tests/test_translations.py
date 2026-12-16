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


# hassfest (Home Assistant's checker) refuses any translation text holding a URL: this is its RE_URL
# (script/hassfest/translations.py). Text such as "starting with http:// or https://" is fine.
RE_URL = re.compile(
    r"(((ftp|ftps|scp|http|https|mqtt|mqtts|socket|socks5):\/\/|www\.)"
    r"[a-z0-9]+([\-\.]{1}[a-z0-9]+)*\.[a-z]{2,5}(:[0-9]{1,5})?(\/.*)?)",
    re.IGNORECASE,
)


def _texts(value: object, path: str = "") -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [item for key, sub in value.items() for item in _texts(sub, f"{path}.{key}")]
    return [(path, value)] if isinstance(value, str) else []


def test_no_text_holds_a_url() -> None:
    """hassfest refuses URLs in translations; an example address would also be a real one."""
    assert RE_URL.search("for example https://tandoor.example.org")  # the pattern still works
    found = [(path, text) for path, text in _texts(load("strings.json")) if RE_URL.search(text)]
    assert found == []


def test_texts_pass_hassfests_other_rules() -> None:
    """No HTML (anything like "<shop>" counts), no single-quoted placeholders, no outer spaces."""
    from homeassistant.helpers import config_validation as cv

    for path, text in _texts(load("strings.json")):
        cv.string_with_no_html(text)  # raises on "<a...>"
        assert not re.search(r"'\{\w+\}'", text), path
        assert text == text.strip(), path


def test_every_flow_error_and_abort_has_text() -> None:
    source = (COMPONENT / "config_flow.py").read_text()
    used_errors = set(re.findall(r'CheckFailed\("(\w+)"\)', source)) | {"unknown"}
    used_errors |= set(re.findall(r'errors\["base"\] = "(\w+)"', source))
    options_errors = set(re.findall(r'errors\[\w+\] = "(\w+)"', source))
    used_aborts = set(re.findall(r'async_abort\(reason="(\w+)"\)', source)) | {
        "already_configured"
    }
    strings = load("strings.json")
    config, options = strings["config"], strings["options"]

    assert "count_unit_empty" in options_errors  # the pattern still finds them
    assert {"token_needed", "invalid_auth"} <= used_errors
    assert used_errors <= set(config["error"])
    assert options_errors <= set(options["error"])
    assert used_aborts <= set(config["abort"]) | set(options["abort"])


def test_the_approver_form_has_the_text_the_flow_needs() -> None:
    """Each approver's form is titled with their name; the one form for all of them is gone."""
    steps = load("strings.json")["options"]["step"]
    approver = steps["approver"]

    assert "approvers" not in steps
    assert set(approver["data"]) == set(approver["data_description"]) == {"notify"}
    assert "{name}" in approver["title"] and "{name}" in approver["description"]
    source = (COMPONENT / "config_flow.py").read_text()
    assert 'step_id="approver"' in source
    assert 'description_placeholders={"name":' in source


def test_the_skip_list_option_and_its_errors_have_text() -> None:
    """The form field, its explanation, and each error ``parse_skip_foods`` can raise."""
    from custom_components.tandoor_groceries.options import SKIP_ERRORS

    options = load("strings.json")["options"]

    assert {"skip_foods"} <= set(options["step"]["init"]["data"])
    assert {"skip_foods"} <= set(options["step"]["init"]["data_description"])
    assert set(SKIP_ERRORS) <= set(options["error"])
    source = (COMPONENT / "config_flow.py").read_text()
    assert "errors[CONF_SKIP_FOODS] = err.key" in source  # the flow shows what the parser says


def test_the_ai_check_options_have_text() -> None:
    """The model and the time limit on the options form, each with its explanation."""
    init = load("strings.json")["options"]["step"]["init"]

    assert {"ai_entity", "ai_timeout"} <= set(init["data"])
    assert {"ai_entity", "ai_timeout"} <= set(init["data_description"])
    source = (COMPONENT / "config_flow.py").read_text()
    assert "EntitySelectorConfig(domain=AI_TASK_DOMAIN)" in source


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
    from custom_components.tandoor_groceries.basket import runner
    from custom_components.tandoor_groceries.shopping import edits

    strings = load("strings.json")
    source = "\n".join(path.read_text() for path in COMPONENT.rglob("*.py"))
    literal = set(re.findall(r'translation_domain=DOMAIN,\s*translation_key="(\w+)"', source))
    assert {"auth_failed", "update_failed"} <= literal  # the pattern still finds them
    issue_keys = {value for name, value in vars(const).items() if name.startswith("ISSUE_")}

    assert {"build_running", "slot_not_available"} <= _keys(runner)  # still found
    used = literal | _keys(writer) | _keys(edits) | _keys(runner)
    assert used <= set(strings["exceptions"]) | issue_keys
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
