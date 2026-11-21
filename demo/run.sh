#!/bin/sh
# Try Traces with a made-up week in Lisbon, no phone needed. Needs only Docker.
#   ./demo/run.sh          start (or refresh) the demo → http://127.0.0.1:8085
#   ./demo/run.sh stop     stop it and remove the containers
# Runs next to your real Traces without touching it: its own containers, its own port, demo/data.
set -eu
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=traces-demo
if [ "${1:-}" = stop ]; then docker compose down; exit; fi

docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/demo:/demo" python:3.13-alpine python3 /demo/make_demo.py
TRACES_DATA_DIR=./demo/data TRACES_TZ=Europe/Lisbon TRACES_PORT=${DEMO_PORT:-8085} TRACES_BIND=127.0.0.1 \
TRACES_USER=alex TRACES_DEVICE=phone TRACES_URL=http://127.0.0.1:${DEMO_PORT:-8085} TRACES_LOOKUP=1 TRACES_LANG=en \
TRACES_UID=$(id -u) TRACES_GID=$(id -g) TRACES_AUTH_USER= TRACES_AUTH_HASH= \
  docker compose up -d --force-recreate
echo
echo "Demo running: http://127.0.0.1:${DEMO_PORT:-8085}   (stop it with ./demo/run.sh stop)"
