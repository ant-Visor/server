import shutil
import os
import tempfile
from collections.abc import Collection
from pathlib import Path

from .catalog import list_modules, validate_selection
from .module_sources import ModuleSource, is_module_code

LEGACY_PARKED_DIR = ".disabled"


def saved_modules(user_path: Path) -> list[str]:
  return [module["id"] for module in list_modules(user_path / "modules")]


def module_state(catalog_dir: Path, installed: Collection[str]) -> list[dict]:
  """Every catalog module with whether the user has it connected."""
  enabled = set(installed)
  state = []
  for module in list_modules(catalog_dir):
    module_id = module["id"]
    state.append({
      "id": module_id,
      "required": module["required"],
      "enabled": module_id in enabled,
    })
  for module_id in sorted(enabled - {module["id"] for module in state}):
    state.append({"id": module_id, "required": module_id == "base", "enabled": True})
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
  catalog_dir: Path, user_path: Path, desired: list[str], installed: Collection[str],
  sources: dict[str, ModuleSource] | None = None, force: bool = False,
) -> bool:
  """Apply code changes using the installed selection supplied by the inventory.

  `base` is always kept. Deselected modules are deleted from the user's folder with their data.
  Returns True if anything changed.
  """
  saved = saved_modules(user_path)
  targets = validate_selection(catalog_dir, desired, saved)
  enabled = set(installed) | set(saved)

  changed = False
  for module_id in targets:
    if sources is not None and module_id not in sources:
      continue  # Restored module without a source: retain its existing code and data.
    if not force and module_id in enabled and (user_path / "modules" / module_id / "__init__.py").is_file():
      continue
    _install(catalog_dir, user_path, module_id, sources[module_id] if sources is not None else None)
    changed = True
  for module_id in enabled - set(targets):
    _remove(user_path, module_id)
    changed = True

  return changed
