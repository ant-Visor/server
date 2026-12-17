from .storage import Database


class ModuleInventory(Database):
  """Module selection, installed revisions and notification markers in SQLite."""

  def users(self) -> dict[str, dict[str, str]]:
    with self.connect() as db:
      users = {}
      for row in db.execute("""
        SELECT u.telegram_id, m.module_id, m.installed_commit
        FROM users u LEFT JOIN user_modules m ON m.user_id=u.telegram_id
        ORDER BY u.telegram_id, m.module_id
      """):
        modules = users.setdefault(str(row["telegram_id"]), {})
        if row["module_id"] is not None:
          modules[row["module_id"]] = row["installed_commit"]
      return users

  def installed(self, user_id: int) -> dict[str, str]:
    with self.connect() as db:
      return dict(db.execute(
        "SELECT module_id, installed_commit FROM user_modules WHERE user_id=? ORDER BY module_id", (user_id,),
      ).fetchall())

  def record(self, user_id: int, selected: list[str], copied: dict[str, str]) -> None:
    with self.connect() as db:
      db.execute("BEGIN IMMEDIATE")
      revisions = dict(db.execute(
        "SELECT module_id, installed_commit FROM user_modules WHERE user_id=?", (user_id,),
      ).fetchall())
      revisions.update(copied)
      missing = set(selected) - revisions.keys()
      if missing:
        raise ValueError(f"Missing installed commits: {', '.join(sorted(missing))}")
      db.execute("INSERT OR IGNORE INTO users (telegram_id, status) VALUES (?, 'stopped')", (user_id,))
      for row in db.execute("SELECT module_id FROM user_modules WHERE user_id=?", (user_id,)).fetchall():
        if row[0] not in selected:
          db.execute("DELETE FROM user_modules WHERE user_id=? AND module_id=?", (user_id, row[0]))
      for name in selected:
        db.execute("""
          INSERT INTO user_modules (user_id, module_id, installed_commit) VALUES (?, ?, ?)
          ON CONFLICT(user_id, module_id) DO UPDATE SET
            installed_commit=excluded.installed_commit,
            notified_commit=CASE WHEN ? THEN NULL ELSE user_modules.notified_commit END
        """, (user_id, name, revisions[name], name in copied))

  def notified(self, user_id: int) -> dict[str, str]:
    with self.connect() as db:
      return dict(db.execute("""
        SELECT module_id, notified_commit FROM user_modules
        WHERE user_id=? AND notified_commit IS NOT NULL
      """, (user_id,)).fetchall())

  def mark_notified(self, user_id: int, revisions: dict[str, str]) -> None:
    with self.connect() as db:
      db.executemany(
        "UPDATE user_modules SET notified_commit=? WHERE user_id=? AND module_id=?",
        [(commit, user_id, name) for name, commit in revisions.items()],
      )
