import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode

from app.catalog import list_modules, validate_selection
from app.security import InvalidWebAppData, verify_webapp_init_data


class WebAppDataTests(unittest.TestCase):
  def make_init_data(self, token: str, values: dict) -> str:
    fields = {**values, "auth_date": str(int(time.time()))}
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)

  def test_accepts_valid_signature_and_returns_telegram_user(self):
    token = "test-token"
    data = self.make_init_data(token, {"query_id": "q1", "user": json.dumps({"id": 123})})
    self.assertEqual(verify_webapp_init_data(data, token)["id"], 123)

  def test_rejects_tampered_data(self):
    token = "test-token"
    data = self.make_init_data(token, {"query_id": "q1", "user": json.dumps({"id": 123})})
    with self.assertRaises(InvalidWebAppData):
      verify_webapp_init_data(data + "&query_id=changed", token)


class CatalogTests(unittest.TestCase):
  def make_release(self, root: Path, module_id: str, version: str, init: bool = True) -> None:
    release = root / module_id / version
    release.mkdir(parents=True)
    if init:
      (release / "__init__.py").write_text("", encoding="utf-8")

  def test_catalog_offers_highest_version_and_requires_base(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      self.make_release(root, "base", "1.0.0")
      self.make_release(root, "spaceTW", "1.0.0")
      self.make_release(root, "spaceTW", "1.10.0")
      self.make_release(root, "spaceTW", "1.2.0")

      catalog = list_modules(root)
      self.assertEqual({item["id"] for item in catalog}, {"base", "spaceTW"})
      space = next(item for item in catalog if item["id"] == "spaceTW")
      self.assertEqual(space["version"], "1.10.0")
      self.assertFalse(space["required"])
      self.assertTrue(next(item for item in catalog if item["id"] == "base")["required"])
      self.assertEqual(validate_selection(root, ["spaceTW"]), ["base", "spaceTW"])
      with self.assertRaises(ValueError):
        validate_selection(root, ["unknown"])

  def test_ignores_directories_that_are_not_modules(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      self.make_release(root, "base", "1.0.0")
      self.make_release(root, "no_init", "1.0.0", init=False)
      self.make_release(root, "bad_version", "latest")
      (root / ".git").mkdir()
      (root / "stray.txt").write_text("x", encoding="utf-8")
      self.assertEqual([item["id"] for item in list_modules(root)], ["base"])

  def test_missing_base_is_rejected(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      self.make_release(root, "spaceTW", "1.0.0")
      with self.assertRaises(ValueError):
        validate_selection(root, ["spaceTW"])


if __name__ == "__main__":
  unittest.main()
