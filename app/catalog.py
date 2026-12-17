from collections.abc import Collection
from pathlib import Path

REQUIRED_MODULE = "base"


def list_modules(catalog_dir: Path) -> list[dict]:
  """Each directory <id>/ with an __init__.py is a module."""
  modules = []
  if not catalog_dir.is_dir():
    return modules

  for module_path in sorted(catalog_dir.iterdir(), key=lambda item: item.name.casefold()):
    if not module_path.is_dir() or module_path.name.startswith((".", "_")):
      continue

    if not (module_path / "__init__.py").is_file():
      continue
    modules.append({
      "id": module_path.name,
      "name": module_path.name,
      "required": module_path.name == REQUIRED_MODULE,
    })
  return modules


def validate_selection(catalog_dir: Path, selected: list[str], saved: Collection[str] = ()) -> list[str]:
  available = {module["id"] for module in list_modules(catalog_dir)} | set(saved)
  selection = list(dict.fromkeys(selected))
  if REQUIRED_MODULE not in selection:
    selection.insert(0, REQUIRED_MODULE)
  unknown = set(selection) - available
  if unknown:
    raise ValueError(f"Unknown module(s): {', '.join(sorted(unknown))}")
  return selection
