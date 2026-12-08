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

## Licence

MIT. `shopping/format.py` is adapted from FragForward's
[ha-tandoor](https://github.com/FragForward/ha-tandoor) (MIT); see `LICENSE`.
