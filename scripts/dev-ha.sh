#!/bin/zsh
# Start the development Home Assistant for this integration: http://127.0.0.1:8124
#
#   scripts/dev-ha.sh            run in this terminal; Ctrl-C stops it
#
# Then, once, in another terminal: uv run python scripts/dev_ha.py onboard
# and add the integration with:    uv run python scripts/dev_ha.py add-tandoor
#
# It uses Home Assistant 2026.12.0 from this repo's uv environment, the config in dev/ha-config
# (only configuration.yaml is in git), and this repo's custom_components/tandoor_groceries,
# linked in so code changes need only a restart. --skip-pip: Home Assistant installs nothing
# itself; the web interface comes from the "dev-ha" dependency group in pyproject.toml.
set -euo pipefail
cd "${0:A:h}/.."

config=dev/ha-config
mkdir -p "$config/custom_components"
ln -sfn ../../../custom_components/tandoor_groceries "$config/custom_components/tandoor_groceries"

# Pin the web server to 127.0.0.1:8124 (and stop if it is already running).
uv run --group dev-ha python scripts/dev_ha.py prepare

exec uv run --group dev-ha hass --config "$config" --skip-pip "$@"
