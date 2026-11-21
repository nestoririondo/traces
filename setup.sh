#!/bin/sh
# Set up and start Traces. Safe to run again: it keeps your .env and your data.
#   ./setup.sh
set -eu
cd "$(dirname "$0")"

command -v docker >/dev/null || { echo "Docker is missing: https://docs.docker.com/get-docker/"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose is missing: https://docs.docker.com/compose/install/"; exit 1; }

if [ ! -f .env ]; then
  cp .env.example .env
  tz=$(timedatectl show -p Timezone --value 2>/dev/null || true)
  [ -n "$tz" ] || tz=$(cat /etc/timezone 2>/dev/null || true)
  [ -n "$tz" ] || tz=$(readlink /etc/localtime 2>/dev/null | sed 's|.*zoneinfo/||' || true)
  [ -n "$tz" ] || tz=UTC
  sed -i.bak -e "s|^TRACES_TZ=.*|TRACES_TZ=$tz|" -e "s|^TRACES_UID=.*|TRACES_UID=$(id -u)|" \
             -e "s|^TRACES_GID=.*|TRACES_GID=$(id -g)|" .env && rm -f .env.bak
  echo "Created .env (time zone: $tz). Edit it any time, then run ./setup.sh again."
fi

mkdir -p data/config data/store
docker compose up -d

port=$(sed -n 's/^TRACES_PORT=//p' .env); port=${port:-8084}
cat <<MSG

Traces is running: http://127.0.0.1:$port

Next: point the OwnTracks app on your phone at  https://<your address>/pub
(see "Connect your phone" in README.md for how to get an address the phone can reach).
MSG
