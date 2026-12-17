#!/usr/bin/env bash
# Update the shared catalog and notify users; their workers keep running.
set -eu
cd -- "$(dirname -- "$0")"

catalog="${MODULES_DIR:-modules}"
if [[ $# -eq 0 ]]; then
  for repo in "$catalog"/*/; do
    [[ -e "$repo/.git" ]] || continue
    set -- "$@" "$(basename "$repo")"
  done
fi
[[ $# -gt 0 ]] || { echo "No module repositories found in $catalog" >&2; exit 1; }

result=0
updated=()
for name in "$@"; do
  if [[ ! "$name" =~ ^[a-zA-Z][a-zA-Z0-9_]*$ || ! -e "$catalog/$name/.git" ]]; then
    echo "Unknown module repository: $name" >&2
    result=1
  elif git -C "$catalog/$name" pull --ff-only; then
    updated+=("$name")
  else
    echo "Module was not updated: $name" >&2
    result=1
  fi
done
if [[ ${#updated[@]} -gt 0 ]]; then
  docker compose exec -T orchestrator python -m app.module_admin "${updated[@]}" || result=1
fi
exit "$result"
