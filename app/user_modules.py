import json
import shutil
from pathlib import Path

from .catalog import REQUIRED_MODULE, list_modules

DISABLED_DIR = ".disabled"


def _read_json(path: Path, default):
  try:
    return json.loads(path.read_text(encoding="utf-8"))
  except (OSError, json.JSONDecodeError):
    return default


def installed_versions(user_path: Path) -> dict[str, str]:
  data = _read_json(user_path / "data" / "installed-modules.json", {})
  return {str(key): str(value) for key, value in data.items()} if isinstance(data, dict) else {}


def enabled_modules(user_path: Path) -> list[str]:
  data = _read_json(user_path / "data" / "enabled-modules.json", [])
  return [str(item) for item in data] if isinstance(data, list) else []


def module_state(catalog_dir: Path, user_path: Path) -> list[dict]:
  """Every catalog module with what the user has installed and which versions are available."""
  installed = installed_versions(user_path)
  enabled = set(enabled_modules(user_path))
  state = []
  for module in list_modules(catalog_dir):
    module_id = module["id"]
    state.append({
      "id": module_id,
      "required": module["required"],
      "enabled": module_id in enabled,
      "installed": installed.get(module_id),
      "latest": module["release"],
      "versions": module["versions"],
    })
  return state


def _install(catalog_dir: Path, user_path: Path, module_id: str, release: str) -> None:
  modules_dir = user_path / "modules"
  destination = modules_dir / module_id
  parked = modules_dir / DISABLED_DIR / module_id
  if parked.is_dir() and not destination.exists():
    shutil.move(str(parked), str(destination))
  destination.mkdir(parents=True, exist_ok=True)

  # only module code is replaced; config, state and databases stay
  for old_file in destination.rglob("*.py"):
    old_file.unlink()
  source = catalog_dir / module_id / release
  for source_file in source.rglob("*.py"):
    target = destination / source_file.relative_to(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_file, target)


def _disable(user_path: Path, module_id: str) -> None:
  modules_dir = user_path / "modules"
  destination = modules_dir / module_id
  if not destination.is_dir():
    return
  parked = modules_dir / DISABLED_DIR / module_id
  parked.parent.mkdir(parents=True, exist_ok=True)
  if parked.exists():
    shutil.rmtree(parked)
  shutil.move(str(destination), str(parked))


def apply_modules(catalog_dir: Path, user_path: Path, desired: dict[str, str | None]) -> bool:
  """Make the user's modules match `desired` ({id: release or None for installed/latest}).

  `base` is always kept. Deselected modules are parked in modules/.disabled (their data is kept).
  Returns True if anything changed.
  """
  desired = {REQUIRED_MODULE: desired.get(REQUIRED_MODULE), **desired}
  catalog = {module["id"]: module for module in list_modules(catalog_dir)}
  unknown = set(desired) - set(catalog)
  if unknown:
    raise ValueError(f"Unknown module(s): {', '.join(sorted(unknown))}")

  installed = installed_versions(user_path)
  enabled = set(enabled_modules(user_path))
  targets = {}
  for module_id, release in desired.items():
    module = catalog[module_id]
    if release is None:
      release = installed.get(module_id)
      if release not in module["versions"]:
        release = module["release"]
    if release not in module["versions"]:
      raise ValueError(f"Unknown version of {module_id}: {release}")
    targets[module_id] = release

  changed = False
  for module_id, release in targets.items():
    if module_id in enabled and installed.get(module_id) == release and (user_path / "modules" / module_id).is_dir():
      continue
    _install(catalog_dir, user_path, module_id, release)
    changed = True
  for module_id in enabled - set(targets):
    _disable(user_path, module_id)
    changed = True

  data_dir = user_path / "data"
  data_dir.mkdir(parents=True, exist_ok=True)
  (data_dir / "enabled-modules.json").write_text(json.dumps(list(targets), indent=2), encoding="utf-8")
  (data_dir / "installed-modules.json").write_text(json.dumps(targets, indent=2), encoding="utf-8")
  return changed
