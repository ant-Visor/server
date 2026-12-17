#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

if [[ $# -ne 1 || ! "$1" =~ ^[1-9][0-9]{0,17}$ ]]; then
  echo "Usage: bash del-user.sh <Telegram user ID>" >&2
  exit 1
fi

docker compose exec -T web python -m app.delete_user "$1"
