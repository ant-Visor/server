import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import UnauthorizedError

from .device_profiles import CLIENT_KEYS


class SessionRequiredError(ValueError):
  pass


async def verify_session(user_path: Path, user_id: int) -> None:
  """Check the saved session without sending codes or starting interactive login."""
  data = user_path / "data"
  client = None
  try:
    config = json.loads((data / "config.json").read_text(encoding="utf-8"))
    api_id, api_hash = int(config["api_id"]), config["api_hash"]
    device = config.get("device", {})
    options = {key: device[key] for key in CLIENT_KEYS if isinstance(device, dict) and device.get(key)}
    client = TelegramClient(str(data / "session"), api_id, api_hash, connection_retries=1, **options)
    await client.connect()
    if not await client.is_user_authorized():
      raise SessionRequiredError("Сессия недействительна. Откройте «Мой userbot» и создайте новую.")
    me = await client.get_me()
    if me is None or me.id != user_id:
      raise SessionRequiredError("Сессия принадлежит другому аккаунту. Пройдите регистрацию заново.")
  except (UnauthorizedError, sqlite3.DatabaseError, KeyError, ValueError) as exc:
    if isinstance(exc, SessionRequiredError):
      raise
    raise SessionRequiredError("Сохранённая сессия или её настройки недействительны. Откройте «Мой userbot».") from exc
  finally:
    if client is not None:
      await client.disconnect()


def replace_session(user_path: Path, candidate: Path, config: dict) -> None:
  """Called only after authorization succeeds and the worker is stopped."""
  data = user_path / "data"
  data.mkdir(parents=True, exist_ok=True)
  session = data / "session.session"
  config_path = data / "config.json"
  with tempfile.TemporaryDirectory(prefix=".session-swap-", dir=user_path) as temporary:
    backup = Path(temporary)
    new_config = backup / "new-config.json"
    new_config.write_text(json.dumps(config, indent=2), encoding="utf-8")
    old_files = [session, *(data / f"session.session{suffix}" for suffix in ("-journal", "-wal", "-shm")), config_path]
    moved = []
    installed = []
    copy_started = False
    try:
      for path in old_files:
        if path.exists():
          os.replace(path, backup / path.name)
          moved.append(path)
      # Copy the candidate so a failed promotion can be retried.
      copy_started = True
      shutil.copyfile(candidate, session)
      installed.append(session)
      os.replace(new_config, config_path)
      installed.append(config_path)
      session.chmod(0o600)
      config_path.chmod(0o600)
    except Exception:
      for path in installed:
        path.unlink(missing_ok=True)
      # copyfile may have left a partial new session.
      if copy_started:
        session.unlink(missing_ok=True)
      for path in moved:
        os.replace(backup / path.name, path)
      raise
