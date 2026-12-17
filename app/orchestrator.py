import asyncio
import hmac
import json
import logging
import os
import re
import threading
from pathlib import Path

import docker
from docker.errors import NotFound
from docker.types import Mount
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from .catalog import list_modules, validate_selection
from .device_profiles import DEFAULT_DEVICE, DEFAULT_LANGUAGE, device_config
from .module_inventory import ModuleInventory
from .module_notifications import send_update_notifications
from .module_sources import module_revision, snapshot_module
from .user_modules import apply_modules, module_state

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
inventory = ModuleInventory(Path(os.getenv("STATE_DIR", "/srv/ub/state")))

_user_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
_notification_lock = threading.Lock()


class StartRequest(BaseModel):
  modules: list[str]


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
    raise HTTPException(status_code=404, detail="Пользователь ещё не зарегистрирован")
  if str(telegram_id) not in inventory.users():
    raise HTTPException(
      status_code=409,
      detail="Нет записи в инвентаризации модулей. Восстановите state/module-inventory.json или зарегистрируйте тестовый аккаунт заново.",
    )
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
  return {
    name: snapshot_module(catalog_dir / name) for name in selected
    if force or name not in enabled or not (user_path / "modules" / name / "__init__.py").is_file()
  }


def install_modules(telegram_id: int, selected: list[str], sources: dict, force: bool = False) -> None:
  user_path = user_path_for(telegram_id)
  apply_modules(
    catalog_dir, user_path, selected, inventory.installed(telegram_id), sources=sources, force=force,
  )
  fix_permissions(user_path)
  inventory.record(telegram_id, selected, {name: source.commit for name, source in sources.items()})


def prepare_user(telegram_id: int, selected_modules: list[str]) -> None:
  user_path = user_path_for(telegram_id)
  if not is_absolute_host_path(host_users_dir):
    raise ValueError("HOST_USERS_DIR must be an absolute path on the Docker host")

  validated = validate_selection(catalog_dir, selected_modules)
  if not is_registered(user_path):
    raise ValueError("Worker data is missing its configuration or Telegram session")
  (user_path / "modules").mkdir(parents=True, exist_ok=True)

  sources = prepare_module_sources(telegram_id, validated, force=True)
  install_modules(telegram_id, validated, sources, force=True)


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
      "UB_REQUIRED_MODULES": ",".join(modules),
      "UB_READY_FILE": "/tmp/ub-ready",
    },
    mounts=[
      # Parent first, then the nested per-user mounts over skeleton/data and skeleton/modules.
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
  logger.info("Started worker %s for Telegram user %s", worker.name, telegram_id)
  return worker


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


@app.post("/users/{telegram_id}/start")
def start_user(telegram_id: int, request: StartRequest, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  try:
    validated = validate_selection(catalog_dir, request.modules)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc

  with user_lock(telegram_id):
    worker = find_worker(telegram_id)
    if worker is not None:
      worker.reload()
      if worker.status == "running":
        return {"status": "running", "container": worker.name}

    try:
      stop_worker(telegram_id)
      prepare_user(telegram_id, validated)
    except ValueError as exc:
      raise HTTPException(status_code=400, detail=str(exc)) from exc
    worker = launch_worker(telegram_id, validated)
  return {"status": "starting", "container": worker.name}


@app.get("/users/{telegram_id}/status")
def user_status(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  return {**worker_status(telegram_id), "modules": list(inventory.installed(telegram_id))}


@app.get("/users/{telegram_id}/settings")
def get_settings(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  try:
    user_path = user_path_for(telegram_id)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  if not is_registered(user_path):
    return {"registered": False}
  with user_lock(telegram_id):
    return {
      "registered": True,
      "device": current_device(user_path),
      "modules": settings_modules(telegram_id),
      "worker": worker_status(telegram_id),
    }


@app.post("/users/{telegram_id}/settings")
def apply_settings(
  telegram_id: int, request: SettingsRequest, authorization: str | None = Header(default=None)
) -> dict:
  require_token(authorization)
  user_path = registered_user_path(telegram_id)

  with user_lock(telegram_id):
    try:
      enabled = list(inventory.installed(telegram_id))
      desired = [item.id for item in request.modules] if request.modules is not None else enabled
      selected = validate_selection(catalog_dir, desired)
      sources = prepare_module_sources(telegram_id, selected)
      modules_changed = bool(sources) or set(enabled) != set(selected)
      device_changed = False
      profile, language = None, None
      if request.device is not None or request.language is not None:
        current = current_device(user_path)
        profile = request.device or current["profile"]
        language = request.language or current["language"]
        config = json.loads((user_path / "data" / "config.json").read_text(encoding="utf-8"))
        device_changed = config.get("device") != device_config(profile, language)
    except ValueError as exc:
      raise HTTPException(status_code=400, detail=str(exc)) from exc

    changed = modules_changed or device_changed
    if changed:
      stop_worker(telegram_id)
      if device_changed:
        write_device(user_path, profile, language)
      if modules_changed:
        install_modules(telegram_id, selected, sources)
      else:
        fix_permissions(user_path)
      launch_worker(telegram_id, selected)
    return {"changed": changed, "modules": selected, "worker": worker_status(telegram_id)}


@app.post("/users/{telegram_id}/restart")
def restart_user(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  require_token(authorization)
  registered_user_path(telegram_id)

  with user_lock(telegram_id):
    try:
      selected = validate_selection(catalog_dir, list(inventory.installed(telegram_id)))
      sources = prepare_module_sources(telegram_id, selected, force=True)
    except ValueError as exc:
      raise HTTPException(status_code=400, detail=str(exc)) from exc
    stop_worker(telegram_id)
    install_modules(telegram_id, selected, sources, force=True)
    launch_worker(telegram_id, selected)
    return worker_status(telegram_id)
