"""Drive the development Home Assistant (scripts/dev-ha.sh, in Docker) through its API.

    uv run python scripts/dev_ha.py prepare        before each start (scripts/dev-ha.sh runs it)
    uv run python scripts/dev_ha.py onboard        once, after the first start
    uv run python scripts/dev_ha.py add-tandoor    add Tandoor Groceries for a local test user
    uv run python scripts/dev_ha.py status         entries, open flows (reauth), repair notices
    uv run python scripts/dev_ha.py items          the shopping list, as todo.get_items gives it
    uv run python scripts/dev_ha.py reauth         answer a reauth prompt with a local test token
    uv run python scripts/dev_ha.py stop           stop Home Assistant (and so its container)

Changing the list through Home Assistant (each prints "done" or Home Assistant's error):

    uv run python scripts/dev_ha.py add-item "500 g flour"      todo.add_item
    uv run python scripts/dev_ha.py tick food-12                todo.update_item, ticked
    uv run python scripts/dev_ha.py untick food-12-done         todo.update_item, unticked
    uv run python scripts/dev_ha.py rename food-12 "Flour — 1 kg"   todo.update_item, new text
    uv run python scripts/dev_ha.py remove food-12 food-13-done todo.remove_item
    uv run python scripts/dev_ha.py refresh                     tandoor_groceries.refresh

The Pantry and on hand (each prints "done", the answer, or Home Assistant's error). A food is
named by its Tandoor id (digits) or its name:

    uv run python scripts/dev_ha.py book-in onion 1             tandoor_groceries.book_in
    uv run python scripts/dev_ha.py book-in 12 200 --unit g --location Fridge \
        --expires 2026-12-20 --note "ha-delivery test 1 food 12"
    uv run python scripts/dev_ha.py have-it food-12             tandoor_groceries.have_it (a line)
    uv run python scripts/dev_ha.py have-it 12                  ... or a food
    uv run python scripts/dev_ha.py set-on-hand onion off       tandoor_groceries.set_on_hand
    uv run python scripts/dev_ha.py options                     show the options
    uv run python scripts/dev_ha.py options count_unit=piece default_location=Cupboard \
        counted_locations=Fridge,Cupboard scan_interval=60     change some; the rest stay

The supermarket gateway and the basket (C1b). Only a gateway on 127.0.0.1 or localhost is
accepted, and its token is read from a file and never printed:

    uv run python scripts/dev_ha.py add-tandoor --gateway http://127.0.0.1:7881 \
        --gateway-token-file /path/to/token     set up with the gateway step filled in
    uv run python scripts/dev_ha.py gateway http://127.0.0.1:7881 --gateway-token-file F
                                                Reconfigure → Supermarket gateway
    uv run python scripts/dev_ha.py gateway off stop using the gateway
    uv run python scripts/dev_ha.py build       tandoor_groceries.build_basket, summarised
    uv run python scripts/dev_ha.py build fake --slot fake-2026-12-12-18   for a shop and slot
    uv run python scripts/dev_ha.py pack-choice flour least_left_over   (or cheapest, default)
    uv run python scripts/dev_ha.py basket      the basket sensors, selects, mode and logins

Items are named by id (from ``items``) or by their exact text. Reading and changing the local
test Tandoor directly, as the test user (``--user``, default sam), to play "someone in Tandoor":

    uv run python scripts/dev_ha.py tandoor list              the user's shopping entries
    uv run python scripts/dev_ha.py tandoor tick 101 102      tick entries (bulk)
    uv run python scripts/dev_ha.py tandoor untick 101        untick entries (bulk)
    uv run python scripts/dev_ha.py tandoor amount 101 3      set an entry's amount
    uv run python scripts/dev_ha.py tandoor pantry            the Pantry: entries, notes, on hand

``prepare`` writes Home Assistant's web server settings: port 8123 inside the container, which
scripts/dev-ha.sh publishes on 127.0.0.1:8124 only. Since 2026.12 Home Assistant keeps its HTTP
settings in .storage/http, not configuration.yaml: an ``http:`` YAML section is copied there once
as a trial that has to be confirmed in the web interface within 5 minutes. So ``prepare`` writes
the stored settings itself, as the confirmed ones, before every start (replacing the 127.0.0.1
pin of the time the development Home Assistant ran on the Mac itself), and refuses to go on if
Home Assistant is already running.

``onboard`` creates the owner user "dev" with a random password and keeps the password and a
refresh token in dev/ha-config/.dev-login.json (mode 0600, ignored by git); the other commands
sign in with it. It then removes the integrations onboarding adds by itself (met, radio_browser,
google_translate, shopping_list) and turns off the built-in Marketplace, which would otherwise
read the HACS catalogue from GitHub.

``add-tandoor`` and ``reauth`` take the token of a test user (``--user``, default sam) of the
local test Tandoor from its tokens file (MealSwipe's dev/tandoor/.tokens.json, or the file named
by TANDOOR_TOKENS_FILE), or from a file holding just a token (``--token-file``). Only 127.0.0.1
and localhost are accepted, for Home Assistant, Tandoor and the gateway. Home Assistant runs in a
container, where this Mac is ``host.docker.internal``: the addresses it is given for Tandoor and
the gateway say that instead (``http://127.0.0.1:8080`` becomes
``http://host.docker.internal:8080``). Nothing here prints a password or a token.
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
# Home Assistant 2026.12's HTTP settings store (homeassistant/components/http/config.py): its
# default port, on every interface of the container. scripts/dev-ha.sh publishes it on this Mac's
# 127.0.0.1:8124 only.
HTTP_BIND = {"server_port": 8123}
# This Mac, as Home Assistant's container (Docker Desktop) reaches it.
DOCKER_HOST = "host.docker.internal"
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
SENSORS = ("sensor.tandoor_token_expires", "sensor.tandoor_on_hand")
ONBOARDING_EXTRAS = ("met", "radio_browser", "google_translate", "shopping_list")


def local_only(url: str) -> str:
    """Return ``url`` if it is on this Mac; stop otherwise."""
    if URL(url).host not in ("127.0.0.1", "localhost"):
        sys.exit(f"Refusing {url}: only 127.0.0.1 or localhost")
    return url


def in_container(url: str) -> str:
    """The address Home Assistant, in its container, uses for ``url`` on this Mac."""
    return str(URL(local_only(url)).with_host(DOCKER_HOST))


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
    """Store the web server's settings (port 8123 in the container) as the confirmed ones."""
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", 8124)) == 0:
            sys.exit("Something already answers on 127.0.0.1:8124: is the dev HA running?")

    stored = json.loads(HTTP_STORE.read_text()) if HTTP_STORE.is_file() else None
    data = (stored or {}).get("data") or {}
    stable = data.get("stable") or {}
    if (
        all(stable.get(key) == value for key, value in HTTP_BIND.items())
        and "server_host" not in stable
        and data.get("pending") is None
        and data.get("yaml_migration_done") is True
    ):
        print("HTTP: port 8123 in the container, 127.0.0.1:8124 on this Mac")
        return

    now = datetime.now(UTC).isoformat()
    kept = {key: value for key, value in stable.items() if key != "server_host"}
    pinned = {**HTTP_DEFAULTS, **kept, **HTTP_BIND, "created_at": now}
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
    print(f"HTTP: port 8123 in {HTTP_STORE.relative_to(ROOT)} (was {was})")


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


def gateway_login(args: argparse.Namespace) -> dict[str, str]:
    """The gateway step's answer: a local gateway and the token in --gateway-token-file."""
    if args.gateway_token_file is None:
        sys.exit("Give the gateway's token in a file: --gateway-token-file FILE")
    return {
        "gateway_url": in_container(args.gateway),
        "gateway_token": args.gateway_token_file.read_text().strip(),
    }


async def add_tandoor(ha: DevHA, args: argparse.Namespace) -> None:
    await ha.sign_in()
    base_url, token = tandoor_login(args.user, args.token_file)
    status, flow = await ha.rest("POST", "/api/config/config_entries/flow", {"handler": DOMAIN})
    if status != 200:
        sys.exit(f"Starting the setup failed: HTTP {status}: {flow}")
    path = f"/api/config/config_entries/flow/{flow['flow_id']}"
    status, result = await ha.rest(
        "POST", path, {"url": in_container(base_url), "api_token": token}
    )
    if result.get("step_id") == "gateway":
        # The gateway step: filled in with --gateway, else skipped.
        answer = gateway_login(args) if args.gateway else {}
        status, result = await ha.rest("POST", path, answer)
        if result.get("type") == "form":
            print(f"gateway step refused: {result.get('errors')}; nothing added")
            await ha.rest("DELETE", path)
            return
    if result.get("type") == "create_entry":
        entry = result["result"]
        print(f"Added '{entry['title']}' ({entry['entry_id']}) for {in_container(base_url)}")
    else:
        print(f"Not added: {result.get('type')} {result.get('reason') or result.get('errors')}")


async def gateway(ha: DevHA, args: argparse.Namespace) -> None:
    """Reconfigure → Supermarket gateway: add or change the gateway, or ``off`` to stop."""
    (target, *_) = need(args, 1, "URL --gateway-token-file FILE | off")
    await ha.sign_in()
    (entry, *_) = await ha.entries(DOMAIN) or [None]
    if entry is None:
        sys.exit("No Tandoor Groceries entry: run add-tandoor first.")
    status, menu = await ha.rest(
        "POST",
        "/api/config/config_entries/flow",
        {"handler": DOMAIN, "entry_id": entry["entry_id"], "source": "reconfigure"},
    )
    if status != 200 or menu.get("type") != "menu":
        sys.exit(f"Reconfigure didn't open: HTTP {status}: {menu}")
    path = f"/api/config/config_entries/flow/{menu['flow_id']}"
    await ha.rest("POST", path, {"next_step_id": "reconfigure_gateway"})
    if target == "off":
        answer = {"gateway_url": "", "gateway_token": ""}
    else:
        args.gateway = target
        answer = gateway_login(args)
    _, result = await ha.rest("POST", path, answer)
    if result.get("type") == "form":
        print(f"gateway: refused: {result.get('errors')}")
        await ha.rest("DELETE", path)
    else:
        print(f"gateway: {result.get('reason') or result.get('type')}")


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
    for entity_id in (ENTITY, *SENSORS):
        code, state = await ha.rest("GET", f"/api/states/{entity_id}")
        if code != 200:
            print(f"{entity_id}: missing (HTTP {code})")
            continue
        foods = state["attributes"].get("foods")
        print(f"{entity_id}: {state['state']}" + (f" {foods}" if foods else ""))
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


# -- changing the list through Home Assistant -----------------------------------------------


async def call_service(
    ha: DevHA, domain: str, service: str, data: dict[str, Any], *, response: bool = False
) -> None:
    await ha.sign_in()
    path = f"/api/services/{domain}/{service}" + ("?return_response" if response else "")
    code, body = await ha.rest("POST", path, data)
    if code == 200:
        answer = body.get("service_response") if response and isinstance(body, dict) else None
        print(f"{domain}.{service}: done" + (f": {answer}" if answer is not None else ""))
        return
    message = body.get("message") if isinstance(body, dict) else body
    print(f"{domain}.{service}: refused (HTTP {code}): {message}")


def need(args: argparse.Namespace, count: int, usage: str) -> list[str]:
    if len(args.args) < count:
        sys.exit(f"Usage: dev_ha.py {args.command} {usage}")
    return args.args


async def add_item(ha: DevHA, args: argparse.Namespace) -> None:
    (text, *_) = need(args, 1, '"2 milk"')
    await call_service(ha, "todo", "add_item", {"entity_id": ENTITY, "item": text})


async def tick(ha: DevHA, args: argparse.Namespace) -> None:
    (item, *_) = need(args, 1, "food-12")
    status = "completed" if args.command == "tick" else "needs_action"
    await call_service(
        ha, "todo", "update_item", {"entity_id": ENTITY, "item": item, "status": status}
    )


async def rename(ha: DevHA, args: argparse.Namespace) -> None:
    item, text, *_ = need(args, 2, 'food-12 "Flour — 1 kg"')
    await call_service(
        ha, "todo", "update_item", {"entity_id": ENTITY, "item": item, "rename": text}
    )


async def remove(ha: DevHA, args: argparse.Namespace) -> None:
    uids = need(args, 1, "food-12 [food-13-done ...]")
    await call_service(ha, "todo", "remove_item", {"entity_id": ENTITY, "item": uids})


async def refresh(ha: DevHA, _args: argparse.Namespace) -> None:
    await call_service(ha, DOMAIN, "refresh", {})


# -- the Pantry and on hand -------------------------------------------------------------------


def food_field(value: str) -> dict[str, Any]:
    """A food by Tandoor id (digits) or by name."""
    return {"food_id": int(value)} if value.isdigit() else {"food": value}


async def book_in(ha: DevHA, args: argparse.Namespace) -> None:
    food, amount, *_ = need(args, 2, "FOOD AMOUNT [--unit U] [--location L] [--expires D] [--note N]")
    data: dict[str, Any] = {**food_field(food), "amount": float(amount)}
    for key in ("unit", "location", "expires", "note"):
        if (value := getattr(args, key)) is not None:
            data[key] = value
    await call_service(ha, DOMAIN, "book_in", data, response=True)


async def have_it(ha: DevHA, args: argparse.Namespace) -> None:
    (target, *_) = need(args, 1, "food-12 | FOOD_ID")
    data = {"food_id": int(target)} if target.isdigit() else {"item_id": target}
    await call_service(ha, DOMAIN, "have_it", data)


async def set_on_hand(ha: DevHA, args: argparse.Namespace) -> None:
    food, state, *_ = need(args, 2, "FOOD on|off")
    if state not in ("on", "off"):
        sys.exit("Usage: dev_ha.py set-on-hand FOOD on|off")
    await call_service(ha, DOMAIN, "set_on_hand", {**food_field(food), "on_hand": state == "on"})


# -- the basket ---------------------------------------------------------------------------------

BASKET_ENTITIES = (
    "sensor.groceries_basket_total",
    "sensor.groceries_basket_status",
    "sensor.groceries_mode",
    "select.groceries_retailer",
    "select.groceries_delivery_slot",
    "button.groceries_build_basket",
)


def print_basket(basket: dict[str, Any]) -> None:
    """A basket (the action's answer, or the total sensor's attributes), one line per line."""
    print(
        f"{basket['retailer']}, slot {basket.get('slot') or 'none'}: "
        f"{basket['line_count']} lines ({basket['new_count']} new, {basket['flagged_count']} "
        f"to check), {basket['left_out_count']} left out, {basket['unmatched_count']} not found; "
        f"fingerprint {basket['short_fingerprint']}"
    )
    for line in basket["lines"]:
        flags = f"  [{', '.join(line['flags'])}]" if line["flags"] else ""
        print(
            f"  {line['food']}: {line['qty']} × {line['product']} = £{line['line_total']:.2f}"
            f"  ({line['source']}){flags}"
        )
    for item in basket["left_out"]:
        print(f"  left out: {item['food']} ({item['reason']})")
    for item in basket["unmatched"]:
        print(f"  not found: {item['food']} ({item['message']})")


async def build(ha: DevHA, args: argparse.Namespace) -> None:
    """tandoor_groceries.build_basket, for the selects' shop and slot or the ones given."""
    await ha.sign_in()
    data: dict[str, Any] = {}
    if args.args:
        data["retailer"] = args.args[0]
    if args.slot:
        data["slot_id"] = args.slot
    code, body = await ha.rest(
        "POST", f"/api/services/{DOMAIN}/build_basket?return_response", data
    )
    if code != 200:
        message = body.get("message") if isinstance(body, dict) else body
        print(f"build_basket: refused (HTTP {code}): {message}")
        return
    basket = body["service_response"]
    print(f"build_basket: £{basket['total']:.2f}")
    print_basket(basket)


async def pack_choice(ha: DevHA, args: argparse.Namespace) -> None:
    food, choice, *_ = need(args, 2, "FOOD cheapest|least_left_over|default")
    await call_service(ha, DOMAIN, "set_pack_choice", {**food_field(food), "choice": choice})


async def basket(ha: DevHA, _args: argparse.Namespace) -> None:
    """The Groceries device: the last basket, its status, the mode, the selects, the logins."""
    await ha.sign_in()
    code, states = await ha.rest("GET", "/api/states")
    if code != 200:
        sys.exit(f"Reading the states failed: HTTP {code}")
    by_id = {state["entity_id"]: state for state in states}
    logins = sorted(e for e in by_id if e.startswith("sensor.groceries_") and e.endswith("_login"))
    for entity_id in (*BASKET_ENTITIES, *logins):
        state = by_id.get(entity_id)
        if state is None:
            print(f"{entity_id}: missing")
            continue
        attributes = state["attributes"]
        extra = ""
        if entity_id.startswith("select."):
            extra = f"  options {attributes.get('options')}"
            if attributes.get("error"):
                extra += f"  error {attributes['error']!r}"
        elif entity_id == "sensor.groceries_basket_status" and attributes.get("error"):
            extra = f"  error {attributes['error']!r}"
        elif entity_id == "sensor.groceries_mode":
            chosen, cap = attributes.get("chosen"), attributes.get("mode_cap")
            extra = f"  (chosen {chosen}, gateway cap {cap})"
        print(f"{entity_id}: {state['state']}{extra}")
    total = by_id.get("sensor.groceries_basket_total")
    if total is not None and "lines" in total["attributes"]:
        print(f"basket, built {total['attributes']['built_at']}:")
        print_basket(total["attributes"])


def _place_values(field: dict[str, Any], text: str) -> list[str]:
    """Place names or ids, comma-separated, as the select's values (ids as text)."""
    choices = (field.get("selector") or {}).get("select", {}).get("options", [])
    by_label = {choice["label"].casefold(): choice["value"] for choice in choices}
    values = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        value = part if part.isdigit() else by_label.get(part.casefold())
        if value is None:
            sys.exit(f"No Pantry place {part!r}; the places are: {', '.join(by_label) or 'none'}")
        values.append(value)
    return values


async def options(ha: DevHA, args: argparse.Namespace) -> None:
    """Show the options, or change those given as key=value (the others keep their values)."""
    await ha.sign_in()
    (entry, *_) = await ha.entries(DOMAIN) or [None]
    if entry is None:
        sys.exit("No Tandoor Groceries entry: run add-tandoor first.")
    code, form = await ha.rest(
        "POST", "/api/config/config_entries/options/flow", {"handler": entry["entry_id"]}
    )
    if code != 200 or form.get("type") != "form":
        sys.exit(f"The options didn't open: HTTP {code}: {form}")
    fields = {field["name"]: field for field in form["data_schema"]}
    current: dict[str, Any] = {}
    for name, field in fields.items():
        value = (field.get("description") or {}).get("suggested_value", field.get("default"))
        if value not in (None, [], ""):
            current[name] = value
    labels = {
        choice["value"]: choice["label"]
        for choice in (fields["default_location"].get("selector") or {})
        .get("select", {})
        .get("options", [])
    }

    changes = {}
    for pair in args.args:
        key, sep, value = pair.partition("=")
        if not sep or key not in fields:
            sys.exit(f"Usage: dev_ha.py options [{'|'.join(fields)}=VALUE ...]")
        changes[key] = value
    if not changes:
        await ha.rest("DELETE", f"/api/config/config_entries/options/flow/{form['flow_id']}")
        for name, value in current.items():
            shown = value
            if name == "default_location":
                shown = labels.get(value, value)
            elif name == "counted_locations":
                shown = [labels.get(v, v) for v in value]
            print(f"{name}: {shown}")
        for name in fields.keys() - current.keys():
            print(f"{name}: (not set)")
        return

    answer = dict(current)
    for key, value in changes.items():
        if key == "scan_interval":
            answer[key] = int(value)
        elif key == "default_location":
            answer.pop(key, None)
            if value:
                (answer[key],) = _place_values(fields[key], value)
        elif key == "counted_locations":
            answer[key] = _place_values(fields[key], value)
        else:
            answer[key] = value
    code, result = await ha.rest(
        "POST", f"/api/config/config_entries/options/flow/{form['flow_id']}", answer
    )
    if code == 200 and result.get("type") == "create_entry":
        print(f"options saved: {result.get('result') or answer}")
    else:
        print(f"options not saved: HTTP {code}: {result.get('errors') or result}")


# -- the local test Tandoor, directly ----------------------------------------------------------


class LocalTandoor:
    """The local test Tandoor as one test user. Never prints the token."""

    def __init__(self, session: aiohttp.ClientSession, user: str) -> None:
        self.session = session
        self.base_url, token = tandoor_login(user, None)
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def call(self, method: str, path: str, body: Any = None) -> Any:
        async with self.session.request(
            method, self.base_url + path, json=body, headers=self._headers
        ) as response:
            text = await response.text()
            if response.status >= 400:
                sys.exit(f"{method} {path}: HTTP {response.status} {text[:300]}")
            return json.loads(text) if text else None


def describe(entry: dict[str, Any]) -> str:
    unit = (entry.get("unit") or {}).get("name") or ""
    amount = f"{entry['amount']:g} {unit}".strip()
    mark = "x" if entry["checked"] else " "
    plan = (entry.get("list_recipe_data") or {}).get("meal_plan_data") or {}
    if entry.get("list_recipe") is None:
        source = "typed in"
    else:
        day = (plan.get("from_date") or "")[:10]
        source = f"recipe {plan.get('recipe_name') or '?'} {day} (meal plan {plan.get('id')})"
    return (
        f"[{mark}] {entry['id']:>6}  {entry['food']['name']} — {amount}  ·  {source}  ·  "
        f"updated {entry['updated_at']}"
    )


async def tandoor(_ha: DevHA, args: argparse.Namespace) -> None:
    action, *rest = need(args, 1, "list | tick ID... | untick ID... | amount ID AMOUNT | pantry")
    local = LocalTandoor(_ha.session, args.user)
    if action == "list":
        page = await local.call("GET", "/api/shopping-list-entry/?page_size=200")
        print(f"{page['count']} entries for {args.user} (server time {page['timestamp']})")
        for entry in page["results"]:
            print(describe(entry))
    elif action in ("tick", "untick") and rest:
        ids = [int(value) for value in rest]
        reply = await local.call(
            "POST",
            "/api/shopping-list-entry/bulk/",
            {"ids": ids, "checked": action == "tick"},
        )
        print(f"{action}: {ids} at {reply['timestamp']}")
    elif action == "amount" and len(rest) == 2:
        entry_id, amount = int(rest[0]), float(rest[1])
        entry = await local.call("GET", f"/api/shopping-list-entry/{entry_id}/")
        # Always send the entry's own "checked": Tandoor treats a missing one as unticked.
        changed = await local.call(
            "PATCH",
            f"/api/shopping-list-entry/{entry_id}/",
            {"amount": amount, "checked": entry["checked"]},
        )
        print(describe(changed))
    elif action == "pantry":
        page = await local.call("GET", "/api/inventory-entry/?empty=1&page_size=200")
        print(f"{page['count']} Pantry entries in the space (empty ones too)")
        for entry in page["results"]:
            food = entry.get("food") or {}
            unit = (entry.get("unit") or {}).get("name") or ""
            place = entry["inventory_location"]
            print(
                f"{entry['id']:>6}  {food.get('name')} — {entry['amount']:g} {unit}  ·  "
                f"{place['name']} (household {place.get('household_id')})  ·  "
                f"use by {entry.get('expires') or '-'}  ·  on hand {food.get('food_onhand')}  ·  "
                f"note {entry.get('note')!r}"
            )
    else:
        sys.exit(
            "Usage: dev_ha.py tandoor list | tick ID... | untick ID... | amount ID AMOUNT | pantry"
        )


COMMANDS = {
    "prepare": None,
    "onboard": onboard,
    "add-tandoor": add_tandoor,
    "reauth": reauth,
    "status": status,
    "items": items,
    "stop": stop,
    "add-item": add_item,
    "tick": tick,
    "untick": tick,
    "rename": rename,
    "remove": remove,
    "refresh": refresh,
    "book-in": book_in,
    "have-it": have_it,
    "set-on-hand": set_on_hand,
    "options": options,
    "gateway": gateway,
    "build": build,
    "pack-choice": pack_choice,
    "basket": basket,
    "tandoor": tandoor,
}


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="See the top of scripts/dev_ha.py for every command.",
    )
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("args", nargs="*", help="what the command works on (see above)")
    parser.add_argument("--user", default="sam", help="local test Tandoor user (default sam)")
    parser.add_argument("--token-file", type=Path, help="a file holding just a Tandoor token")
    parser.add_argument("--unit", help="book-in: a unit Tandoor has (default: the count unit)")
    parser.add_argument("--location", help="book-in: a Pantry place's name or id")
    parser.add_argument("--expires", help="book-in: use-by date, YYYY-MM-DD")
    parser.add_argument("--note", help="book-in: a note; the same note again books nothing")
    parser.add_argument("--gateway", help="add-tandoor: a local gateway's address")
    parser.add_argument(
        "--gateway-token-file", type=Path, help="add-tandoor, gateway: a file holding its token"
    )
    parser.add_argument("--slot", help="build: an available slot's id")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare()
        return
    async with aiohttp.ClientSession() as session:
        await COMMANDS[args.command](DevHA(session), args)


if __name__ == "__main__":
    asyncio.run(main())
