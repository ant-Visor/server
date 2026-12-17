"""Online deletion CLI and the orchestrator's locked container/SQLite cleanup."""
import json
import os
import re
import sys
import urllib.error
import urllib.request

from docker.errors import NotFound

from .module_inventory import ModuleInventory


def delete_user(user_id: int, inventory: ModuleInventory, client) -> None:
  if user_id <= 0 or user_id > 2**63 - 1:
    raise ValueError("Invalid Telegram user ID")
  try:
    worker = client.containers.get(f"ub-user-{user_id}")
  except NotFound:
    worker = None
  if worker is not None:
    worker.reload()
    if worker.status not in ("exited", "created", "dead"):
      worker.stop(timeout=15)
    worker.remove()
  inventory.delete_user(user_id)


def main() -> int:
  if len(sys.argv) != 2 or not re.fullmatch(r"[1-9][0-9]{0,17}", sys.argv[1]):
    print("Usage: python -m app.delete_user <Telegram user ID>", file=sys.stderr)
    return 1
  user_id = int(sys.argv[1])
  token = os.getenv("ORCHESTRATOR_TOKEN", "")
  if not token:
    print("ORCHESTRATOR_TOKEN is not configured", file=sys.stderr)
    return 1
  request = urllib.request.Request(
    f"http://127.0.0.1:8080/internal/users/{user_id}",
    headers={"Authorization": f"Bearer {token}"},
    method="DELETE",
  )
  try:
    with urllib.request.urlopen(request, timeout=180) as response:
      result = json.load(response)
  except urllib.error.HTTPError as exc:
    print(f"User deletion request failed: HTTP {exc.code}. Check web/orchestrator logs.", file=sys.stderr)
    return 1
  except (urllib.error.URLError, TimeoutError) as exc:
    print(f"User deletion request failed: {type(exc).__name__}. Web and orchestrator must be running.", file=sys.stderr)
    return 1
  if result.get("status") != "deleted":
    print("User deletion was not confirmed", file=sys.stderr)
    return 1
  print(f"User {user_id}: container and SQLite records removed; users/{user_id}/ preserved.")
  return 0


if __name__ == "__main__":
  sys.exit(main())
