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
  works, that it may write (scope "read write"), that "add to shopping list adds
  what's on hand" is off in Tandoor, and that the token can read the Pantry. Asks
  for a new token when Tandoor stops accepting the old one, and keeps that form
  open if the new token belongs to someone else. Lets you change the URL, and has
  one option: how often to read the list (30 to 300 seconds, default 60).
- A to-do list, `todo.tandoor_shopping_list`, with one item per food (and one per
  ticked food), several units joined as in `Flour — 500 g + 1 cup`. Changes made
  there are written to Tandoor at once:
  - **add**: `2 kg flour` becomes a typed-in Tandoor entry (food and unit are
    found by name, or created);
  - **tick / untick**: ticks or unticks every entry behind the item in one go;
  - **rename**: `Onion — 4` to `Red onion — 4` moves the entries to the other
    food; recipes keep theirs;
  - **change amount**: `Flour — 500 g` to `Flour — 750 g` adds the difference as
    a typed-in entry; lowering it takes from typed-in entries first, then from the
    latest meal's;
  - **delete**: deletes every entry behind the item.
  One change per edit. A rename or amount change is refused with "Changed in
  Tandoor" if the entries changed since the list was drawn, and the list is read
  again after every change. Nothing is ever sent that would change a food's
  "on hand"; writes stop while Tandoor's "add to on hand when ticked" is on.
- The action `tandoor_groceries.refresh` reads the whole list and the Pantry now.
- Every read also compares Tandoor's entry count, so lines deleted in Tandoor
  (such as a removed meal plan's) go within one read rather than within ten.
- Notices in Home Assistant's repairs list when Tandoor's own Home Assistant
  connector is on (it would fight this integration over the same list), when the
  list is longer than the 1000 entries Tandoor sends, when "add to on hand when
  ticked" is on (checked hourly), and when the token can only read.

## Development

Python 3.14 and [uv](https://docs.astral.sh/uv/):

```shell
uv sync
uv run pytest               # offline tests
uv run pytest -m live -s    # optional: reads a local test Tandoor and prints the merged list
```

The live tests (`-m live`) talk to a local test Tandoor as its test user alex.
`tests/test_live_write.py` creates a recipe, two meal plans and foods named
`zz-ha-a3-…`, changes them through the to-do list, and deletes all of them again
afterwards, also when a test fails. One test briefly turns on alex's "add to on
hand when ticked" and turns it off again; another makes a read-only token and
deletes it.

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

Changing the list through Home Assistant, and playing "someone in Tandoor":

```shell
uv run python scripts/dev_ha.py add-item "2 kg flour"         # todo.add_item
uv run python scripts/dev_ha.py tick food-12                  # item by id (from items) or text
uv run python scripts/dev_ha.py untick food-12-done
uv run python scripts/dev_ha.py rename food-12 "Flour — 3 kg"
uv run python scripts/dev_ha.py remove food-12
uv run python scripts/dev_ha.py refresh                       # tandoor_groceries.refresh
uv run python scripts/dev_ha.py tandoor list                  # the test user's entries in Tandoor
uv run python scripts/dev_ha.py tandoor tick 101 102          # tick in Tandoor directly
uv run python scripts/dev_ha.py tandoor amount 101 3          # change an amount in Tandoor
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
[ha-tandoor](https://github.com/FragForward/ha-tandoor) (MIT); see `LICENSES/FragForward-ha-tandoor.txt`.
