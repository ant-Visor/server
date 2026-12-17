import asyncio
import importlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from app.auth import AuthManager
from app.module_inventory import ModuleInventory
from app.user_operations import UserOperations
from test_module_updates import orchestrator
from test_user_lifecycle import saved_user, files_in

web = importlib.import_module("app.web")


class UserOperationsTests(unittest.IsolatedAsyncioTestCase):
  async def test_deletion_rejects_queued_target_mutations_without_blocking_other_users(self):
    gate = UserOperations()
    active = asyncio.Event()
    release = asyncio.Event()
    queued = asyncio.Event()
    deleting = asyncio.Event()
    effects = []

    async def first():
      async with gate.operation(5):
        active.set()
        await release.wait()
        effects.append("first")

    async def stale():
      queued.set()
      async with gate.operation(5):
        effects.append("stale")

    async def delete():
      deleting.set()
      async with gate.deletion(5):
        effects.append("delete")

    first_task = asyncio.create_task(first())
    await active.wait()
    stale_task = asyncio.create_task(stale())
    await queued.wait()
    delete_task = asyncio.create_task(delete())
    await deleting.wait()
    try:
      with self.assertRaises(HTTPException):
        async with gate.operation(5):
          self.fail("New mutation accepted during deletion")
      async with gate.operation(6):
        effects.append("other")
    finally:
      release.set()
    await first_task
    with self.assertRaises(HTTPException):
      await stale_task
    await delete_task
    self.assertEqual(effects, ["other", "first", "delete"])
    async with gate.operation(5):
      effects.append("intentional restore")
    self.assertEqual(effects[-1], "intentional restore")

  async def test_failed_deletion_releases_only_its_own_gate(self):
    gate = UserOperations()
    with self.assertRaises(RuntimeError):
      async with gate.deletion(5):
        async with gate.operation(6):
          pass
        with self.assertRaises(HTTPException):
          async with gate.deletion(5):
            pass
        raise RuntimeError("Docker unavailable")
    async with gate.operation(5):
      pass


class OnlineDeletionTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.user = saved_user(self.root)
    self.inventory = ModuleInventory(self.root / "control.sqlite3")
    self.inventory.record(5, ["base"], {"base": "a"})
    self.inventory.record(6, ["base"], {"base": "b"})
    self.events = []
    self.clients = {}
    self.control = Mock()

    async def promote(user_id, device, language):
      self.events.append(("session", user_id))
      self.inventory.set_user(user_id, "stopped")
      return {"status": "session_saved"}

    async def remove(user_id):
      self.assertNotIn(user_id, self.manager.pending)
      self.events.append(("delete", user_id))
      self.inventory.delete_user(user_id)
      return {"status": "deleted", "telegram_id": user_id}

    self.control.replace_session = AsyncMock(side_effect=promote)
    self.control.delete_user = AsyncMock(side_effect=remove)
    self.control.restart = AsyncMock()
    self.manager = AuthManager(
      SimpleNamespace(api_id=1, api_hash="test", users_dir=self.root / "users"), self.control,
    )
    def client_factory(session, *args, **kwargs):
      user_id = int(Path(session).parent.parent.name)
      Path(session + ".session").write_bytes(b"candidate")
      return self.clients.setdefault(user_id, Mock(
        connect=AsyncMock(), disconnect=AsyncMock(), send_code_request=AsyncMock(),
        sign_in=AsyncMock(),
        get_me=AsyncMock(return_value=SimpleNamespace(id=user_id, username=f"user{user_id}")),
      ))
    patches = [
      patch("app.auth.TelegramClient", side_effect=client_factory),
      patch.multiple(
        web, auth_manager=self.manager, orchestrator=self.control, user_operations=UserOperations(),
        settings=SimpleNamespace(orchestrator_token="secret"),
      ),
      patch.object(web, "_telegram_user", side_effect=lambda data: int(data)),
    ]
    for item in patches:
      item.start()
      self.addCleanup(item.stop)

  async def begin(self, user_id):
    return await web.auth_start(web.AuthStart(init_data=str(user_id), phone="+12345678901"))

  async def test_only_target_pending_login_is_cancelled_and_files_are_preserved(self):
    before = files_in(self.user)
    await self.begin(5)
    await self.begin(6)
    result = await web.delete_user(5, "Bearer secret")
    self.assertEqual(result["status"], "deleted")
    self.assertNotIn(5, self.manager.pending)
    self.assertIn(6, self.manager.pending)
    self.clients[5].disconnect.assert_awaited_once()
    self.clients[6].disconnect.assert_not_awaited()
    self.assertEqual(files_in(self.user), before)
    self.assertIsNone(self.inventory.get_user(5))
    self.assertIsNotNone(self.inventory.get_user(6))
    with self.assertRaises(HTTPException) as error:
      await web.auth_code(web.AuthCode(init_data="5", code="12345"))
    self.assertEqual(error.exception.status_code, 400)
    self.control.replace_session.assert_not_awaited()
    await web.auth_code(web.AuthCode(init_data="6", code="12345"))
    self.control.replace_session.assert_awaited_once_with(6, "userbot", "ru")

  async def test_inflight_target_auth_finishes_before_deletion_not_after_it(self):
    await self.begin(5)
    signing_in = asyncio.Event()
    release = asyncio.Event()
    delete_requested = asyncio.Event()

    async def sign_in(**kwargs):
      signing_in.set()
      await release.wait()
    self.clients[5].sign_in.side_effect = sign_in

    async def remove():
      delete_requested.set()
      return await web.delete_user(5, "Bearer secret")

    auth_task = asyncio.create_task(web.auth_code(web.AuthCode(init_data="5", code="12345")))
    await signing_in.wait()
    delete_task = asyncio.create_task(remove())
    await delete_requested.wait()
    try:
      # Another user can request a code while target login/deletion is waiting.
      await asyncio.wait_for(self.begin(6), timeout=1)
      with self.assertRaises(HTTPException):
        await web.restart(web.InitDataOnly(init_data="5"))
      self.control.restart.assert_not_awaited()
    finally:
      release.set()
    await auth_task
    await delete_task
    self.assertEqual(self.events, [("session", 5), ("delete", 5)])
    self.assertIsNone(self.inventory.get_user(5))
    self.assertIn(6, self.manager.pending)

  async def test_slow_code_request_for_one_user_does_not_lock_other_users(self):
    # Install mock clients before their corresponding starts.
    await self.begin(5)
    await self.manager.cancel(5)
    entered, release = asyncio.Event(), asyncio.Event()
    async def connect():
      entered.set()
      await release.wait()
    self.clients[5].connect.side_effect = connect
    task = asyncio.create_task(self.begin(5))
    await entered.wait()
    try:
      await asyncio.wait_for(self.begin(6), timeout=1)
    finally:
      release.set()
    await task

  async def test_other_login_completes_while_target_delete_rpc_is_waiting(self):
    await self.begin(5)
    await self.begin(6)
    entered, release = asyncio.Event(), asyncio.Event()
    remove = self.control.delete_user.side_effect
    async def slow_remove(user_id):
      entered.set()
      await release.wait()
      return await remove(user_id)
    self.control.delete_user.side_effect = slow_remove
    task = asyncio.create_task(web.delete_user(5, "Bearer secret"))
    await entered.wait()
    try:
      result = await asyncio.wait_for(
        web.auth_code(web.AuthCode(init_data="6", code="12345")), timeout=1,
      )
      self.assertEqual(result["status"], "session_saved")
      self.assertFalse(task.done())
    finally:
      release.set()
    await task
    self.assertEqual(self.events, [("session", 6), ("delete", 5)])

  async def test_delete_failure_keeps_other_logins_and_allows_target_retry(self):
    await self.begin(5)
    await self.begin(6)
    self.control.delete_user.side_effect = RuntimeError("unavailable")
    with self.assertRaises(HTTPException) as error:
      await web.delete_user(5, "Bearer secret")
    self.assertEqual(error.exception.status_code, 503)
    self.assertIsNotNone(self.inventory.get_user(5))
    self.assertIn(6, self.manager.pending)
    await self.begin(5)
    self.assertIn(5, self.manager.pending)

  async def test_admin_auth_is_required_before_cancelling_login(self):
    await self.begin(5)
    with self.assertRaises(HTTPException) as error:
      await web.delete_user(5, "Bearer wrong")
    self.assertEqual(error.exception.status_code, 401)
    self.assertIn(5, self.manager.pending)
    self.control.delete_user.assert_not_awaited()

  async def test_delete_cleans_abandoned_candidate_after_promotion_timeout(self):
    before = files_in(self.user)
    await self.begin(5)
    self.control.replace_session.side_effect = RuntimeError("timeout")
    with self.assertRaises(HTTPException):
      await web.auth_code(web.AuthCode(init_data="5", code="12345"))
    self.assertNotIn(5, self.manager.pending)
    self.assertTrue((self.user / ".auth/login.session").exists())
    await web.delete_user(5, "Bearer secret")
    self.assertEqual(files_in(self.user), before)


class OrchestratorDeletionTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.inventory = ModuleInventory(Path(self.tmp.name) / "control.sqlite3")
    self.inventory.record(5, ["base"], {"base": "a"})
    self.inventory.record(6, ["base"], {"base": "b"})
    self.client = Mock()
    self.worker = Mock(status="running")
    self.client.containers.get.return_value = self.worker
    patcher = patch.multiple(
      orchestrator, inventory=self.inventory, api_token="secret", docker_client=self.client,
      _user_generations={},
    )
    patcher.start()
    self.addCleanup(patcher.stop)

  async def test_queued_backend_mutations_cannot_recreate_deleted_user(self):
    actions = {
      "start": lambda: orchestrator.start_user(5, "Bearer secret"),
      "session": lambda: orchestrator.save_session(5, orchestrator.SessionRequest(), "Bearer secret"),
      "settings": lambda: orchestrator.apply_settings(5, orchestrator.SettingsRequest(), "Bearer secret"),
      "restart": lambda: orchestrator.restart_user(5, "Bearer secret"),
    }
    for name, action in actions.items():
      with self.subTest(name=name):
        self.inventory.ensure_user(5)
        request = SimpleNamespace(method="POST", url=SimpleNamespace(path=f"/users/5/{name}"))
        async def dispatch(request):
          orchestrator.delete_user(5, "Bearer secret")
          with self.assertRaises(HTTPException) as error:
            # ContextVars are propagated to endpoint worker threads by Starlette/AnyIO.
            await asyncio.to_thread(action)
          self.assertEqual(error.exception.status_code, 409)
          return "done"
        with patch.object(orchestrator, "registered_user_path") as registration, patch.object(
          orchestrator, "load_settings", return_value=SimpleNamespace(api_id=1, api_hash="test"),
        ):
          await orchestrator.capture_user_generation(request, dispatch)
          registration.assert_not_called()
        self.assertIsNone(self.inventory.get_user(5))
        self.assertIsNotNone(self.inventory.get_user(6))
        self.assertIsNone(orchestrator._request_generation.get())
    self.client.containers.get.assert_called_with("ub-user-5")
    with orchestrator.user_operation(5):
      pass  # A new explicit user action remains allowed after deletion.

  async def test_unauthorized_delete_does_not_stop_container(self):
    with self.assertRaises(HTTPException):
      orchestrator.delete_user(5, "Bearer wrong")
    self.client.containers.get.assert_not_called()
    self.assertIsNotNone(self.inventory.get_user(5))


if __name__ == "__main__":
  unittest.main()
