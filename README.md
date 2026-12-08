# Tandoor Groceries

A Home Assistant custom integration that turns the shopping list in
[Tandoor Recipes](https://tandoor.dev) into one line per food, takes off what
Tandoor's Pantry already holds, and (later) builds a supermarket basket from it.

**Status: in development.** Nothing here is ready to install yet.

## Development

Python 3.14 and [uv](https://docs.astral.sh/uv/):

```shell
uv sync
uv run pytest            # offline tests
```

The tests use `pytest-homeassistant`, Home Assistant's own test package, pinned to
the Home Assistant version this targets (2026.12.0).

## Licence

MIT. `shopping/format.py` is adapted from FragForward's
[ha-tandoor](https://github.com/FragForward/ha-tandoor) (MIT); see `LICENSE`.
