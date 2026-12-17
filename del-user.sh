#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

if [[ $# -ne 1 || ! "$1" =~ ^[1-9][0-9]{0,17}$ ]]; then
  echo "Usage: bash del-user.sh <Telegram user ID>" >&2
  exit 1
fi

# Pause control-plane writes; other user workers keep running.
services="$(docker compose ps --status running --services)"
running=()
for service in web orchestrator; do
  if grep -qx "$service" <<< "$services"; then
    running+=("$service")
  fi
done
restore() {
  status=$?
  trap - EXIT
  if [[ ${#running[@]} -gt 0 ]]; then
    docker compose up -d --no-deps "${running[@]}" || status=1
  fi
  exit "$status"
}
trap restore EXIT
docker compose stop web orchestrator
docker compose run --rm --no-deps -T orchestrator python -m app.delete_user "$1"
