import importlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from app.module_inventory import ModuleInventory
from app.module_notifications import notification_batches, notify_updates
from app.module_sources import snapshot_module

with patch("docker.from_env", return_value=Mock()):
  orchestrator = importlib.import_module("app.orchestrator")


def git(path, *args):
  return subprocess.check_output(
    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
     "-c", "core.autocrlf=false", "-C", str(path), *args],
    stderr=subprocess.PIPE,
  ).decode().strip()


def make_repository(path):
  path.mkdir(parents=True)
  git(path, "init", "-b", "main")
  (path / "__init__.py").write_text("VALUE = 'initial'\n", encoding="utf-8")
  (path / "old_helper.py").write_text("# old\n", encoding="utf-8")
  git(path, "add", ".")
  git(path, "commit", "-m", "Initial module")
  return git(path, "rev-parse", "HEAD")


class InventoryTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.inventory = ModuleInventory(self.root / "control.sqlite3")

  def test_concurrent_users_do_not_overwrite_each_other(self):
    with ThreadPoolExecutor(max_workers=8) as pool:
      list(pool.map(lambda user: self.inventory.record(user, ["base"], {"base": str(user)}), range(1, 21)))
    self.assertEqual(len(self.inventory.users()), 20)
    for user in range(1, 21):
      self.assertEqual(self.inventory.installed(user), {"base": str(user)})

  def test_selection_prunes_removed_modules_and_retains_untouched_commits(self):
    self.inventory.record(1, ["base", "spaceTW"], {"base": "a", "spaceTW": "b"})
    self.inventory.mark_notified(1, {"spaceTW": "c"})
    self.inventory.record(1, ["base", "extra"], {"extra": "d"})
    self.assertEqual(self.inventory.installed(1), {"base": "a", "extra": "d"})
    self.assertEqual(self.inventory.notified(1), {})

  def test_failed_transaction_keeps_previous_inventory(self):
    self.inventory.record(1, ["base"], {"base": "a"})
    with self.inventory.connect() as db:
      db.execute("""
        CREATE TRIGGER reject_user BEFORE INSERT ON user_modules WHEN NEW.user_id=2
        BEGIN SELECT RAISE(ABORT, 'write failed'); END
      """)
    with self.assertRaises(sqlite3.IntegrityError):
      self.inventory.record(2, ["base"], {"base": "b"})
    self.assertEqual(self.inventory.users(), {"1": {"base": "a"}})
    self.assertFalse(list(self.root.glob("*.json")))

  def test_corrupt_inventory_is_not_silently_reset(self):
    self.inventory.database.write_text("broken database", encoding="utf-8")
    with self.assertRaises(sqlite3.DatabaseError):
      self.inventory.record(1, ["base"], {"base": "a"})
    self.assertEqual(self.inventory.database.read_text(), "broken database")

  def test_selection_without_commit_is_rejected_without_partial_write(self):
    self.inventory.record(1, ["base"], {"base": "a"})
    with self.assertRaises(ValueError):
      self.inventory.record(1, ["base", "spaceTW"], {})
    self.assertEqual(self.inventory.installed(1), {"base": "a"})


class NotificationTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.inventory = ModuleInventory(Path(self.tmp.name) / "control.sqlite3")
    self.locks = {}
    self.available = {
      "base": {"commit": "b2", "message": "Base changes"},
      "spaceTW": {"commit": "s2", "message": "Fix notifications <test>"},
    }

  def user(self, user_id, revisions):
    self.inventory.record(user_id, list(revisions), revisions)

  async def notify(self, send):
    return await notify_updates(
      self.inventory, self.available, send,
      lambda user: self.locks.setdefault(user, threading.Lock()),
    )

  async def test_only_selected_outdated_modules_are_notified_once(self):
    self.user(1, {"base": "b1", "spaceTW": "s1"})
    self.user(2, {"base": "b2"})
    send = AsyncMock()
    result = await self.notify(send)
    self.assertEqual(result["sent"], 1)
    send.assert_awaited_once()
    self.assertEqual(send.call_args.args[0], 1)
    self.assertIn("Base changes", send.call_args.args[1])
    self.assertIn("Fix notifications <test>", send.call_args.args[1])
    self.assertEqual(self.inventory.installed(1), {"base": "b1", "spaceTW": "s1"})
    await self.notify(send)
    send.assert_awaited_once()

  async def test_removing_module_from_inventory_prevents_notification(self):
    self.user(1, {"spaceTW": "s1"})
    self.inventory.record(1, [], {})
    send = AsyncMock()
    await self.notify(send)
    send.assert_not_awaited()

  async def test_failed_recipient_does_not_block_others_and_can_retry(self):
    self.user(1, {"spaceTW": "s1"})
    self.user(2, {"spaceTW": "s1"})
    send = AsyncMock(side_effect=[RuntimeError("offline"), None])
    result = await self.notify(send)
    self.assertEqual(result["failed"], [1])
    self.assertEqual(result["sent"], 1)
    self.assertEqual(self.inventory.notified(1), {})
    retry = AsyncMock()
    await self.notify(retry)
    retry.assert_awaited_once()
    self.assertEqual(retry.call_args.args[0], 1)

  async def test_reinstall_clears_old_notification_marker(self):
    self.user(1, {"spaceTW": "s1"})
    await self.notify(AsyncMock())
    self.inventory.record(1, ["spaceTW"], {"spaceTW": "s3"})
    send = AsyncMock()
    await self.notify(send)
    send.assert_awaited_once()  # Source rolled back to s2 after installing s3.

  def test_large_notification_is_split_without_losing_modules(self):
    updates = {
      "module" + str(index): {"commit": str(index), "message": "x" * 500}
      for index in range(100)
    }
    batches = list(notification_batches(updates))
    self.assertGreater(len(batches), 1)
    self.assertTrue(all(len(text) <= 3500 for text, _ in batches))
    self.assertEqual({key for _, revisions in batches for key in revisions}, set(updates))


class RestartTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.catalog = self.root / "catalog"
    self.commits = {name: make_repository(self.catalog / name) for name in ("base", "spaceTW", "extra")}
    self.user = self.root / "users" / "5"
    (self.user / "data").mkdir(parents=True)
    (self.user / "data/config.json").write_text('{"api_id":1}', encoding="utf-8")
    (self.user / "data/session.session").write_bytes(b"session")
    self.inventory = ModuleInventory(self.root / "state/control.sqlite3")
    patches = patch.multiple(
      orchestrator,
      users_dir=self.root / "users", catalog_dir=self.catalog,
      host_users_dir=str(self.root / "users"), host_skeleton_dir=str(self.root / "skeleton"),
      api_token="test", inventory=self.inventory,
    )
    patches.start()
    self.addCleanup(patches.stop)
    self.permissions = patch.object(orchestrator, "fix_permissions")
    self.permissions.start()
    self.addCleanup(self.permissions.stop)
    sources = orchestrator.prepare_module_sources(5, ["base", "spaceTW"], force=True)
    orchestrator.install_modules(5, ["base", "spaceTW"], sources, force=True)
    self.session_check = patch.object(orchestrator, "check_saved_session")
    self.session_check.start()
    self.addCleanup(self.session_check.stop)
    self.worker = Mock(status="running", attrs={
      "State": {"Health": {"Status": "starting"}},
      "Mounts": [{"Destination": "/app/skeleton/modules", "Type": "bind"}],
    })
    self.worker.name = "ub-user-5"
    self.worker.stop.side_effect = lambda **kwargs: setattr(self.worker, "status", "exited")
    self.worker.start.side_effect = lambda: self.started(5, [])
    self.find = patch.object(orchestrator, "find_worker", return_value=self.worker)
    self.find.start()
    self.addCleanup(self.find.stop)
    self.launch = patch.object(orchestrator, "launch_worker", side_effect=self.started)
    self.launch_mock = self.launch.start()
    self.addCleanup(self.launch.stop)

  def started(self, user_id, selected):
    self.assertEqual(self.worker.status, "exited")
    self.worker.status = "running"
    return self.worker

  def change_source(self, name):
    source = self.catalog / name
    (source / "__init__.py").write_text("VALUE = 'changed'\n", encoding="utf-8")
    (source / "old_helper.py").unlink()
    git(source, "add", "-A")
    git(source, "commit", "-m", "Changed code")
    return git(source, "rev-parse", "HEAD")

  def test_module_installation_records_commits(self):
    self.assertEqual(self.inventory.installed(5), {key: self.commits[key] for key in ("base", "spaceTW")})
    self.assertFalse((self.user / "data/enabled-modules.json").exists())

  def test_legacy_selection_file_cannot_override_central_inventory(self):
    legacy = self.user / "data/enabled-modules.json"
    legacy.write_text('["base", "extra"]', encoding="utf-8")
    modules = {item["id"]: item for item in orchestrator.get_settings(5, "Bearer test")["modules"]}
    self.assertTrue(modules["spaceTW"]["enabled"])
    self.assertFalse(modules["extra"]["enabled"])
    self.assertEqual(orchestrator.user_status(5, "Bearer test")["modules"], ["base", "spaceTW"])
    orchestrator.restart_user(5, "Bearer test")
    self.worker.start.assert_called_once()
    self.launch_mock.assert_not_called()
    self.assertFalse((self.user / "modules/extra").exists())
    self.assertEqual(legacy.read_text(), '["base", "extra"]')

  def test_returning_user_recovers_selection_from_saved_folders(self):
    self.inventory.delete_user(5)
    (self.user / "data/enabled-modules.json").write_text('["base", "spaceTW"]', encoding="utf-8")
    modules = orchestrator.get_settings(5, "Bearer test")["modules"]
    self.assertFalse(any(item["enabled"] for item in modules))
    self.assertEqual(self.inventory.installed(5), {})
    self.worker.status = "exited"
    orchestrator.start_user(5, "Bearer test")
    self.worker.start.assert_called_once()
    self.assertEqual(self.inventory.installed(5), {"base": "restored", "spaceTW": "restored"})
    self.assertTrue((self.user / "modules/spaceTW/__init__.py").is_file())

  def test_restart_always_repairs_code_and_preserves_all_data(self):
    module = self.user / "modules/spaceTW"
    (module / "__init__.py").write_text("# damaged\n", encoding="utf-8")
    (module / "obsolete.py").write_text("# stale\n", encoding="utf-8")
    (module / "spaceTW.db").write_bytes(b"database")
    (module / "config.json").write_text('{"notify_bot_token":"keep"}', encoding="utf-8")
    (module / "state.json").write_text('{"enabled":true}', encoding="utf-8")
    preserved = {
      path: path.read_bytes() for path in (
        module / "spaceTW.db", module / "config.json", module / "state.json",
        self.user / "data/config.json", self.user / "data/session.session",
      )
    }
    result = orchestrator.restart_user(5, "Bearer test")
    self.assertEqual(result["health"], "starting")
    self.worker.stop.assert_called_once_with(timeout=15)
    self.assertEqual((module / "__init__.py").read_text(), "VALUE = 'initial'\n")
    self.assertFalse((module / "obsolete.py").exists())
    for path, content in preserved.items():
      self.assertEqual(path.read_bytes(), content)
    self.assertEqual(self.inventory.installed(5)["spaceTW"], self.commits["spaceTW"])

  def test_inventory_changes_only_after_copy_and_before_launch(self):
    latest = self.change_source("spaceTW")
    original = orchestrator.apply_modules
    def copy(*args, **kwargs):
      self.assertEqual(self.worker.status, "exited")
      self.assertEqual(self.inventory.installed(5)["spaceTW"], self.commits["spaceTW"])
      return original(*args, **kwargs)
    def launch():
      self.assertEqual(self.inventory.installed(5)["spaceTW"], latest)
      self.assertFalse((self.user / "modules/spaceTW/old_helper.py").exists())
      return self.started(5, [])
    self.worker.start.side_effect = launch
    with patch.object(orchestrator, "apply_modules", side_effect=copy):
      orchestrator.restart_user(5, "Bearer test")

  def test_copy_failure_keeps_inventory_and_does_not_start_worker(self):
    self.change_source("spaceTW")
    before = self.inventory.users()
    with patch.object(orchestrator, "apply_modules", side_effect=OSError("disk full")):
      with self.assertRaises(OSError):
        orchestrator.restart_user(5, "Bearer test")
    self.assertEqual(self.inventory.users(), before)
    self.assertEqual(self.worker.status, "exited")
    self.launch_mock.assert_not_called()

  def test_invalid_source_does_not_stop_running_worker(self):
    shutil.rmtree(self.catalog / "spaceTW/.git")
    with self.assertRaises(HTTPException) as error:
      orchestrator.restart_user(5, "Bearer test")
    self.assertEqual(error.exception.status_code, 400)
    self.worker.stop.assert_not_called()
    self.launch_mock.assert_not_called()

  def test_failed_stop_prevents_copy(self):
    self.worker.stop.side_effect = RuntimeError("cannot stop")
    with patch.object(orchestrator, "apply_modules") as copy:
      with self.assertRaises(RuntimeError):
        orchestrator.restart_user(5, "Bearer test")
      copy.assert_not_called()
    self.launch_mock.assert_not_called()

  def test_permission_failure_does_not_advance_inventory_or_start(self):
    self.change_source("spaceTW")
    before = self.inventory.users()
    with patch.object(orchestrator, "fix_permissions", side_effect=RuntimeError("permissions")):
      with self.assertRaises(RuntimeError):
        orchestrator.restart_user(5, "Bearer test")
    self.assertEqual(self.inventory.users(), before)
    self.launch_mock.assert_not_called()

  def test_settings_refresh_all_selected_modules_and_delete_deselected_data(self):
    latest = self.change_source("spaceTW")
    (self.user / "modules/spaceTW/state.json").write_text("keep until removed")
    request = orchestrator.SettingsRequest(modules=[{"id": "spaceTW"}, {"id": "extra"}])
    orchestrator.apply_settings(5, request, "Bearer test")
    self.assertEqual(self.inventory.installed(5)["spaceTW"], latest)
    self.assertEqual(self.inventory.installed(5)["extra"], self.commits["extra"])
    request = orchestrator.SettingsRequest(modules=[{"id": "base"}])
    orchestrator.apply_settings(5, request, "Bearer test")
    self.assertEqual(self.inventory.installed(5), {"base": self.commits["base"]})
    self.assertFalse((self.user / "modules/spaceTW").exists())
    self.assertEqual(self.worker.start.call_count, 2)
    self.launch_mock.assert_not_called()

  def test_unchanged_settings_restart_existing_container_every_time(self):
    for _ in range(2):
      result = orchestrator.apply_settings(5, orchestrator.SettingsRequest(), "Bearer test")
      self.assertTrue(result["changed"])
    self.assertEqual(self.worker.start.call_count, 2)
    self.launch_mock.assert_not_called()

  def test_legacy_container_migrates_to_whole_folder_mount_once(self):
    self.worker.attrs["Mounts"] = [
      {"Destination": "/app/skeleton/modules", "Type": "tmpfs"},
      {"Destination": "/app/skeleton/modules/base", "Type": "bind"},
    ]
    orchestrator.restart_user(5, "Bearer test")
    self.launch_mock.assert_called_once_with(5, ["base", "spaceTW"])
    self.worker.start.assert_not_called()

  def test_settings_expose_commit_message_and_update_flag(self):
    latest = self.change_source("spaceTW")
    modules = {item["id"]: item for item in orchestrator.get_settings(5, "Bearer test")["modules"]}
    self.assertEqual(modules["spaceTW"]["installed"], self.commits["spaceTW"])
    self.assertEqual(modules["spaceTW"]["available"], latest)
    self.assertEqual(modules["spaceTW"]["message"], "Changed code")
    self.assertTrue(modules["spaceTW"]["update_available"])

  def test_unauthorized_calls_have_no_effect(self):
    with self.assertRaises(HTTPException):
      orchestrator.restart_user(5, "Bearer wrong")
    with self.assertRaises(HTTPException):
      orchestrator.start_user(5, "Bearer wrong")
    with self.assertRaises(HTTPException):
      orchestrator.notify_modules(orchestrator.NotifyRequest(), "Bearer wrong")
    self.worker.stop.assert_not_called()

  def test_notify_endpoint_selects_requested_local_repository(self):
    latest = self.change_source("spaceTW")
    sender = AsyncMock(return_value={"sent": 1, "skipped": 0, "failed": []})
    with patch.object(orchestrator, "send_update_notifications", sender):
      result = orchestrator.notify_modules(orchestrator.NotifyRequest(modules=["spaceTW"]), "Bearer test")
    self.assertEqual(result["sent"], 1)
    available = sender.call_args.args[3]
    self.assertEqual(available, {"spaceTW": {"commit": latest, "message": "Changed code"}})
    self.assertEqual(self.inventory.installed(5)["spaceTW"], self.commits["spaceTW"])

  def test_git_snapshot_does_not_mix_in_uncommitted_files_or_user_data(self):
    source = self.catalog / "spaceTW"
    (source / "__init__.py").write_text("# unfinished edit\n", encoding="utf-8")
    (source / "state.json").write_text('{"token":"private"}', encoding="utf-8")
    (source / "untracked.py").write_text("# not deployed\n", encoding="utf-8")
    snapshot = snapshot_module(source)
    self.assertEqual(snapshot.commit, self.commits["spaceTW"])
    self.assertEqual(snapshot.files[Path("__init__.py")], b"VALUE = 'initial'\n")
    self.assertNotIn(Path("state.json"), snapshot.files)
    self.assertNotIn(Path("untracked.py"), snapshot.files)


class StatusTests(unittest.IsolatedAsyncioTestCase):
  async def test_deleted_user_status_still_reports_saved_session_and_missing_container(self):
    from app import web
    with patch.object(web, "_telegram_user", return_value=5), patch.object(
      web.store, "get", new_callable=AsyncMock, return_value=None,
    ), patch.object(
      web.orchestrator, "user_status", new_callable=AsyncMock,
      return_value={"status": "not_started", "session_available": True, "modules": ["base", "spaceTW"]},
    ):
      result = await web.status("test")
    self.assertTrue(result["session_available"])
    self.assertEqual(result["worker"]["status"], "not_started")
    self.assertEqual(result["modules"], ["base", "spaceTW"])

  async def test_web_status_uses_inventory_selection_instead_of_control_db_cache(self):
    from app import web
    with patch.object(web, "_telegram_user", return_value=5), patch.object(
      web.store, "get", new_callable=AsyncMock,
      return_value={"status": "running", "modules": ["extra"]},
    ), patch.object(
      web.orchestrator, "user_status", new_callable=AsyncMock,
      return_value={"status": "running", "modules": ["base", "spaceTW"]},
    ):
      result = await web.status("test")
    self.assertEqual(result["modules"], ["base", "spaceTW"])


@unittest.skipUnless(shutil.which("bash"), "Bash required")
class UpdateScriptTests(unittest.TestCase):
  def test_script_pulls_catalog_and_notifies_even_when_head_did_not_change(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      origin = root / "origin"
      make_repository(origin)
      server = root / "server"
      (server / "modules").mkdir(parents=True)
      shutil.copy2(Path(__file__).parents[1] / "update_modules.sh", server / "update_modules.sh")
      git(server / "modules", "clone", str(origin), "base")
      bin_dir = root / "bin"
      bin_dir.mkdir()
      log = root / "calls"
      docker = bin_dir / "docker"
      docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALL_LOG"\n', encoding="utf-8")
      docker.chmod(0o755)
      environment = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "CALL_LOG": str(log)}
      environment.pop("MODULES_DIR", None)
      for _ in range(2):
        subprocess.run(["bash", str(server / "update_modules.sh")], env=environment, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
      calls = log.read_text().splitlines()
      self.assertEqual(calls, ["compose exec -T orchestrator python -m app.module_admin base"] * 2)
      result = subprocess.run(
        ["bash", str(server / "update_modules.sh"), "../outside"], env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
      )
      self.assertNotEqual(result.returncode, 0)
      self.assertEqual(log.read_text().splitlines(), calls)


if __name__ == "__main__":
  unittest.main()
