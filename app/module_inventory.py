import json
import os
import tempfile
import threading
from pathlib import Path


def write_json(path: Path, value) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  temporary = None
  try:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
      temporary = Path(file.name)
      json.dump(value, file, ensure_ascii=False, indent=2)
      file.flush()
      os.fsync(file.fileno())
    os.replace(temporary, path)
  finally:
    if temporary is not None:
      temporary.unlink(missing_ok=True)


class ModuleInventory:
  """Single-writer store owned by the orchestrator, shared by its request threads."""

  def __init__(self, state_dir: Path):
    self.inventory_path = state_dir / "module-inventory.json"
    self.notifications_path = state_dir / "module-notifications.json"
    self._lock = threading.RLock()

  def _read(self, path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
      return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or any(
      not isinstance(modules, dict) or any(
        not isinstance(name, str) or not isinstance(commit, str)
        for name, commit in modules.items()
      ) for modules in value.values()
    ):
      raise ValueError(f"Invalid module inventory: {path.name}")
    return value

  def users(self) -> dict[str, dict[str, str]]:
    with self._lock:
      return self._read(self.inventory_path)

  def installed(self, user_id: int) -> dict[str, str]:
    return self.users().get(str(user_id), {})

  def record(self, user_id: int, selected: list[str], copied: dict[str, str]) -> None:
    """Record only successfully copied code; retain revisions of untouched modules."""
    key = str(user_id)
    with self._lock:
      inventory = self._read(self.inventory_path)
      revisions = {**inventory.get(key, {}), **copied}
      missing = set(selected) - revisions.keys()
      if missing:
        raise ValueError(f"Missing installed commits: {', '.join(sorted(missing))}")
      inventory[key] = {name: revisions[name] for name in selected}
      notifications = self._read(self.notifications_path)
      notifications[key] = {
        name: commit for name, commit in notifications.get(key, {}).items()
        if name in selected and name not in copied
      }
      write_json(self.inventory_path, inventory)
      write_json(self.notifications_path, notifications)

  def notified(self, user_id: int) -> dict[str, str]:
    with self._lock:
      return self._read(self.notifications_path).get(str(user_id), {})

  def mark_notified(self, user_id: int, revisions: dict[str, str]) -> None:
    with self._lock:
      notifications = self._read(self.notifications_path)
      notifications.setdefault(str(user_id), {}).update(revisions)
      write_json(self.notifications_path, notifications)
