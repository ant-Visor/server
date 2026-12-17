import json
import tempfile
import unittest
from pathlib import Path

from app.user_modules import apply_modules, module_state


def make_module(catalog: Path, module_id: str, files: dict[str, str] | None = None) -> None:
  module = catalog / module_id
  module.mkdir(parents=True)
  for name, text in (files or {"__init__.py": "# module\n"}).items():
    target = module / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


class UserModulesTests(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    root = Path(self._tmp.name)
    self.catalog = root / "catalog"
    self.user = root / "users" / "5"
    (self.user / "data").mkdir(parents=True)
    (self.user / "modules").mkdir()
    make_module(self.catalog, "base")
    make_module(self.catalog, "spaceTW", {"__init__.py": "# spaceTW\n", "notify_bot.py": "# notify\n"})
    make_module(self.catalog, "extra")

  def test_first_install_copies_flat_modules_without_per_user_selection_file(self):
    self.assertTrue(apply_modules(self.catalog, self.user, ["spaceTW"], []))
    self.assertEqual((self.user / "modules" / "spaceTW" / "__init__.py").read_text(), "# spaceTW\n")
    self.assertTrue((self.user / "modules" / "spaceTW" / "notify_bot.py").is_file())
    self.assertFalse((self.user / "data" / "installed-modules.json").exists())
    self.assertFalse((self.user / "data" / "enabled-modules.json").exists())

  def test_second_apply_without_changes_is_a_noop(self):
    apply_modules(self.catalog, self.user, ["spaceTW"], [])
    self.assertFalse(apply_modules(self.catalog, self.user, ["base", "spaceTW"], ["base", "spaceTW"]))

  def test_catalog_changes_do_not_update_existing_code_or_data(self):
    apply_modules(self.catalog, self.user, ["spaceTW"], [])
    module_dir = self.user / "modules" / "spaceTW"
    (module_dir / "config.json").write_text('{"notify_bot_token":"saved"}', encoding="utf-8")
    (module_dir / "spaceTW.db").write_bytes(b"user database")
    before = {path.name: path.read_bytes() for path in module_dir.iterdir()}
    (self.catalog / "spaceTW" / "__init__.py").write_text("# changed\n", encoding="utf-8")
    (self.catalog / "spaceTW" / "notify_bot.py").unlink()
    self.assertFalse(apply_modules(self.catalog, self.user, ["spaceTW"], ["base", "spaceTW"]))
    self.assertEqual({path.name: path.read_bytes() for path in module_dir.iterdir()}, before)
    state = {item["id"]: item for item in module_state(self.catalog, ["base", "spaceTW"])}
    self.assertEqual(state["spaceTW"], {"id": "spaceTW", "required": False, "enabled": True})
    self.assertTrue(state["base"]["required"])
    self.assertFalse(state["extra"]["enabled"])

  def test_legacy_version_metadata_does_not_reinstall_modules(self):
    apply_modules(self.catalog, self.user, ["spaceTW"], [])
    legacy = self.user / "data" / "installed-modules.json"
    legacy.write_text(json.dumps({"base": "1.0.0", "spaceTW": "1.0.0"}), encoding="utf-8")
    (self.catalog / "spaceTW" / "__init__.py").write_text("# changed\n", encoding="utf-8")
    self.assertFalse(apply_modules(self.catalog, self.user, ["spaceTW"], ["base", "spaceTW"]))
    self.assertEqual((self.user / "modules" / "spaceTW" / "__init__.py").read_text(), "# spaceTW\n")
    self.assertEqual(json.loads(legacy.read_text())["spaceTW"], "1.0.0")

  def test_missing_entrypoint_is_repaired_without_losing_data(self):
    apply_modules(self.catalog, self.user, ["spaceTW"], [])
    module_dir = self.user / "modules" / "spaceTW"
    (module_dir / "state.json").write_text("{}", encoding="utf-8")
    (module_dir / "__init__.py").unlink()
    self.assertTrue(apply_modules(self.catalog, self.user, ["spaceTW"], ["base", "spaceTW"]))
    self.assertTrue((module_dir / "__init__.py").is_file())
    self.assertTrue((module_dir / "state.json").is_file())

  def test_deselected_module_is_deleted_with_its_data(self):
    apply_modules(self.catalog, self.user, ["spaceTW"], [])
    module_dir = self.user / "modules" / "spaceTW"
    (module_dir / "spaceTW.db").write_text("data", encoding="utf-8")
    legacy = self.user / "modules" / ".disabled" / "spaceTW"
    legacy.mkdir(parents=True)
    (legacy / "old.db").write_text("old", encoding="utf-8")

    self.assertTrue(apply_modules(self.catalog, self.user, ["base"], ["base", "spaceTW"]))
    self.assertFalse(module_dir.exists())
    self.assertFalse(legacy.exists())
    self.assertTrue((self.user / "modules" / "base" / "__init__.py").is_file())

    self.assertTrue(apply_modules(self.catalog, self.user, ["spaceTW"], ["base"]))
    self.assertFalse((module_dir / "spaceTW.db").exists())
    self.assertTrue((module_dir / "__init__.py").is_file())

  def test_base_cannot_be_removed(self):
    apply_modules(self.catalog, self.user, ["base", "extra"], [])
    apply_modules(self.catalog, self.user, ["extra"], ["base", "extra"])
    self.assertTrue((self.user / "modules" / "base" / "__init__.py").is_file())

  def test_unknown_module_is_rejected_before_installation(self):
    for module_id in ("nope", "../outside"):
      with self.subTest(module_id=module_id), self.assertRaises(ValueError):
        apply_modules(self.catalog, self.user, ["spaceTW", module_id], [])
    self.assertFalse((self.user / "data" / "enabled-modules.json").exists())
    self.assertEqual(list((self.user / "modules").iterdir()), [])

  def test_repository_metadata_tests_and_private_data_are_not_installed(self):
    make_module(self.catalog, "nested", {
      "__init__.py": "# module\n",
      "helpers/__init__.py": "# helper\n",
      ".git/hook.py": "# git\n",
      ".venv/library.py": "# env\n",
      "__pycache__/cache.py": "# cache\n",
      "tests/test_module.py": "# test\n",
      "config.json": '{"token":"source-secret"}',
      "spaceTW.db": "source database",
    })
    apply_modules(self.catalog, self.user, ["nested"], [])
    module_dir = self.user / "modules" / "nested"
    installed = {path.relative_to(module_dir).as_posix() for path in module_dir.rglob("*") if path.is_file()}
    self.assertEqual(installed, {"__init__.py", "helpers/__init__.py"})


if __name__ == "__main__":
  unittest.main()
