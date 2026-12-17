import hmac
import logging
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .auth import AuthManager
from .catalog import list_modules
from .device_profiles import DEFAULT_DEVICE, DEFAULT_LANGUAGE, device_catalog
from .orchestrator_client import OrchestratorClient
from .security import InvalidWebAppData, verify_webapp_init_data
from .settings import load_settings
from .storage import UserStore
from .user_operations import UserOperations

logger = logging.getLogger(__name__)
settings = load_settings()
store = UserStore(settings.control_db)
orchestrator = OrchestratorClient(settings.orchestrator_url, settings.orchestrator_token)
auth_manager = AuthManager(settings, orchestrator)
user_operations = UserOperations()
app = FastAPI(title="UB userbot", docs_url=None, redoc_url=None)
web_root = Path(__file__).parent / "webapp"


class AuthStart(BaseModel):
  init_data: str
  phone: str
  device: str = DEFAULT_DEVICE
  language: str = DEFAULT_LANGUAGE


class ModuleChoice(BaseModel):
  id: str


class SettingsApply(BaseModel):
  init_data: str
  device: str | None = None
  language: str | None = None
  modules: list[ModuleChoice] | None = None


class InitDataOnly(BaseModel):
  init_data: str


class AuthCode(BaseModel):
  init_data: str
  code: str


class AuthPassword(BaseModel):
  init_data: str
  password: str


def _telegram_user(init_data: str) -> int:
  if not settings.bot_token:
    raise HTTPException(status_code=503, detail="Bot is not configured")
  try:
    user = verify_webapp_init_data(init_data, settings.bot_token)
  except InvalidWebAppData as exc:
    raise HTTPException(status_code=401, detail=str(exc)) from exc
  return user["id"]


@app.on_event("startup")
async def startup() -> None:
  await store.initialize()


@app.get("/health")
async def health() -> dict:
  return {"status": "ok"}


@app.get("/")
async def index() -> FileResponse:
  return FileResponse(web_root / "index.html")


@app.get("/api/modules")
async def modules(init_data: Annotated[str, Header(alias="X-Telegram-Init-Data")]) -> list[dict]:
  _telegram_user(init_data)
  return list_modules(settings.catalog_dir)


@app.get("/api/devices")
async def devices(init_data: Annotated[str, Header(alias="X-Telegram-Init-Data")]) -> dict:
  _telegram_user(init_data)
  return device_catalog()


@app.post("/api/auth/start")
async def auth_start(request: AuthStart) -> dict:
  telegram_id = _telegram_user(request.init_data)
  try:
    async with user_operations.operation(telegram_id):
      return await auth_manager.start(telegram_id, request.phone, request.device, request.language)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  except RuntimeError as exc:
    raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/auth/code")
async def auth_code(request: AuthCode) -> dict:
  telegram_id = _telegram_user(request.init_data)
  try:
    async with user_operations.operation(telegram_id):
      return await auth_manager.submit_code(telegram_id, request.code)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  except RuntimeError as exc:
    raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/auth/password")
async def auth_password(request: AuthPassword) -> dict:
  telegram_id = _telegram_user(request.init_data)
  try:
    async with user_operations.operation(telegram_id):
      return await auth_manager.submit_password(telegram_id, request.password)
  except ValueError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  except RuntimeError as exc:
    raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/status")
async def status(init_data: Annotated[str, Header(alias="X-Telegram-Init-Data")]) -> dict:
  telegram_id = _telegram_user(init_data)
  record = await store.get(telegram_id)
  try:
    worker = await orchestrator.user_status(telegram_id)
  except Exception:
    logger.exception("Could not fetch worker status for %s", telegram_id)
    raise HTTPException(status_code=503, detail="Не удалось получить состояние контейнера")
  return {
    **(record or {"status": "not_registered"}),
    "modules": worker.get("modules", []), "worker": worker,
    "session_available": worker.get("session_available", False),
    "needs_registration": worker.get("needs_registration", False),
  }


@app.post("/api/start")
async def start_user(request: InitDataOnly) -> dict:
  telegram_id = _telegram_user(request.init_data)
  try:
    async with user_operations.operation(telegram_id):
      return await orchestrator.start_user(telegram_id)
  except RuntimeError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/settings")
async def get_settings(init_data: Annotated[str, Header(alias="X-Telegram-Init-Data")]) -> dict:
  telegram_id = _telegram_user(init_data)
  try:
    return await orchestrator.get_settings(telegram_id)
  except Exception:
    logger.exception("Could not fetch settings for %s", telegram_id)
    raise HTTPException(status_code=503, detail="Настройки временно недоступны")


@app.post("/api/settings")
async def apply_settings(request: SettingsApply) -> dict:
  telegram_id = _telegram_user(request.init_data)
  payload = {key: value for key, value in (("device", request.device), ("language", request.language)) if value is not None}
  if request.modules is not None:
    payload["modules"] = [{"id": item.id} for item in request.modules]
  try:
    async with user_operations.operation(telegram_id):
      result = await orchestrator.apply_settings(telegram_id, payload)
  except RuntimeError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc
  return result


@app.post("/api/restart")
async def restart(request: InitDataOnly) -> dict:
  telegram_id = _telegram_user(request.init_data)
  try:
    async with user_operations.operation(telegram_id):
      return await orchestrator.restart(telegram_id)
  except RuntimeError as exc:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/internal/users/{telegram_id}")
async def delete_user(telegram_id: int, authorization: str | None = Header(default=None)) -> dict:
  supplied = authorization.removeprefix("Bearer ") if authorization else ""
  if not settings.orchestrator_token or not hmac.compare_digest(supplied, settings.orchestrator_token):
    raise HTTPException(status_code=401, detail="Unauthorized")
  if telegram_id <= 0 or telegram_id > 2**63 - 1:
    raise HTTPException(status_code=400, detail="Invalid Telegram user ID")
  async with user_operations.deletion(telegram_id):
    await auth_manager.cancel(telegram_id)
    try:
      return await orchestrator.delete_user(telegram_id)
    except RuntimeError as exc:
      raise HTTPException(status_code=503, detail=str(exc)) from exc
