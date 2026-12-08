"""Drive the development Home Assistant (scripts/dev-ha.sh) through its API.

    uv run python scripts/dev_ha.py prepare        before each start (scripts/dev-ha.sh runs it)
    uv run python scripts/dev_ha.py onboard        once, after the first start
    uv run python scripts/dev_ha.py add-tandoor    add Tandoor Groceries for a local test user
    uv run python scripts/dev_ha.py status         entries, open flows (reauth), repair notices
    uv run python scripts/dev_ha.py items          the shopping list, as todo.get_items gives it
    uv run python scripts/dev_ha.py reauth         answer a reauth prompt with a local test token
    uv run python scripts/dev_ha.py stop           stop Home Assistant

``prepare`` pins Home Assistant's web server to 127.0.0.1:8124. Since 2026.12 Home Assistant keeps
its HTTP settings in .storage/http, not configuration.yaml: an ``http:`` YAML section is copied
there once as a trial that has to be confirmed in the web interface within 5 minutes, and if it
isn't, Home Assistant falls back to its default of every network interface on port 8123. So
``prepare`` writes the stored settings itself, as the confirmed ones, before every start, and
refuses to go on if Home Assistant is already running.

``onboard`` creates the owner user "dev" with a random password and keeps the password and a
refresh token in dev/ha-config/.dev-login.json (mode 0600, ignored by git); the other commands
sign in with it. It then removes the integrations onboarding adds by itself (met, radio_browser,
google_translate, shopping_list) and turns off the built-in Marketplace, which would otherwise
read the HACS catalogue from GitHub.

``add-tandoor`` and ``reauth`` take the token of a test user (``--user``, default sam) of the
local test Tandoor from its tokens file (MealSwipe's dev/tandoor/.tokens.json, or the file named
by TANDOOR_TOKENS_FILE), or from a file holding just a token (``--token-file``). Only 127.0.0.1
and localhost are accepted, for Home Assistant and for Tandoor. Nothing here prints a password
or a token.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
from yarl import URL

ROOT = Path(__file__).resolve().parent.parent
HA_URL = "http://127.0.0.1:8124"
CLIENT_ID = f"{HA_URL}/"
CONFIG_DIR = ROOT / "dev" / "ha-config"
LOGIN_FILE = CONFIG_DIR / ".dev-login.json"
HTTP_STORE = CONFIG_DIR / ".storage" / "http"
# Home Assistant 2026.12.0's HTTP settings store (homeassistant/components/http/config.py),
# with the address and port pinned.
HTTP_BIND = {"server_host": ["127.0.0.1"], "server_port": 8124}
HTTP_DEFAULTS = {
    "cors_allowed_origins": ["https://cast.home-assistant.io"],
    "login_attempts_threshold": -1,
    "ip_ban_enabled": True,
    "ssl_profile": "intermediate_v6",
    "use_x_frame_options": True,
    "ssl_peer_certificate_remote": False,
}
TOKENS_FILE = Path(
    os.environ.get(
        "TANDOOR_TOKENS_FILE",
        Path.home() / "Claude/Projects/MealSwipe/dev/tandoor/.tokens.json",
    )
)
DOMAIN = "tandoor_groceries"
ENTITY = "todo.tandoor_shopping_list"
ONBOARDING_EXTRAS = ("met", "radio_browser", "google_translate", "shopping_list")


def local_only(url: str) -> str:
    """Return ``url`` if it is on this Mac; stop otherwise."""
    if URL(url).host not in ("127.0.0.1", "localhost"):
        sys.exit(f"Refusing {url}: only 127.0.0.1 or localhost")
    return url


def tandoor_login(user: str, token_file: Path | None) -> tuple[str, str]:
    """Return the local Tandoor's address and a token, without showing the token."""
    tokens = json.loads(TOKENS_FILE.read_text())
    base_url = local_only(tokens["base_url"])
    if token_file is not None:
        return base_url, token_file.read_text().strip()
    return base_url, tokens["users"][user]["token"]


class DevHA:
    """REST and websocket calls to the dev Home Assistant as the "dev" user."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.token: str | None = None
        self._ids = 0

    async def sign_in(self) -> None:
        if not LOGIN_FILE.is_file():
            sys.exit("Not onboarded yet: run  uv run python scripts/dev_ha.py onboard")
        login = json.loads(LOGIN_FILE.read_text())
        async with self.session.post(
            f"{HA_URL}/auth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": login["refresh_token"],
                "client_id": login["client_id"],
            },
        ) as response:
            if response.status != 200:
                sys.exit(f"Signing in to the dev Home Assistant failed: HTTP {response.status}")
            self.token = (await response.json())["access_token"]

    async def rest(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        async with self.session.request(
            method, f"{HA_URL}{path}", json=body, headers=headers
        ) as response:
            text = await response.text()
            try:
                return response.status, json.loads(text) if text else None
            except ValueError:
                return response.status, text

    async def ws(self, *messages: dict[str, Any]) -> list[Any]:
        """Send websocket commands one after another; return their results."""
        results = []
        async with self.session.ws_connect(f"{HA_URL}/api/websocket") as socket:
            await socket.receive_json()  # auth_required
            await socket.send_json({"type": "auth", "access_token": self.token})
            if (await socket.receive_json())["type"] != "auth_ok":
                sys.exit("The dev Home Assistant refused the websocket sign-in")
            for message in messages:
                self._ids += 1
                await socket.send_json({"id": self._ids, **message})
                while True:
                    reply = await socket.receive_json()
                    if reply.get("id") == self._ids and reply["type"] == "result":
                        break
                if not reply["success"]:
                    raise RuntimeError(f"{message['type']}: {reply.get('error')}")
                results.append(reply["result"])
        return results

    async def entries(self, domain: str | None = None) -> list[dict[str, Any]]:
        path = "/api/config/config_entries/entry" + (f"?domain={domain}" if domain else "")
        status, body = await self.rest("GET", path)
        if status != 200:
            sys.exit(f"Listing config entries failed: HTTP {status}")
        return body

    async def our_flows(self) -> list[dict[str, Any]]:
        (flows,) = await self.ws({"type": "config_entries/flow/progress"})
        return [flow for flow in flows if flow["handler"] == DOMAIN]


# -- commands -----------------------------------------------------------------------------


def prepare() -> None:
    """Pin the web server to 127.0.0.1:8124 in .storage/http, as the confirmed settings."""
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", 8124)) == 0:
            sys.exit("Something already answers on 127.0.0.1:8124: is the dev HA running?")

    stored = json.loads(HTTP_STORE.read_text()) if HTTP_STORE.is_file() else None
    data = (stored or {}).get("data") or {}
    stable = data.get("stable") or {}
    if (
        all(stable.get(key) == value for key, value in HTTP_BIND.items())
        and data.get("pending") is None
        and data.get("yaml_migration_done") is True
    ):
        print("HTTP: 127.0.0.1:8124")
        return

    now = datetime.now(UTC).isoformat()
    pinned = {**HTTP_DEFAULTS, **stable, **HTTP_BIND, "created_at": now}
    pinned |= {"error": None, "error_message": None}
    HTTP_STORE.parent.mkdir(parents=True, exist_ok=True)
    HTTP_STORE.write_text(
        json.dumps(
            {
                "version": 3,
                "minor_version": 2,
                "key": "http",
                "data": {"stable": pinned, "pending": None, "yaml_migration_done": True},
            },
            indent=2,
        )
        + "\n"
    )
    HTTP_STORE.chmod(0o600)
    was = f"{stable.get('server_host', ['all interfaces'])}:{stable.get('server_port')}"
    print(f"HTTP: pinned to 127.0.0.1:8124 in {HTTP_STORE.relative_to(ROOT)} (was {was})")


async def onboard(ha: DevHA, _args: argparse.Namespace) -> None:
    status, steps = await ha.rest("GET", "/api/onboarding")
    if status != 200:
        sys.exit(f"The dev Home Assistant isn't answering at {HA_URL} (HTTP {status})")
    done = {step["step"] for step in steps if step["done"]}
    if "user" in done:
        print("Already onboarded.")
        await ha.sign_in()
    else:
        password = secrets.token_urlsafe(24)
        status, created = await ha.rest(
            "POST",
            "/api/onboarding/users",
            {
                "client_id": CLIENT_ID,
                "name": "Dev",
                "username": "dev",
                "password": password,
                "language": "en-GB",
            },
        )
        if status != 200:
            sys.exit(f"Creating the dev user failed: HTTP {status}: {created}")
        async with ha.session.post(
            f"{HA_URL}/auth/token",
            data={
                "grant_type": "authorization_code",
                "code": created["auth_code"],
                "client_id": CLIENT_ID,
            },
        ) as response:
            tokens = await response.json()
        LOGIN_FILE.write_text(
            json.dumps(
                {
                    "url": HA_URL,
                    "username": "dev",
                    "password": password,
                    "client_id": CLIENT_ID,
                    "refresh_token": tokens["refresh_token"],
                },
                indent=2,
            )
            + "\n"
        )
        LOGIN_FILE.chmod(0o600)
        ha.token = tokens["access_token"]
        print(f"Created the owner user 'dev'; its password is in {LOGIN_FILE.relative_to(ROOT)}")

    for step, body in (
        ("core_config", {}),
        ("analytics", {}),
        ("integration", {"client_id": CLIENT_ID, "redirect_uri": f"{HA_URL}/?auth_callback=1"}),
    ):
        if step not in done:
            status, _ = await ha.rest("POST", f"/api/onboarding/{step}", body)
            print(f"onboarding step {step}: HTTP {status}")

    # Onboarding adds a few integrations by itself (as tasks); remove them once they appear.
    for _ in range(20):
        extras = [e for e in await ha.entries() if e["domain"] in ONBOARDING_EXTRAS]
        if len(extras) == len(ONBOARDING_EXTRAS) or "core_config" in done:
            break
        await asyncio.sleep(1)
    for entry in extras:
        status, _ = await ha.rest("DELETE", f"/api/config/config_entries/entry/{entry['entry_id']}")
        print(f"removed {entry['domain']}: HTTP {status}")
    for entry in await ha.entries("marketplace"):
        if entry["disabled_by"] is None:
            await ha.ws(
                {
                    "type": "config_entries/disable",
                    "entry_id": entry["entry_id"],
                    "disabled_by": "user",
                }
            )
            print("turned off the Marketplace")
    print(f"Done: {HA_URL} (user 'dev')")


async def add_tandoor(ha: DevHA, args: argparse.Namespace) -> None:
    await ha.sign_in()
    base_url, token = tandoor_login(args.user, args.token_file)
    status, flow = await ha.rest("POST", "/api/config/config_entries/flow", {"handler": DOMAIN})
    if status != 200:
        sys.exit(f"Starting the setup failed: HTTP {status}: {flow}")
    status, result = await ha.rest(
        "POST",
        f"/api/config/config_entries/flow/{flow['flow_id']}",
        {"url": base_url, "api_token": token},
    )
    if result.get("type") == "create_entry":
        entry = result["result"]
        print(f"Added '{entry['title']}' ({entry['entry_id']}) for {base_url}")
    else:
        print(f"Not added: {result.get('type')} {result.get('reason') or result.get('errors')}")


async def reauth(ha: DevHA, args: argparse.Namespace) -> None:
    await ha.sign_in()
    flows = [f for f in await ha.our_flows() if f["context"]["source"] == "reauth"]
    if not flows:
        sys.exit("No reauth prompt is open.")
    _, token = tandoor_login(args.user, args.token_file)
    _, result = await ha.rest(
        "POST", f"/api/config/config_entries/flow/{flows[0]['flow_id']}", {"api_token": token}
    )
    print(f"reauth: {result.get('type')} {result.get('reason') or result.get('errors')}")


async def status(ha: DevHA, _args: argparse.Namespace) -> None:
    await ha.sign_in()
    for entry in await ha.entries(DOMAIN):
        print(f"entry: {entry['title']} ({entry['entry_id']}): {entry['state']}")
    for flow in await ha.our_flows():
        print(f"open flow: {flow['context']['source']} at step {flow['step_id']}")
    (issues,) = await ha.ws({"type": "repairs/list_issues"})
    for issue in issues["issues"]:
        if issue["domain"] == DOMAIN:
            print(f"repair notice: {issue['translation_key']} ({issue['issue_id']})")
    code, state = await ha.rest("GET", f"/api/states/{ENTITY}")
    print(f"{ENTITY}: {state['state'] if code == 200 else f'missing (HTTP {code})'}")
    (http,) = await ha.ws({"type": "http/config"})
    active = http[http["active_config_type"]]
    print(f"HTTP: {active.get('server_host', 'all interfaces')}:{active['server_port']}")


async def items(ha: DevHA, _args: argparse.Namespace) -> None:
    await ha.sign_in()
    code, body = await ha.rest(
        "POST", "/api/services/todo/get_items?return_response", {"entity_id": ENTITY}
    )
    if code != 200:
        sys.exit(f"todo.get_items failed: HTTP {code}: {body}")
    for item in body["service_response"][ENTITY]["items"]:
        mark = "x" if item["status"] == "completed" else " "
        print(f"[{mark}] {item['summary']}  ({item['uid']})")
        if item.get("description"):
            print(f"      {item['description']}")


async def stop(ha: DevHA, _args: argparse.Namespace) -> None:
    await ha.sign_in()
    code, _ = await ha.rest("POST", "/api/services/homeassistant/stop", {})
    print(f"stop: HTTP {code}")


COMMANDS = {
    "prepare": None,
    "onboard": onboard,
    "add-tandoor": add_tandoor,
    "reauth": reauth,
    "status": status,
    "items": items,
    "stop": stop,
}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--user", default="sam", help="local test Tandoor user (default sam)")
    parser.add_argument("--token-file", type=Path, help="a file holding just a Tandoor token")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare()
        return
    async with aiohttp.ClientSession() as session:
        await COMMANDS[args.command](DevHA(session), args)


if __name__ == "__main__":
    asyncio.run(main())
