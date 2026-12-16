import json
import tempfile
import unittest
from pathlib import Path

from app.user_modules import apply_modules, enabled_modules, installed_versions, module_state


def make_release(catalog: Path, module_id: str, version: str, files: dict[str, str] | None = None) -> None:
  release = catalog / module_id / version
  release.mkdir(parents=True)
  for name, text in (files or {"__init__.py": f"VERSION = '{version}'\n"}).items():
    (release / name).write_text(text, encoding="utf-8")


class UserModulesTests(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    root = Path(self._tmp.name)
    self.catalog = root / "catalog"
    self.user = root / "users" / "5"
    (self.user / "data").mkdir(parents=True)
    (self.user / "modules").mkdir()
    make_release(self.catalog, "base", "1.0.0")
    make_release(self.catalog, "spaceTW", "1.0.0", {"__init__.py": "v1\n", "notify_bot.py": "old\n"})
    make_release(self.catalog, "spaceTW", "1.1.0", {"__init__.py": "v11\n"})
    make_release(self.catalog, "extra", "0.1.0")

  def test_first_install_uses_latest_and_records_state(self):
    self.assertTrue(apply_modules(self.catalog, self.user, {"spaceTW": None}))
    self.assertEqual(enabled_modules(self.user), ["base", "spaceTW"])
    self.assertEqual(installed_versions(self.user), {"base": "1.0.0", "spaceTW": "1.1.0"})
    self.assertEqual((self.user / "modules" / "spaceTW" / "__init__.py").read_text(), "v11\n")

  def test_second_apply_without_changes_is_a_noop(self):
    apply_modules(self.catalog, self.user, {"spaceTW": None})
    self.assertFalse(apply_modules(self.catalog, self.user, {"base": None, "spaceTW": None}))

  def test_installed_version_stays_pinned_until_requested(self):
    apply_modules(self.catalog, self.user, {"spaceTW": "1.0.0"})
    self.assertFalse(apply_modules(self.catalog, self.user, {"spaceTW": None}))
    self.assertEqual(installed_versions(self.user)["spaceTW"], "1.0.0")
    state = {item["id"]: item for item in module_state(self.catalog, self.user)}
    self.assertEqual(state["spaceTW"]["installed"], "1.0.0")
    self.assertEqual(state["spaceTW"]["latest"], "1.1.0")
    self.assertEqual(state["spaceTW"]["versions"], ["1.1.0", "1.0.0"])
    self.assertTrue(state["base"]["required"])
    self.assertFalse(state["extra"]["enabled"])

  def test_version_change_replaces_code_but_keeps_data(self):
    apply_modules(self.catalog, self.user, {"spaceTW": "1.0.0"})
    module_dir = self.user / "modules" / "spaceTW"
    (module_dir / "state.json").write_text("{}", encoding="utf-8")
    self.assertTrue((module_dir / "notify_bot.py").is_file())

    self.assertTrue(apply_modules(self.catalog, self.user, {"spaceTW": "1.1.0"}))
    self.assertEqual((module_dir / "__init__.py").read_text(), "v11\n")
    self.assertFalse((module_dir / "notify_bot.py").exists())
    self.assertTrue((module_dir / "state.json").is_file())

  def test_deselected_module_is_deleted_with_its_data(self):
    apply_modules(self.catalog, self.user, {"spaceTW": None})
    module_dir = self.user / "modules" / "spaceTW"
    (module_dir / "spaceTW.db").write_text("data", encoding="utf-8")
    legacy = self.user / "modules" / ".disabled" / "spaceTW"
    legacy.mkdir(parents=True)
    (legacy / "old.db").write_text("old", encoding="utf-8")

    self.assertTrue(apply_modules(self.catalog, self.user, {"base": None}))
    self.assertFalse(module_dir.exists())
    self.assertFalse(legacy.exists())
    self.assertEqual(enabled_modules(self.user), ["base"])

    self.assertTrue(apply_modules(self.catalog, self.user, {"spaceTW": None}))
    self.assertFalse((module_dir / "spaceTW.db").exists())
    self.assertTrue((module_dir / "__init__.py").is_file())

  def test_base_cannot_be_removed(self):
    apply_modules(self.catalog, self.user, {"base": None, "extra": None})
    apply_modules(self.catalog, self.user, {"extra": None})
    self.assertIn("base", enabled_modules(self.user))
    self.assertTrue((self.user / "modules" / "base" / "__init__.py").is_file())

  def test_unknown_module_or_version_is_rejected_without_changes(self):
    with self.assertRaises(ValueError):
      apply_modules(self.catalog, self.user, {"nope": None})
    with self.assertRaises(ValueError):
      apply_modules(self.catalog, self.user, {"spaceTW": "9.9.9"})
    self.assertEqual(enabled_modules(self.user), [])
    self.assertFalse((self.user / "data" / "installed-modules.json").exists())


if __name__ == "__main__":
  unittest.main()
