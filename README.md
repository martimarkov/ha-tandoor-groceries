# Tandoor Groceries

A Home Assistant custom integration that turns the shopping list in
[Tandoor Recipes](https://tandoor.dev) into one line per food, takes off what
Tandoor's Pantry already holds, and (later) builds a supermarket basket from it.

**Status: in development.** Nothing here is ready to install yet.

## What works so far

- Reading Tandoor 2.7.9: the whole shopping list (every page), the user's
  preferences and household, Pantry entries and places, and units.
- Merging the list into one line per food and unit, with the Pantry taken off in
  the same unit only (units are never converted).
- The text for each line, such as `Onion — buy 2 of 3` or `Flour — check units`.
- Adding Tandoor in Home Assistant: URL and API token, with checks that the token
  works, that "add to shopping list adds what's on hand" is off in Tandoor, and that
  the token can read the Pantry. Asks for a new token when Tandoor stops accepting
  the old one, lets you change the URL, and has one option: how often to read the
  list (30 to 300 seconds, default 60).
- A read-only to-do list, `todo.tandoor_shopping_list`, with one item per food
  (and one per ticked food), several units joined as in `Flour — 500 g + 1 cup`.
  Adding, changing and ticking items from Home Assistant comes later.
- A notice in Home Assistant's repairs list when Tandoor's own Home Assistant
  connector is on (it would fight this integration over the same list), and when
  the list is longer than the 1000 entries Tandoor sends.

## Development

Python 3.14 and [uv](https://docs.astral.sh/uv/):

```shell
uv sync
uv run pytest               # offline tests
uv run pytest -m live -s    # optional: reads a local test Tandoor and prints the merged list
```

The tests use `pytest-homeassistant`, Home Assistant's own test package, pinned to
the Home Assistant version this targets (2026.12.0). Their JSON fixtures were
recorded from a throwaway local Tandoor with `scripts/record_fixtures.py`.

The live test and the recording script only talk to `127.0.0.1` or `localhost`
and refuse any other address.

### A development Home Assistant

To try the integration in a real Home Assistant without touching the house one,
run Home Assistant 2026.12.0 from this repo's environment:

```shell
scripts/dev-ha.sh                                  # leave running; web interface at http://127.0.0.1:8124
uv run python scripts/dev_ha.py onboard            # first time only: creates the owner "dev"
uv run python scripts/dev_ha.py add-tandoor        # adds a local test Tandoor (default user: sam)
uv run python scripts/dev_ha.py status             # entries, open prompts, notices, list state
uv run python scripts/dev_ha.py items              # what todo.get_items returns
uv run python scripts/dev_ha.py reauth             # answers a "token no longer works" prompt
uv run python scripts/dev_ha.py stop
```

- Its configuration is `dev/ha-config/configuration.yaml`, deliberately minimal:
  no `default_config` and nothing that searches for or talks to devices on the
  network. Everything else in `dev/ha-config` is written at run time and ignored
  by git, including the dev login (`dev/ha-config/.dev-login.json`, a random
  password) and the stored Tandoor token.
- It listens on 127.0.0.1:8124 only. Since 2026.12 Home Assistant keeps its web
  server settings in `.storage/http` rather than `configuration.yaml`, so the start
  script writes them there before each start (`dev_ha.py prepare`).
- `add-tandoor` and `reauth` read the test users' tokens from MealSwipe's local
  Tandoor (`TANDOOR_TOKENS_FILE` overrides the path) or take `--token-file`, and
  only accept a Tandoor on `127.0.0.1` or `localhost`.
- It runs with `--skip-pip`, so at start-up a dozen built-in integrations that need
  extra packages (ffmpeg, text-to-speech, the voice assistant and others) log
  errors and don't load. That is expected and harmless here.
- Onboarding turns off the built-in Marketplace (HACS), which otherwise downloads
  its catalogue (about 6 MB) from GitHub.

## Licence

MIT. `shopping/format.py` is adapted from FragForward's
[ha-tandoor](https://github.com/FragForward/ha-tandoor) (MIT); see `LICENSE`.
