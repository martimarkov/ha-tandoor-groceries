#!/bin/zsh
# The development Home Assistant for this integration, in Docker: http://127.0.0.1:8124
#
#   scripts/dev-ha.sh            start it (in the background) and wait until it answers
#   scripts/dev-ha.sh stop       stop it (the container goes; the image and the config stay)
#   scripts/dev-ha.sh logs       follow its log
#
# Then, once: uv run python scripts/dev_ha.py onboard
# and add the integration with: uv run python scripts/dev_ha.py add-tandoor
#
# It runs Home Assistant's own image (which has every package Home Assistant's built-in
# integrations need) as the container below, published on 127.0.0.1 only. Its config is
# dev/ha-config (only configuration.yaml is in git), and this repo's
# custom_components/tandoor_groceries is mounted into it, so a code change needs only a restart.
# From inside the container the Mac's own services (the local test Tandoor, a gateway) are at
# host.docker.internal; scripts/dev_ha.py gives Home Assistant those addresses. Needs Docker
# Desktop.
set -euo pipefail
cd "${0:A:h}/.."

image=ghcr.io/home-assistant/home-assistant:2026.12.2
name=tandoor-groceries-dev-ha
config=$PWD/dev/ha-config
component=$PWD/custom_components/tandoor_groceries

case "${1:-start}" in
  stop)
    if docker stop "$name" >/dev/null 2>&1; then echo "stopped $name"; else echo "$name isn't running"; fi
    exit 0
    ;;
  logs)
    exec docker logs --follow "$name"
    ;;
  start) ;;
  *)
    echo "Usage: scripts/dev-ha.sh [start|stop|logs]" >&2
    exit 2
    ;;
esac

# The component is mounted, not linked: a link into the repo wouldn't resolve in the container.
mkdir -p "$config/custom_components"
if [[ -L "$config/custom_components/tandoor_groceries" ]]; then
  rm "$config/custom_components/tandoor_groceries"
fi
mkdir -p "$config/custom_components/tandoor_groceries"

# Home Assistant's web server settings in .storage/http (and stop if it is already running).
uv run python scripts/dev_ha.py prepare

docker run --detach --rm --name "$name" \
  --publish 127.0.0.1:8124:8123 \
  --env TZ=Europe/London \
  --volume "$config:/config" \
  --volume "$component:/config/custom_components/tandoor_groceries:ro" \
  "$image" >/dev/null

echo "Starting $name ($image) ..."
for _ in {1..120}; do
  if curl --silent --output /dev/null --fail http://127.0.0.1:8124/manifest.json; then
    echo "Home Assistant answers at http://127.0.0.1:8124 (follow its log: scripts/dev-ha.sh logs)"
    exit 0
  fi
  if ! docker container inspect "$name" >/dev/null 2>&1; then
    echo "$name stopped while starting; see dev/ha-config/home-assistant.log" >&2
    exit 1
  fi
  sleep 1
done
echo "Home Assistant didn't answer within 2 minutes: scripts/dev-ha.sh logs" >&2
exit 1
