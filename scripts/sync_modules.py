#!/usr/bin/env python3
"""Build the server module catalog from a list of git repositories.

Each source repository is either a collection of releases,
<module-id>/<semver>/{module.json,__init__.py,...}, or a single module (module.json and
__init__.py in the repo root); then the module id is the source name and the version comes
from module.json. Sources are cloned/updated into --src-dir and the releases are merged into --catalog-dir,
which is the directory Compose mounts into web/orchestrator (MODULES_DIR).

Which catalog modules users may actually pick is still decided by SERVER_MODULE_ALLOWLIST.

Usage:
  python scripts/sync_modules.py [--sources modules.sources.json]
                                 [--src-dir .modules-src] [--catalog-dir modules]
                                 [--no-fetch]
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
VERSION_RE = re.compile(r"v?\d+\.\d+\.\d+")
IGNORED_NAMES = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".git")
ROOT_IGNORED_NAMES = shutil.ignore_patterns(
  "__pycache__", "*.pyc", "*.pyo", ".git", ".gitignore", "README*", "tests",
)


class SyncError(Exception):
  pass


def run_git(args: list[str], cwd: Path | None = None) -> None:
  result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
  if result.returncode != 0:
    raise SyncError(f"git {' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")


def load_sources(path: Path) -> list[dict]:
  try:
    data = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, json.JSONDecodeError) as exc:
    raise SyncError(f"Cannot read sources file {path}: {exc}") from exc

  sources = data.get("sources") if isinstance(data, dict) else None
  if not isinstance(sources, list) or not sources:
    raise SyncError(f"{path} must contain a non-empty 'sources' list")

  seen = set()
  for source in sources:
    name, url = source.get("name", ""), source.get("url", "")
    if not NAME_RE.fullmatch(name):
      raise SyncError(f"Invalid source name: {name!r}")
    if not url:
      raise SyncError(f"Source {name} has no url")
    if name in seen:
      raise SyncError(f"Duplicate source name: {name}")
    seen.add(name)
  return sources


def update_source(source: dict, src_dir: Path) -> Path:
  """Clone or fast-forward a source repo to its ref; local changes are discarded."""
  target = src_dir / source["name"]
  ref = source.get("ref") or "HEAD"
  if not (target / ".git").is_dir():
    target.mkdir(parents=True, exist_ok=True)
    run_git(["init", "-q"], cwd=target)
    run_git(["remote", "add", "origin", source["url"]], cwd=target)
  else:
    run_git(["remote", "set-url", "origin", source["url"]], cwd=target)
  run_git(["fetch", "-q", "--depth", "1", "origin", ref], cwd=target)
  run_git(["reset", "-q", "--hard", "FETCH_HEAD"], cwd=target)
  run_git(["clean", "-qfdx"], cwd=target)
  return target


def collect_single_module(repo: Path, module_id: str) -> dict[tuple[str, str], Path]:
  """A repo that is itself one module: module.json and __init__.py in the root, id = source name."""
  try:
    version = str(json.loads((repo / "module.json").read_text(encoding="utf-8")).get("version", ""))
  except (OSError, json.JSONDecodeError):
    raise SyncError(f"{module_id}: unreadable module.json") from None
  if not VERSION_RE.fullmatch(version):
    raise SyncError(f"{module_id}: module.json needs a semantic 'version', got {version!r}")
  return {(module_id, version.removeprefix("v")): repo}


def collect_releases(repo: Path, source_name: str = "") -> dict[tuple[str, str], Path]:
  """Return {(module_id, version): release_dir} for valid releases in one repo."""
  if (repo / "module.json").is_file() and (repo / "__init__.py").is_file():
    if not NAME_RE.fullmatch(source_name):
      raise SyncError(f"Invalid module id: {source_name!r}")
    return collect_single_module(repo, source_name)
  releases = {}
  for module_dir in sorted(repo.iterdir()):
    if not module_dir.is_dir() or not NAME_RE.fullmatch(module_dir.name):
      continue
    for release_dir in sorted(module_dir.iterdir()):
      if not release_dir.is_dir() or not VERSION_RE.fullmatch(release_dir.name):
        continue
      manifest = release_dir / "module.json"
      if not (release_dir / "__init__.py").is_file() or not manifest.is_file():
        continue
      try:
        version = str(json.loads(manifest.read_text(encoding="utf-8")).get("version", release_dir.name))
      except (OSError, json.JSONDecodeError):
        print(f"skip {module_dir.name}/{release_dir.name}: unreadable module.json")
        continue
      if version.removeprefix("v") != release_dir.name.removeprefix("v"):
        print(f"skip {module_dir.name}/{release_dir.name}: module.json version {version} does not match directory")
        continue
      releases[(module_dir.name, release_dir.name)] = release_dir
  return releases


def merge_sources(repos: dict[str, Path]) -> dict[tuple[str, str], tuple[str, Path]]:
  merged: dict[tuple[str, str], tuple[str, Path]] = {}
  for source_name, repo in repos.items():
    for key, release_dir in collect_releases(repo, source_name).items():
      if key in merged:
        raise SyncError(f"{key[0]}@{key[1]} is provided by both '{merged[key][0]}' and '{source_name}'")
      merged[key] = (source_name, release_dir)
  return merged


def sync_catalog(merged: dict[tuple[str, str], tuple[str, Path]], catalog_dir: Path) -> None:
  """Update catalog_dir in place (it is bind-mounted into containers, so it must not be replaced)."""
  if (catalog_dir / ".git").exists():
    raise SyncError(f"{catalog_dir} is a git checkout; refusing to overwrite it. Use a dedicated catalog directory.")
  catalog_dir.mkdir(parents=True, exist_ok=True)

  wanted = set(merged)
  for module_dir in list(catalog_dir.iterdir()):
    if not module_dir.is_dir() or module_dir.name.startswith("."):
      continue
    for release_dir in list(module_dir.iterdir()):
      if release_dir.is_dir() and (module_dir.name, release_dir.name) not in wanted:
        shutil.rmtree(release_dir)
        print(f"removed {module_dir.name}/{release_dir.name}")
    if not any(module_dir.iterdir()):
      module_dir.rmdir()

  for (module_id, version), (source_name, release_dir) in sorted(merged.items()):
    target = catalog_dir / module_id / version
    if target.exists():
      shutil.rmtree(target)
    shutil.copytree(release_dir, target, ignore=ROOT_IGNORED_NAMES if (release_dir / ".git").exists() else IGNORED_NAMES)
    print(f"synced {module_id}@{version} from {source_name}")


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--sources", type=Path, default=Path("modules.sources.json"))
  parser.add_argument("--src-dir", type=Path, default=Path(".modules-src"))
  parser.add_argument("--catalog-dir", type=Path, default=Path("modules"))
  parser.add_argument("--no-fetch", action="store_true", help="reuse existing clones in --src-dir without fetching")
  args = parser.parse_args(argv)

  try:
    sources = load_sources(args.sources)
    repos = {}
    for source in sources:
      repos[source["name"]] = (
        args.src_dir / source["name"] if args.no_fetch else update_source(source, args.src_dir)
      )
    merged = merge_sources(repos)
    if not merged:
      raise SyncError("No valid module releases found in any source; catalog left untouched")
    sync_catalog(merged, args.catalog_dir)
  except SyncError as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
