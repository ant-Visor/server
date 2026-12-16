import re
from pathlib import Path

VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
REQUIRED_MODULE = "base"


def list_modules(catalog_dir: Path) -> list[dict]:
  """Modules are directories <id>/<semver>/__init__.py; the highest version of each is offered."""
  modules = []
  if not catalog_dir.is_dir():
    return modules

  for module_path in sorted(catalog_dir.iterdir(), key=lambda item: item.name.casefold()):
    if not module_path.is_dir() or module_path.name.startswith("."):
      continue

    releases = []
    for release_path in module_path.iterdir():
      match = VERSION_RE.fullmatch(release_path.name)
      if match and release_path.is_dir() and (release_path / "__init__.py").is_file():
        releases.append((tuple(map(int, match.groups())), release_path.name))

    if not releases:
      continue
    releases.sort(reverse=True)
    _, version = releases[0]
    modules.append({
      "id": module_path.name,
      "name": module_path.name,
      "required": module_path.name == REQUIRED_MODULE,
      "version": version.removeprefix("v"),
      "release": version,
      "versions": [release for _, release in releases],
    })
  return modules


def validate_selection(catalog_dir: Path, selected: list[str]) -> list[str]:
  available = {module["id"] for module in list_modules(catalog_dir)}
  selection = list(dict.fromkeys(selected))
  if REQUIRED_MODULE not in selection:
    selection.insert(0, REQUIRED_MODULE)
  unknown = set(selection) - available
  if unknown:
    raise ValueError(f"Unknown module(s): {', '.join(sorted(unknown))}")
  return selection
