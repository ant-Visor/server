import asyncio
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path


class Database:
  """Shared SQLite schema for web, orchestrator and the maintenance CLI."""

  def __init__(self, database: Path):
    self.database = database
    self._initialized = False
    self._schema_lock = threading.Lock()

  def initialize(self) -> None:
    with self._schema_lock:
      if self._initialized:
        return
      self.database.parent.mkdir(parents=True, exist_ok=True)
      db = sqlite3.connect(self.database, timeout=30)
      try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        with db:
          db.execute("BEGIN IMMEDIATE")
          db.execute("""
            CREATE TABLE IF NOT EXISTS users (
              telegram_id INTEGER PRIMARY KEY,
              status TEXT NOT NULL,
              error TEXT,
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
          """)
          columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
          if "modules_json" in columns:
            db.execute("ALTER TABLE users DROP COLUMN modules_json")
          db.execute("""
            CREATE TABLE IF NOT EXISTS user_modules (
              user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
              module_id TEXT NOT NULL,
              installed_commit TEXT NOT NULL,
              notified_commit TEXT,
              PRIMARY KEY (user_id, module_id)
            )
          """)
      finally:
        db.close()
      self._initialized = True

  @contextmanager
  def connect(self):
    self.initialize()
    db = sqlite3.connect(self.database, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
      with db:
        yield db
    finally:
      db.close()

  def ensure_user(self, user_id: int) -> None:
    with self.connect() as db:
      db.execute("INSERT OR IGNORE INTO users (telegram_id, status) VALUES (?, 'stopped')", (user_id,))

  def set_user(self, user_id: int, status: str, error: str | None = None) -> None:
    with self.connect() as db:
      db.execute("""
        INSERT INTO users (telegram_id, status, error) VALUES (?, ?, ?)
        ON CONFLICT(telegram_id) DO UPDATE SET
          status=excluded.status, error=excluded.error, updated_at=CURRENT_TIMESTAMP
      """, (user_id, status, error))

  def get_user(self, user_id: int) -> dict | None:
    with self.connect() as db:
      row = db.execute("SELECT * FROM users WHERE telegram_id=?", (user_id,)).fetchone()
      if row is None:
        return None
      modules = [item[0] for item in db.execute(
        "SELECT module_id FROM user_modules WHERE user_id=? ORDER BY module_id", (user_id,),
      )]
      return {**dict(row), "modules": modules}

  def delete_user(self, user_id: int) -> None:
    with self.connect() as db:
      db.execute("BEGIN IMMEDIATE")
      db.execute("DELETE FROM user_modules WHERE user_id=?", (user_id,))
      db.execute("DELETE FROM users WHERE telegram_id=?", (user_id,))


class UserStore:
  def __init__(self, database: Path):
    self.db = Database(database)

  async def initialize(self) -> None:
    await asyncio.to_thread(self.db.initialize)

  async def set(self, telegram_id: int, status: str, error: str | None = None) -> None:
    await asyncio.to_thread(self.db.set_user, telegram_id, status, error)

  async def get(self, telegram_id: int) -> dict | None:
    return await asyncio.to_thread(self.db.get_user, telegram_id)
