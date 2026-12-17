import json
import shutil
import os
import tempfile
from pathlib import Path

from .catalog import list_modules, validate_selection
from .module_inventory import write_json
from .module_sources import ModuleSource, is_module_code

LEGACY_PARKED_DIR = ".disabled"


def _read_json(path: Path, default):
  try:
    return json.loads(path.read_text(encoding="utf-8"))
  except (OSError, json.JSONDecodeError):
    return default


def enabled_modules(user_path: Path) -> list[str]:
  data = _read_json(user_path / "data" / "enabled-modules.json", [])
  return [str(item) for item in data] if isinstance(data, list) else []


def module_state(catalog_dir: Path, user_path: Path) -> list[dict]:
  """Every catalog module with whether the user has it connected."""
  enabled = set(enabled_modules(user_path))
  state = []
  for module in list_modules(catalog_dir):
    module_id = module["id"]
    state.append({
      "id": module_id,
      "required": module["required"],
      "enabled": module_id in enabled,
    })
  return state


def _install(catalog_dir: Path, user_path: Path, module_id: str, source: ModuleSource | None = None) -> None:
  destination = user_path / "modules" / module_id
  destination.mkdir(parents=True, exist_ok=True)

  source_dir = catalog_dir / module_id
  files = source.files if source is not None else {
    file.relative_to(source_dir): file.read_bytes()
    for file in source_dir.rglob("*.py")
    if is_module_code(file.relative_to(source_dir))
  }
  # Only code is replaced. A failed copy leaves the worker stopped and can be retried.
  for relative, content in files.items():
    target = destination / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
      with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as file:
        temporary = Path(file.name)
        file.write(content)
      os.replace(temporary, target)
    finally:
      if temporary is not None:
        temporary.unlink(missing_ok=True)
  for old_file in destination.rglob("*.py"):
    if old_file.relative_to(destination) not in files:
      old_file.unlink()
  for pattern in ("*.pyc", "*.pyo"):
    for cache in destination.rglob(pattern):
      cache.unlink()


def _remove(user_path: Path, module_id: str) -> None:
  """Delete the module folder together with its data (config, state, databases)."""
  modules_dir = user_path / "modules"
  for path in (modules_dir / module_id, modules_dir / LEGACY_PARKED_DIR / module_id):
    if path.exists():
      shutil.rmtree(path)


def apply_modules(
  catalog_dir: Path, user_path: Path, desired: list[str],
  sources: dict[str, ModuleSource] | None = None, force: bool = False,
) -> bool:
  """Connect selected modules, keeping existing user copies as they are.

  `base` is always kept. Deselected modules are deleted from the user's folder with their data.
  Returns True if anything changed.
  """
  targets = validate_selection(catalog_dir, desired)
  enabled = set(enabled_modules(user_path))

  changed = False
  for module_id in targets:
    if not force and module_id in enabled and (user_path / "modules" / module_id / "__init__.py").is_file():
      continue
    _install(catalog_dir, user_path, module_id, sources[module_id] if sources is not None else None)
    changed = True
  for module_id in enabled - set(targets):
    _remove(user_path, module_id)
    changed = True

  data_dir = user_path / "data"
  data_dir.mkdir(parents=True, exist_ok=True)
  write_json(data_dir / "enabled-modules.json", targets)
  return changed
