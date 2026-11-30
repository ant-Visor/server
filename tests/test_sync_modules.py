import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import sync_modules  # noqa: E402


def git(cwd, *args):
  subprocess.run(
    ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
    cwd=cwd, check=True, capture_output=True,
  )


def add_release(repo: Path, module_id: str, version: str, manifest_version: str | None = None) -> None:
  release = repo / module_id / version
  release.mkdir(parents=True)
  (release / "__init__.py").write_text("x = 1\n", encoding="utf-8")
  (release / "module.json").write_text(
    json.dumps({"version": manifest_version or version}), encoding="utf-8"
  )


def commit_all(repo: Path, message: str) -> None:
  git(repo, "add", "-A")
  git(repo, "commit", "-q", "-m", message)


def make_repo(root: Path, name: str, releases: dict[str, str]) -> Path:
  repo = root / name
  repo.mkdir()
  git(repo, "init", "-q", "-b", "main")
  for module_id, version in releases.items():
    add_release(repo, module_id, version)
  commit_all(repo, "init")
  return repo


class SyncModulesTests(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.root = Path(self._tmp.name)
    self.addCleanup(self._tmp.cleanup)

  def run_sync(self, sources):
    sources_file = self.root / "sources.json"
    sources_file.write_text(json.dumps({"sources": sources}), encoding="utf-8")
    return sync_modules.main([
      "--sources", str(sources_file),
      "--src-dir", str(self.root / "src"),
      "--catalog-dir", str(self.root / "catalog"),
    ])

  def test_merges_multiple_sources_and_updates_in_place(self):
    a = make_repo(self.root, "a", {"base": "1.0.0"})
    b = make_repo(self.root, "b", {"extra": "0.2.0"})
    sources = [
      {"name": "a", "url": str(a), "ref": "main"},
      {"name": "b", "url": str(b), "ref": "main"},
    ]
    self.assertEqual(self.run_sync(sources), 0)
    catalog = self.root / "catalog"
    self.assertTrue((catalog / "base" / "1.0.0" / "__init__.py").is_file())
    self.assertTrue((catalog / "extra" / "0.2.0" / "module.json").is_file())

    # a new release upstream is picked up; releases of a dropped source are removed
    add_release(a, "base", "1.1.0")
    commit_all(a, "1.1.0")
    self.assertEqual(self.run_sync(sources[:1]), 0)
    self.assertTrue((catalog / "base" / "1.1.0").is_dir())
    self.assertFalse((catalog / "extra").exists())

  def test_duplicate_release_from_two_sources_fails_and_keeps_catalog(self):
    a = make_repo(self.root, "a", {"base": "1.0.0"})
    b = make_repo(self.root, "b", {"base": "1.0.0"})
    code = self.run_sync([
      {"name": "a", "url": str(a), "ref": "main"},
      {"name": "b", "url": str(b), "ref": "main"},
    ])
    self.assertEqual(code, 1)
    self.assertFalse((self.root / "catalog").exists())

  def test_refuses_to_overwrite_git_checkout(self):
    a = make_repo(self.root, "a", {"base": "1.0.0"})
    catalog = self.root / "catalog"
    (catalog / ".git").mkdir(parents=True)
    self.assertEqual(self.run_sync([{"name": "a", "url": str(a), "ref": "main"}]), 1)

  def test_release_with_mismatched_manifest_version_is_skipped(self):
    a = make_repo(self.root, "a", {"base": "1.0.0"})
    add_release(a, "bad", "1.0.0", manifest_version="9.9.9")
    commit_all(a, "bad")
    self.assertEqual(self.run_sync([{"name": "a", "url": str(a), "ref": "main"}]), 0)
    self.assertFalse((self.root / "catalog" / "bad").exists())
    self.assertTrue((self.root / "catalog" / "base").is_dir())


if __name__ == "__main__":
  unittest.main()
