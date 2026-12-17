"""Offline maintenance command; del-user.sh stops web/orchestrator before calling it."""
import re
import sys

import docker
from docker.errors import NotFound

from .module_inventory import ModuleInventory
from .settings import load_settings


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
  client = docker.from_env()
  try:
    delete_user(user_id, ModuleInventory(load_settings().control_db), client)
  finally:
    client.close()
  print(f"User {user_id}: container and SQLite records removed; users/{user_id}/ preserved.")
  return 0


if __name__ == "__main__":
  sys.exit(main())
