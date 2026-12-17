import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from docker.errors import NotFound
from fastapi import HTTPException
from telethon.errors import PhoneCodeInvalidError

from app.auth import AuthManager
from app.delete_user import delete_user
from app.module_inventory import ModuleInventory
from app.session_files import SessionRequiredError, replace_session, verify_session
from test_module_updates import make_repository, orchestrator


def saved_user(root):
  user = root / "users/5"
  (user / "data").mkdir(parents=True)
  (user / "data/session.session").write_bytes(b"OLD SESSION")
  (user / "data/config.json").write_text('{"api_id":1,"api_hash":"old","custom":"keep"}')
  module = user / "modules/spaceTW"
  module.mkdir(parents=True)
  (module / "__init__.py").write_text("# saved module code\n")
  (module / "spaceTW.db").write_bytes(b"KEEP DATABASE")
  (module / "state.json").write_text('{"enabled":true}')
  return user


def files_in(root):
  return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class DatabaseTests(unittest.TestCase):
  def test_old_schema_is_updated_without_importing_json_modules(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      path = root / "control.sqlite3"
      with sqlite3.connect(path) as db:
        db.execute("""
          CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, status TEXT NOT NULL,
          modules_json TEXT NOT NULL, error TEXT, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)
        """)
        db.execute("INSERT INTO users (telegram_id,status,modules_json) VALUES (5,'running','[\"spaceTW\"]')")
      (root / "module-inventory.json").write_text('{"5":{"spaceTW":"old"}}')
      inventory = ModuleInventory(path)
      inventory.initialize()
      with inventory.connect() as db:
        self.assertNotIn("modules_json", [row[1] for row in db.execute("PRAGMA table_info(users)")])
      self.assertEqual(inventory.installed(5), {})
      self.assertEqual(inventory.get_user(5)["status"], "running")

  def test_delete_is_one_transaction_including_notification_state(self):
    with tempfile.TemporaryDirectory() as tmp:
      inventory = ModuleInventory(Path(tmp) / "control.sqlite3")
      inventory.record(5, ["base"], {"base": "a"})
      inventory.mark_notified(5, {"base": "b"})
      with inventory.connect() as db:
        db.execute("""
          CREATE TRIGGER reject_delete BEFORE DELETE ON users
          BEGIN SELECT RAISE(ABORT, 'fail'); END
        """)
      with self.assertRaises(sqlite3.IntegrityError):
        inventory.delete_user(5)
      self.assertIsNotNone(inventory.get_user(5))
      self.assertEqual(inventory.installed(5), {"base": "a"})
      self.assertEqual(inventory.notified(5), {"base": "b"})


class DeletionTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.user = saved_user(self.root)
    self.inventory = ModuleInventory(self.root / "control.sqlite3")
    self.inventory.record(5, ["base", "spaceTW"], {"base": "a", "spaceTW": "b"})
    self.inventory.mark_notified(5, {"spaceTW": "c"})
    self.inventory.record(6, ["base"], {"base": "a"})
    self.worker = Mock(status="running")
    self.client = Mock()
    self.client.containers.get.return_value = self.worker

  def test_delete_preserves_files_and_other_users_and_can_repeat(self):
    before = files_in(self.user)
    order = []
    self.worker.stop.side_effect = lambda **kwargs: order.append("stop")
    self.worker.remove.side_effect = lambda: order.append("remove")
    delete_user(5, self.inventory, self.client)
    self.assertEqual(order, ["stop", "remove"])
    self.assertIsNone(self.inventory.get_user(5))
    self.assertEqual(self.inventory.installed(5), {})
    self.assertEqual(self.inventory.notified(5), {})
    self.assertEqual(self.inventory.installed(6), {"base": "a"})
    self.assertEqual(files_in(self.user), before)
    self.client.containers.get.side_effect = NotFound("missing")
    delete_user(5, self.inventory, self.client)
    self.assertEqual(files_in(self.user), before)

  def test_failed_container_removal_keeps_database_records(self):
    self.worker.remove.side_effect = RuntimeError("busy")
    with self.assertRaises(RuntimeError):
      delete_user(5, self.inventory, self.client)
    self.assertEqual(self.inventory.installed(5)["spaceTW"], "b")

  def test_invalid_id_has_no_side_effects(self):
    with self.assertRaises(ValueError):
      delete_user(-1, self.inventory, self.client)
    self.client.containers.get.assert_not_called()


class SessionFilesTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.user = saved_user(Path(self.tmp.name))
    self.candidate = self.user / ".auth/login.session"
    self.candidate.parent.mkdir()
    self.candidate.write_bytes(b"NEW SESSION")

  def test_session_swap_preserves_module_data_and_removes_old_sidecars(self):
    module_data = files_in(self.user / "modules")
    journal = self.user / "data/session.session-journal"
    journal.write_bytes(b"OLD JOURNAL")
    replace_session(self.user, self.candidate, {"api_id": 2})
    self.assertEqual((self.user / "data/session.session").read_bytes(), b"NEW SESSION")
    self.assertFalse(journal.exists())
    self.assertEqual(files_in(self.user / "modules"), module_data)

  def test_copy_failure_restores_session_and_config(self):
    before = files_in(self.user)
    with patch("app.session_files.shutil.copyfile", side_effect=OSError("disk full")):
      with self.assertRaises(OSError):
        replace_session(self.user, self.candidate, {"api_id": 2})
    self.assertEqual(files_in(self.user), before)

  def test_failure_before_moving_old_session_does_not_delete_it(self):
    before = files_in(self.user)
    with patch("app.session_files.os.replace", side_effect=PermissionError("locked")):
      with self.assertRaises(PermissionError):
        replace_session(self.user, self.candidate, {"api_id": 2})
    self.assertEqual(files_in(self.user), before)

  def test_config_replacement_failure_rolls_back_both_files(self):
    before = files_in(self.user)
    replace = os.replace
    def fail_config(source, destination):
      if Path(source).name == "new-config.json":
        raise OSError("config replacement failed")
      return replace(source, destination)
    with patch("app.session_files.os.replace", side_effect=fail_config):
      with self.assertRaises(OSError):
        replace_session(self.user, self.candidate, {"api_id": 2})
    self.assertEqual(files_in(self.user), before)


class SessionVerificationTests(unittest.IsolatedAsyncioTestCase):
  async def test_saved_session_is_reused_without_login_codes(self):
    with tempfile.TemporaryDirectory() as tmp:
      user = saved_user(Path(tmp))
      client = Mock(connect=AsyncMock(), disconnect=AsyncMock(),
                    is_user_authorized=AsyncMock(return_value=True),
                    get_me=AsyncMock(return_value=SimpleNamespace(id=5)))
      with patch("app.session_files.TelegramClient", return_value=client):
        await verify_session(user, 5)
      client.send_code_request.assert_not_called()
      client.sign_in.assert_not_called()
      client.disconnect.assert_awaited_once()

  async def test_revoked_or_wrong_account_session_requires_registration(self):
    with tempfile.TemporaryDirectory() as tmp:
      user = saved_user(Path(tmp))
      for authorized, account in ((False, 5), (True, 6)):
        client = Mock(connect=AsyncMock(), disconnect=AsyncMock(),
                      is_user_authorized=AsyncMock(return_value=authorized),
                      get_me=AsyncMock(return_value=SimpleNamespace(id=account)))
        with patch("app.session_files.TelegramClient", return_value=client):
          with self.assertRaises(SessionRequiredError):
            await verify_session(user, 5)
        client.send_code_request.assert_not_called()


class AuthorizationTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.user = saved_user(self.root)
    self.settings = SimpleNamespace(api_id=1, api_hash="hash", users_dir=self.root / "users")
    self.control = Mock(replace_session=AsyncMock(return_value={"status": "session_saved"}))
    self.manager = AuthManager(self.settings, self.control)
    self.client = Mock(connect=AsyncMock(), disconnect=AsyncMock(),
                       send_code_request=AsyncMock(), sign_in=AsyncMock(),
                       get_me=AsyncMock(return_value=SimpleNamespace(id=5, username="test")))
    def create(session, *args, **kwargs):
      Path(session + ".session").write_bytes(b"NEW SESSION")
      return self.client
    patcher = patch("app.auth.TelegramClient", side_effect=create)
    patcher.start()
    self.addCleanup(patcher.stop)

  async def test_explicit_registration_always_creates_new_session_and_reports_start(self):
    old = (self.user / "data/session.session").read_bytes()
    await self.manager.start(5, "+12345678901", "userbot", "en")
    self.assertEqual((self.user / "data/session.session").read_bytes(), old)
    result = await self.manager.submit_code(5, "12345")
    self.control.replace_session.assert_awaited_once_with(5, "userbot", "en")
    self.assertEqual(result["status"], "session_saved")
    self.assertNotIn("modules", result)
    self.assertIn("запускается", result["message"])
    self.control.start_user.assert_not_called()

  async def test_failed_authorization_preserves_old_session_and_data(self):
    before = files_in(self.user)
    await self.manager.start(5, "+12345678901")
    self.client.sign_in.side_effect = PhoneCodeInvalidError(request=None)
    with self.assertRaises(ValueError):
      await self.manager.submit_code(5, "bad")
    for path, content in before.items():
      self.assertEqual((self.user / path).read_bytes(), content)
    self.control.replace_session.assert_not_awaited()

  async def test_other_telegram_account_cannot_replace_session(self):
    before = files_in(self.user)
    await self.manager.start(5, "+12345678901")
    self.client.get_me.return_value = SimpleNamespace(id=6)
    with self.assertRaises(ValueError):
      await self.manager.submit_code(5, "12345")
    self.assertEqual(files_in(self.user), before)
    self.control.replace_session.assert_not_awaited()


class LifecycleTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.user = saved_user(self.root)
    self.catalog = self.root / "catalog"
    for name in ("base", "spaceTW"):
      make_repository(self.catalog / name)
    self.inventory = ModuleInventory(self.root / "control.sqlite3")
    patches = patch.multiple(
      orchestrator, users_dir=self.root / "users", catalog_dir=self.catalog,
      inventory=self.inventory, api_token="test",
      host_users_dir=str(self.root / "users"), host_skeleton_dir=str(self.root / "skeleton"),
    )
    patches.start()
    self.addCleanup(patches.stop)
    permissions = patch.object(orchestrator, "fix_permissions")
    permissions.start()
    self.addCleanup(permissions.stop)
    self.worker = Mock(status="running", attrs={"State": {"Health": {"Status": "starting"}}})
    self.worker.stop.side_effect = lambda **kwargs: setattr(self.worker, "status", "exited")
    finder = patch.object(orchestrator, "find_worker", return_value=self.worker)
    finder.start()
    self.addCleanup(finder.stop)

  def test_session_replacement_stops_worker_preserves_modules_and_launches(self):
    self.inventory.record(5, ["base", "spaceTW"], {"base": "a", "spaceTW": "b"})
    candidate = self.user / ".auth/login.session"
    candidate.parent.mkdir()
    candidate.write_bytes(b"NEW")
    modules_before = files_in(self.user / "modules/spaceTW")
    with patch.object(orchestrator, "load_settings", return_value=SimpleNamespace(api_id=2, api_hash="new")), patch.object(
      orchestrator, "start_prepared_worker",
    ) as launch:
      result = orchestrator.save_session(5, orchestrator.SessionRequest(language="en"), "Bearer test")
    self.worker.stop.assert_called_once_with(timeout=15)
    launch.assert_called_once_with(5, ["base", "spaceTW"])
    self.assertEqual(result["status"], "session_saved")
    self.assertEqual((self.user / "data/session.session").read_bytes(), b"NEW")
    config = json.loads((self.user / "data/config.json").read_text())
    self.assertEqual(config["device"]["language"], "en")
    self.assertEqual(config["custom"], "keep")
    self.assertEqual(self.inventory.installed(5)["spaceTW"], "b")
    self.assertEqual(files_in(self.user / "modules/spaceTW"), modules_before)
    self.assertTrue((self.user / "modules/base/__init__.py").is_file())

  def test_delete_restore_recovers_all_module_code_data_and_selection(self):
    self.inventory.record(5, ["base", "spaceTW"], {"base": "a", "spaceTW": "b"})
    before = files_in(self.user)
    client = Mock()
    client.containers.get.return_value = self.worker
    delete_user(5, self.inventory, client)
    self.assertEqual(files_in(self.user), before)
    settings = orchestrator.get_settings(5, "Bearer test")
    self.assertTrue(settings["session_available"])
    self.assertFalse(any(module["enabled"] for module in settings["modules"]))
    self.assertIsNone(self.inventory.get_user(5))
    with patch.object(orchestrator, "find_worker", return_value=None), patch.object(
      orchestrator, "check_saved_session",
    ) as verify, patch.object(orchestrator, "start_prepared_worker") as launch:
      orchestrator.start_user(5, "Bearer test")
    verify.assert_called_once_with(5)
    launch.assert_called_once_with(5, ["base", "spaceTW"])
    self.assertEqual((self.user / "modules/spaceTW/spaceTW.db").read_bytes(), b"KEEP DATABASE")
    self.assertEqual((self.user / "data/session.session").read_bytes(), b"OLD SESSION")
    self.assertEqual((self.user / "modules/spaceTW/__init__.py").read_bytes(),
                     before[Path("modules/spaceTW/__init__.py")])
    self.assertEqual(self.inventory.installed(5)["spaceTW"], "restored")
    self.assertTrue(all(module["enabled"] for module in orchestrator.get_settings(5, "Bearer test")["modules"]))

  def test_worker_mounts_whole_modules_folder_and_only_requires_base(self):
    self.inventory.ensure_user(5)
    client = Mock()
    with patch.object(orchestrator, "docker_client", client):
      orchestrator.launch_worker(5, ["base"])
    mounts = client.containers.run.call_args.kwargs["mounts"]
    self.assertTrue(any(
      m["Target"] == "/app/skeleton/modules" and m["Type"] == "bind"
      and m["Source"] == str(self.user / "modules") for m in mounts
    ))
    self.assertFalse(any(m["Target"].startswith("/app/skeleton/modules/") for m in mounts))
    self.assertEqual(client.containers.run.call_args.kwargs["environment"]["UB_REQUIRED_MODULES"], "base")
    self.assertTrue((self.user / "modules/spaceTW/spaceTW.db").exists())

  def test_revoked_session_does_not_launch_or_request_codes(self):
    with patch.object(orchestrator, "verify_session", new_callable=AsyncMock,
                      side_effect=SessionRequiredError("Пройдите регистрацию")), patch.object(
      orchestrator, "launch_worker",
    ) as launch:
      with self.assertRaises(HTTPException) as error:
        orchestrator.restart_user(5, "Bearer test")
    self.assertEqual(error.exception.status_code, 409)
    launch.assert_not_called()
    self.assertTrue(orchestrator.get_settings(5, "Bearer test")["needs_registration"])

  def test_missing_container_cannot_be_created_from_settings_or_restart(self):
    before = files_in(self.user)
    with patch.object(orchestrator, "find_worker", return_value=None), patch.object(
      orchestrator, "launch_worker",
    ) as launch:
      for action in (
        lambda: orchestrator.apply_settings(5, orchestrator.SettingsRequest(), "Bearer test"),
        lambda: orchestrator.restart_user(5, "Bearer test"),
      ):
        with self.assertRaises(HTTPException) as error:
          action()
        self.assertEqual(error.exception.status_code, 409)
      launch.assert_not_called()
    self.assertEqual(files_in(self.user), before)
    self.assertIsNone(self.inventory.get_user(5))

  def test_running_worker_is_not_interrupted_by_restore(self):
    with patch.object(orchestrator, "check_saved_session") as verify, patch.object(
      orchestrator, "restore_modules",
    ) as restore:
      self.assertEqual(orchestrator.start_user(5, "Bearer test")["status"], "running")
      verify.assert_not_called()
      restore.assert_not_called()
      self.worker.stop.assert_not_called()

  def test_restore_with_no_saved_modules_installs_base(self):
    shutil.rmtree(self.user / "modules")
    self.worker.status = "exited"
    with patch.object(orchestrator, "check_saved_session"), patch.object(
      orchestrator, "start_prepared_worker",
    ) as launch:
      orchestrator.start_user(5, "Bearer test")
    launch.assert_called_once_with(5, ["base"])
    self.assertEqual(list(self.inventory.installed(5)), ["base"])

  def test_restore_keeps_module_without_catalog_source(self):
    shutil.rmtree(self.catalog / "spaceTW")
    self.worker.status = "exited"
    before = files_in(self.user / "modules/spaceTW")
    with patch.object(orchestrator, "check_saved_session"), patch.object(
      orchestrator, "start_prepared_worker",
    ):
      orchestrator.start_user(5, "Bearer test")
      orchestrator.apply_settings(5, orchestrator.SettingsRequest(), "Bearer test")
    self.assertEqual(files_in(self.user / "modules/spaceTW"), before)
    modules = {m["id"]: m for m in orchestrator.get_settings(5, "Bearer test")["modules"]}
    self.assertTrue(modules["spaceTW"]["enabled"])
    self.assertTrue(modules["spaceTW"]["source_error"])

  def test_start_failure_after_registration_keeps_new_session_for_retry(self):
    candidate = self.user / ".auth/login.session"
    candidate.parent.mkdir()
    candidate.write_bytes(b"NEW")
    with patch.object(orchestrator, "load_settings", return_value=SimpleNamespace(api_id=2, api_hash="new")), patch.object(
      orchestrator, "start_prepared_worker", side_effect=RuntimeError("Docker unavailable"),
    ):
      result = orchestrator.save_session(5, orchestrator.SessionRequest(), "Bearer test")
    self.assertTrue(result["startup_error"])
    self.assertEqual((self.user / "data/session.session").read_bytes(), b"NEW")

  def test_restore_rejects_revoked_session_before_modifying_modules(self):
    self.worker.status = "exited"
    before = files_in(self.user)
    with patch.object(orchestrator, "verify_session", new_callable=AsyncMock,
                      side_effect=SessionRequiredError("Создайте новую сессию")), patch.object(
      orchestrator, "start_prepared_worker",
    ) as start:
      with self.assertRaises(HTTPException) as error:
        orchestrator.start_user(5, "Bearer test")
    self.assertEqual(error.exception.status_code, 409)
    self.assertEqual(files_in(self.user), before)
    start.assert_not_called()

  def test_telegram_connection_failure_does_not_report_revoked_session(self):
    self.worker.status = "exited"
    with patch.object(orchestrator, "verify_session", new_callable=AsyncMock,
                      side_effect=ConnectionError("offline")), patch.object(
      orchestrator, "start_prepared_worker",
    ) as start:
      with self.assertRaises(HTTPException) as error:
        orchestrator.start_user(5, "Bearer test")
    self.assertEqual(error.exception.status_code, 503)
    self.assertFalse(orchestrator.user_status(5, "Bearer test")["needs_registration"])
    start.assert_not_called()

  def test_settings_start_cannot_recreate_a_disappeared_container(self):
    with patch.object(orchestrator, "find_worker", return_value=None), patch.object(
      orchestrator, "launch_worker",
    ) as launch:
      with self.assertRaises(HTTPException):
        orchestrator.start_prepared_worker(5, ["base"], create=False)
      launch.assert_not_called()


@unittest.skipUnless(shutil.which("bash"), "Bash required")
class DeletionScriptTests(unittest.TestCase):
  def test_script_calls_live_web_without_stopping_any_service(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      shutil.copy2(Path(__file__).parents[1] / "del-user.sh", root / "del-user.sh")
      docker = root / "docker"
      docker.write_text(
        '#!/bin/sh\n'
        'echo "$*" >> "$CALL_LOG"\n'
        'case "$*" in\n'
        '  "compose exec "*) exit 7;;\n'
        'esac\n',
      )
      docker.chmod(0o755)
      log = root / "calls"
      env = {**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"], "CALL_LOG": str(log)}
      result = subprocess.run(["bash", str(root / "del-user.sh"), "5"], env=env, capture_output=True)
      self.assertEqual(result.returncode, 7)
      self.assertEqual(log.read_text().splitlines(), [
        "compose exec -T web python -m app.delete_user 5",
      ])
      log.unlink()
      result = subprocess.run(["bash", str(root / "del-user.sh"), "../5"], env=env, capture_output=True)
      self.assertNotEqual(result.returncode, 0)
      self.assertFalse(log.exists())


if __name__ == "__main__":
  unittest.main()
