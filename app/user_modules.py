import json
import shutil
from pathlib import Path

from .catalog import list_modules, validate_selection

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


def _install(catalog_dir: Path, user_path: Path, module_id: str) -> None:
  destination = user_path / "modules" / module_id
  destination.mkdir(parents=True, exist_ok=True)

  # only module code is replaced; config, state and databases stay
  for old_file in destination.rglob("*.py"):
    old_file.unlink()
  source = catalog_dir / module_id
  for source_file in source.rglob("*.py"):
    relative = source_file.relative_to(source)
    if relative.parts[0] == "tests" or any(
      part.startswith(".") or part == "__pycache__" for part in relative.parts[:-1]
    ):
      continue
    target = destination / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_file, target)


def _remove(user_path: Path, module_id: str) -> None:
  """Delete the module folder together with its data (config, state, databases)."""
  modules_dir = user_path / "modules"
  shutil.rmtree(modules_dir / module_id, ignore_errors=True)
  shutil.rmtree(modules_dir / LEGACY_PARKED_DIR / module_id, ignore_errors=True)


def apply_modules(catalog_dir: Path, user_path: Path, desired: list[str]) -> bool:
  """Connect selected modules, keeping existing user copies as they are.

  `base` is always kept. Deselected modules are deleted from the user's folder with their data.
  Returns True if anything changed.
  """
  targets = validate_selection(catalog_dir, desired)
  enabled = set(enabled_modules(user_path))

  changed = False
  for module_id in targets:
    if module_id in enabled and (user_path / "modules" / module_id / "__init__.py").is_file():
      continue
    _install(catalog_dir, user_path, module_id)
    changed = True
  for module_id in enabled - set(targets):
    _remove(user_path, module_id)
    changed = True

  data_dir = user_path / "data"
  data_dir.mkdir(parents=True, exist_ok=True)
  (data_dir / "enabled-modules.json").write_text(json.dumps(targets, indent=2), encoding="utf-8")
  return changed
