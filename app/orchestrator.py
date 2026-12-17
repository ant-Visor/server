import asyncio
import hmac
import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import docker
from docker.errors import NotFound
from docker.types import Mount
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel

from .catalog import list_modules, validate_selection
from .delete_user import delete_user as remove_user
from .device_profiles import DEFAULT_DEVICE, DEFAULT_LANGUAGE, device_config
from .module_inventory import ModuleInventory
from .module_notifications import send_update_notifications
from .module_sources import module_revision, snapshot_module
from .session_files import SessionRequiredError, replace_session, verify_session
from .settings import load_settings
from .user_modules import apply_modules, module_state, saved_modules

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ub.orchestrator")

app = FastAPI(title="UB worker orchestrator", docs_url=None, redoc_url=None)
users_dir = Path(os.getenv("USERS_DIR", "/srv/ub/users"))
catalog_dir = Path(os.getenv("CATALOG_DIR", "/opt/ub-module-catalog"))
host_users_dir = os.getenv("HOST_USERS_DIR", "").rstrip("/\\")
host_skeleton_dir = os.getenv("HOST_SKELETON_DIR", "").rstrip("/\\")
image_name = os.getenv("WORKER_IMAGE", "ub-worker:local")
api_token = os.getenv("ORCHESTRATOR_TOKEN", "")
docker_client = docker.from_env()
inventory = ModuleInventory(load_settings().control_db)

_user_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
_notification_lock = threading.Lock()
_user_generations: dict[int, int] = {}
_request_generation: ContextVar[tuple[int, int] | None] = ContextVar("user_request_generation", default=None)


@app.middleware("http")
async def capture_user_generation(request: Request, call_next):
  """Stamp mutations before body parsing/thread-pool queues, not after a deletion."""
  match = re.fullmatch(r"/users/([1-9][0-9]*)/(session|start|settings|restart)", request.url.path)
  value = None
  if request.method == "POST" and match:
    user_id = int(match[1])
    value = (user_id, _user_generations.get(user_id, 0))
  token = _request_generation.set(value)
  try:
    return await call_next(request)
  finally:
    _request_generation.reset(token)


class SessionRequest(BaseModel):
  device: str = DEFAULT_DEVICE
  language: str = DEFAULT_LANGUAGE


class ModuleChoice(BaseModel):
  id: str


class SettingsRequest(BaseModel):
  device: str | None = None
  language: str | None = None
  modules: list[ModuleChoice] | None = None


class NotifyRequest(BaseModel):
  modules: list[str] | None = None


def require_token(authorization: str | None) -> None:
  supplied = authorization.removeprefix("Bearer ") if authorization else ""
  if not api_token or not hmac.compare_digest(supplied, api_token):
    raise HTTPException(status_code=401, detail="Unauthorized")


def is_absolute_host_path(path: str) -> bool:
  return bool(path) and (Path(path).is_absolute() or bool(re.match(r"^[A-Za-z]:[/\\]", path)))


def user_path_for(telegram_id: int) -> Path:
  user_id = str(telegram_id)
  if not re.fullmatch(r"[1-9][0-9]{0,19}", user_id):
    raise ValueError("Invalid Telegram user ID")
  return users_dir / user_id


def registered_user_path(telegram_id: int) -> Path:
  try:
    user_path = user_path_for(telegram_id)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  if not is_registered(user_path):
    raise HTTPException(status_code=404, detail="Сохранённой сессии нет. Откройте «Мой userbot» и создайте сессию.")
  inventory.ensure_user(telegram_id)
  return user_path


def is_registered(user_path: Path) -> bool:
  return all((user_path / "data" / filename).is_file() for filename in ("config.json", "session.session"))


def fix_permissions(user_path: Path) -> None:
  for path in (user_path, *user_path.rglob("*")):
    try:
      path.chmod(0o700 if path.is_dir() else 0o600)
      os.chown(path, 10001, 10001)
    except OSError as exc:
      raise RuntimeError(f"Не удалось выставить права: {path.name}") from exc


def prepare_module_sources(telegram_id: int, selected: list[str], force: bool = False) -> dict:
  user_path = user_path_for(telegram_id)
  enabled = inventory.installed(telegram_id)
  available = {module["id"] for module in list_modules(catalog_dir)}
  return {
    name: snapshot_module(catalog_dir / name) for name in selected
    if name in available and (
      force or name not in enabled or not (user_path / "modules" / name / "__init__.py").is_file()
    )
  }


def install_modules(telegram_id: int, selected: list[str], sources: dict, force: bool = False) -> None:
  user_path = user_path_for(telegram_id)
  installed = inventory.installed(telegram_id)
  apply_modules(
    catalog_dir, user_path, selected, installed, sources=sources, force=force,
  )
  fix_permissions(user_path)
  revisions = {name: "restored" for name in selected if name not in installed}
  revisions.update({name: source.commit for name, source in sources.items()})
  inventory.record(telegram_id, selected, revisions)


def restore_modules(telegram_id: int) -> list[str]:
  """Recover selection from disk without replacing saved module code or data."""
  user_path = user_path_for(telegram_id)
  (user_path / "modules").mkdir(parents=True, exist_ok=True)
  selected = saved_modules(user_path)
  sources = {}
  if "base" not in selected:
    selected.insert(0, "base")
    sources["base"] = snapshot_module(catalog_dir / "base")
  apply_modules(catalog_dir, user_path, selected, [], sources=sources)
  fix_permissions(user_path)
  installed = inventory.installed(telegram_id)
  revisions = {name: "restored" for name in selected if name not in installed}
  revisions.update({name: source.commit for name, source in sources.items()})
  inventory.record(telegram_id, selected, revisions)
  return selected


def check_saved_session(telegram_id: int) -> None:
  user_path = user_path_for(telegram_id)
  try:
    asyncio.run(asyncio.wait_for(verify_session(user_path, telegram_id), timeout=45))
  except SessionRequiredError as exc:
    inventory.set_user(telegram_id, "session_invalid", str(exc))
    raise HTTPException(status_code=409, detail=str(exc)) from exc
  except Exception as exc:
    inventory.set_user(telegram_id, "error", "Не удалось проверить соединение с Telegram")
    raise HTTPException(status_code=503, detail="Не удалось подключиться к Telegram. Попробуйте позже.") from exc
  finally:
    fix_permissions(user_path)


def find_worker(telegram_id: int):
  name = f"ub-user-{telegram_id}"
  try:
    return docker_client.containers.get(name)
  except NotFound:
    return None


def stop_worker(telegram_id: int) -> None:
  worker = find_worker(telegram_id)
  if worker is not None:
    worker.reload()
    if worker.status not in ("exited", "created", "dead"):
      worker.stop(timeout=15)
      worker.reload()
      if worker.status not in ("exited", "dead"):
        raise RuntimeError("Не удалось остановить userbot; файлы модулей не изменены")


def launch_worker(telegram_id: int, modules: list[str]):
  """Create the worker container for a prepared user, replacing any existing one."""
  if not is_absolute_host_path(host_skeleton_dir):
    raise HTTPException(status_code=500, detail="HOST_SKELETON_DIR must be an absolute path on the Docker host")
  if not is_absolute_host_path(host_users_dir):
    raise HTTPException(status_code=500, detail="HOST_USERS_DIR must be an absolute path on the Docker host")

  old = find_worker(telegram_id)
  if old is not None:
    old.remove(force=True)

  host_user_dir = Path(host_users_dir) / str(telegram_id)
  worker = docker_client.containers.run(
    image=image_name,
    name=f"ub-user-{telegram_id}",
    command=["python", "-m", "skeleton"],
    detach=True,
    user="10001:10001",
    environment={
      "PYTHONUNBUFFERED": "1",
      "PYTHONDONTWRITEBYTECODE": "1",
      "UB_NONINTERACTIVE": "1",
      "UB_REQUIRED_MODULES": "base",
      "UB_READY_FILE": "/tmp/ub-ready",
    },
    mounts=[
      Mount(target="/app/skeleton", source=host_skeleton_dir, type="bind", read_only=True),
      Mount(target="/app/skeleton/data", source=str(host_user_dir / "data"), type="bind"),
      Mount(target="/app/skeleton/modules", source=str(host_user_dir / "modules"), type="bind"),
    ],
    labels={"ub.managed": "true", "ub.telegram_id": str(telegram_id)},
    restart_policy={"Name": "unless-stopped"},
    mem_limit="512m",
    nano_cpus=500_000_000,
    pids_limit=128,
    read_only=True,
    tmpfs={"/tmp": "rw,noexec,nosuid,size=32m"},
    cap_drop=["ALL"],
    security_opt=["no-new-privileges:true"],
  )
  inventory.set_user(telegram_id, "starting")
  logger.info("Started worker %s for Telegram user %s", worker.name, telegram_id)
  return worker


def start_prepared_worker(telegram_id: int, modules: list[str], create: bool = True):
  worker = find_worker(telegram_id)
  if worker is None and not create:
    raise HTTPException(status_code=409, detail="Контейнера нет. Откройте «Мой userbot» и запустите его.")
  if worker is not None:
    worker.reload()
    mounts = worker.attrs.get("Mounts", [])
    whole_folder = any(
      mount.get("Destination") == "/app/skeleton/modules" and mount.get("Type") == "bind"
      for mount in mounts
    )
    nested = any(mount.get("Destination", "").startswith("/app/skeleton/modules/") for mount in mounts)
    if whole_folder and not nested:
      worker.start()
      inventory.set_user(telegram_id, "starting")
      return worker
    # One-time migration of existing containers with per-module mounts.
  return launch_worker(telegram_id, modules)


def worker_status(telegram_id: int) -> dict:
  worker = find_worker(telegram_id)
  if worker is None:
    return {"status": "not_started"}
  worker.reload()
  health = worker.attrs.get("State", {}).get("Health", {}).get("Status")
  return {"status": worker.status, "health": health, "container": worker.name}


def current_device(user_path: Path) -> dict:
  try:
    device = json.loads((user_path / "data" / "config.json").read_text(encoding="utf-8")).get("device")
  except (OSError, json.JSONDecodeError):
    device = None
  device = device if isinstance(device, dict) else {}
  return {
    "profile": device.get("profile") or DEFAULT_DEVICE,
    "language": device.get("language") or DEFAULT_LANGUAGE,
  }


def write_device(user_path: Path, device: str, language: str) -> bool:
  new_device = device_config(device, language)
  config_path = user_path / "data" / "config.json"
  config = json.loads(config_path.read_text(encoding="utf-8"))
  if config.get("device") == new_device:
    return False
  config["device"] = new_device
  config_tmp = config_path.with_name(".config.json.tmp")
  config_tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
  os.replace(config_tmp, config_path)
  return True


def user_lock(telegram_id: int) -> threading.Lock:
  with _locks_guard:
    return _user_locks.setdefault(telegram_id, threading.Lock())


@contextmanager
def user_operation(telegram_id: int):
  with user_lock(telegram_id):
    expected = _request_generation.get()
    if expected is not None and expected != (telegram_id, _user_generations.get(telegram_id, 0)):
      raise HTTPException(status_code=409, detail="Действие отменено удалением пользователя.")
    yield


def settings_modules(telegram_id: int) -> list[dict]:
  installed = inventory.installed(telegram_id)
  modules = module_state(catalog_dir, installed)
  for module in modules:
    name = module["id"]
    try:
      revision = module_revision(catalog_dir / name)
      module.update(available=revision["commit"], message=revision["message"])
    except ValueError:
      module.update(available=None, message="", source_error=True)
    module["installed"] = installed.get(name)
    module["update_available"] = bool(
      module["enabled"] and module["installed"] and module["available"]
      and module["installed"] != module["available"]
    )
  return modules


@app.get("/health")
def health() -> dict:
  return {"status": "ok", "worker_image": image_name}


@app.post("/modules/notify")
def notify_modules(request: NotifyRequest, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  with _notification_lock:
    catalog = {module["id"] for module in list_modules(catalog_dir)}
    selected = catalog if request.modules is None else set(request.modules)
    unknown = selected - catalog
    if unknown:
      raise HTTPException(status_code=400, detail=f"Unknown module(s): {', '.join(sorted(unknown))}")
    available, errors = {}, []
    for name in sorted(selected):
      try:
        available[name] = module_revision(catalog_dir / name)
      except ValueError:
        errors.append(name)
    try:
      result = asyncio.run(send_update_notifications(
        os.getenv("BOT_TOKEN", ""), os.getenv("WEBAPP_URL", ""), inventory, available,
        user_lock,
      ))
    except ValueError as exc:
      raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "source_errors": errors}


@app.post("/users/{telegram_id}/session")
def save_session(telegram_id: int, request: SessionRequest, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  try:
    user_path = user_path_for(telegram_id)
    device = device_config(request.device, request.language)
    settings = load_settings()
    if not settings.api_id or not settings.api_hash:
      raise ValueError("Telegram API credentials are not configured")
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  with user_operation(telegram_id):
    candidate = user_path / ".auth" / "login.session"
    if not candidate.is_file():
      raise HTTPException(status_code=400, detail="Новая сессия не найдена")
    config_path = user_path / "data" / "config.json"
    try:
      config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
      config = {}
    if not isinstance(config, dict):
      config = {}
    config.update(api_id=settings.api_id, api_hash=settings.api_hash, device=device)
    stop_worker(telegram_id)
    replace_session(user_path, candidate, config)
    fix_permissions(user_path)
    inventory.set_user(telegram_id, "stopped")
    try:
      selected = restore_modules(telegram_id)
      start_prepared_worker(telegram_id, selected)
    except Exception:
      logger.exception("Session saved but worker start failed for %s", telegram_id)
      inventory.set_user(telegram_id, "error", "Сессия сохранена, но userbot не удалось запустить")
      return {"status": "session_saved", "startup_error": True}
    return {"status": "session_saved", "worker": worker_status(telegram_id)}


@app.post("/users/{telegram_id}/start")
def start_user(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  with user_operation(telegram_id):
    status = worker_status(telegram_id)
    if status["status"] in ("running", "restarting", "paused"):
      return status  # Do not open the active worker's SQLite session a second time.
    registered_user_path(telegram_id)
    check_saved_session(telegram_id)
    try:
      selected = restore_modules(telegram_id)
    except ValueError as exc:
      raise HTTPException(status_code=400, detail=str(exc)) from exc
    start_prepared_worker(telegram_id, selected)
    return worker_status(telegram_id)


@app.delete("/users/{telegram_id}")
def delete_user(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  if telegram_id <= 0 or telegram_id > 2**63 - 1:
    raise HTTPException(status_code=400, detail="Invalid Telegram user ID")
  with user_lock(telegram_id):
    _user_generations[telegram_id] = _user_generations.get(telegram_id, 0) + 1
    remove_user(telegram_id, inventory, docker_client)
    return {"status": "deleted", "telegram_id": telegram_id}


@app.get("/users/{telegram_id}/status")
def user_status(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  user_path = user_path_for(telegram_id)
  account = inventory.get_user(telegram_id) or {}
  return {
    **worker_status(telegram_id), "modules": saved_modules(user_path),
    "session_available": is_registered(user_path),
    "needs_registration": account.get("status") == "session_invalid",
  }


@app.get("/users/{telegram_id}/settings")
def get_settings(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  try:
    user_path = user_path_for(telegram_id)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  if not is_registered(user_path):
    return {"registered": False, "session_available": False}
  with user_lock(telegram_id):
    account = inventory.get_user(telegram_id) or {}
    return {
      "registered": True,
      "session_available": True,
      "needs_registration": account.get("status") == "session_invalid",
      "device": current_device(user_path),
      "modules": settings_modules(telegram_id),
      "worker": worker_status(telegram_id),
    }


@app.post("/users/{telegram_id}/settings")
def apply_settings(
  telegram_id: int, request: SettingsRequest, authorization: str | None = Header(default=None)
) -> dict:
  require_token(authorization)

  with user_operation(telegram_id):
    if find_worker(telegram_id) is None:
      raise HTTPException(status_code=409, detail="Контейнера нет. Откройте «Мой userbot» и запустите его.")
    user_path = registered_user_path(telegram_id)
    try:
      enabled = saved_modules(user_path)
      desired = [item.id for item in request.modules] if request.modules is not None else enabled
      selected = validate_selection(catalog_dir, desired, enabled)
      sources = prepare_module_sources(telegram_id, selected, force=True)
      profile, language = None, None
      if request.device is not None or request.language is not None:
        current = current_device(user_path)
        profile = request.device or current["profile"]
        language = request.language or current["language"]
        device_config(profile, language)
    except ValueError as exc:
      raise HTTPException(status_code=400, detail=str(exc)) from exc

    stop_worker(telegram_id)
    if profile is not None:
      write_device(user_path, profile, language)
    check_saved_session(telegram_id)
    install_modules(telegram_id, selected, sources, force=True)
    start_prepared_worker(telegram_id, selected, create=False)
    return {"changed": True, "modules": selected, "worker": worker_status(telegram_id)}


@app.post("/users/{telegram_id}/restart")
def restart_user(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  return apply_settings(telegram_id, SettingsRequest(), authorization)["worker"]
