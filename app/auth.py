import asyncio
import logging
import shutil
import time
from dataclasses import dataclass

from telethon import TelegramClient
from telethon.errors import (
  FloodWaitError,
  PasswordHashInvalidError,
  PhoneCodeExpiredError,
  PhoneCodeInvalidError,
  SessionPasswordNeededError,
)

from .device_profiles import DEFAULT_DEVICE, DEFAULT_LANGUAGE, device_client_options, device_config
from .orchestrator_client import OrchestratorClient
from .settings import Settings

logger = logging.getLogger(__name__)


@dataclass
class PendingLogin:
  client: TelegramClient
  phone: str
  phone_code_hash: str
  device: dict
  expires_at: float
  needs_password: bool = False


class AuthManager:
  def __init__(self, settings: Settings, orchestrator: OrchestratorClient):
    self.settings = settings
    self.orchestrator = orchestrator
    self.pending: dict[int, PendingLogin] = {}
    self._locks: dict[int, asyncio.Lock] = {}

  def user_lock(self, telegram_id: int) -> asyncio.Lock:
    return self._locks.setdefault(telegram_id, asyncio.Lock())

  async def start(
    self, telegram_id: int, phone: str,
    device: str = DEFAULT_DEVICE, language: str = DEFAULT_LANGUAGE,
  ) -> dict:
    if not self.settings.api_id or not self.settings.api_hash:
      raise RuntimeError("Server TELEGRAM_API_ID and TELEGRAM_API_HASH are not configured")
    phone = phone.strip().removeprefix("+")
    if not phone.isascii() or not phone.isdecimal() or not 8 <= len(phone) <= 15:
      raise ValueError("Введите номер с кодом страны, например 380501234567 или +380501234567")
    device_options = device_client_options(device, language)

    await self._expire_pending()
    async with self.user_lock(telegram_id):
      pending = self.pending.get(telegram_id)
      if pending is not None and pending.expires_at <= time.monotonic():
        await self._discard(telegram_id)
      if telegram_id in self.pending:
        remaining = int(self.pending[telegram_id].expires_at - time.monotonic()) + 1
        raise ValueError(f"Код уже запрошен. Введите его или повторите запрос через {remaining} сек.")

      user_dir = self.settings.users_dir / str(telegram_id)
      auth_dir = user_dir / ".auth"
      auth_dir.mkdir(parents=True, exist_ok=True)
      for old_file in auth_dir.glob("login.session*"):
        old_file.unlink(missing_ok=True)
      client = TelegramClient(
        str(auth_dir / "login"), self.settings.api_id, self.settings.api_hash,
        connection_retries=3, **device_options,
      )
      try:
        await client.connect()
        sent_code = await client.send_code_request(phone)
      except FloodWaitError as exc:
        await client.disconnect()
        raise ValueError(f"Telegram просит подождать {exc.seconds} секунд перед повтором") from exc
      except Exception:
        await client.disconnect()
        logger.exception("Failed to request Telegram login code for user %s", telegram_id)
        raise RuntimeError("Не удалось запросить код Telegram. Проверьте номер и попробуйте позже")

      self.pending[telegram_id] = PendingLogin(
        client=client,
        phone=phone,
        phone_code_hash=sent_code.phone_code_hash,
        device=device_config(device, language),
        expires_at=time.monotonic() + 600,
      )
    delivery = type(sent_code.type).__name__
    logging.getLogger("uvicorn.error.ub.auth").info(
      "Telegram accepted login code request; device=%s lang=%s delivery=%s", device, language, delivery
    )
    hints = {
      "SentCodeTypeApp": "Проверьте служебный чат Telegram в приложении, где этот аккаунт уже открыт.",
      "SentCodeTypeSms": "Проверьте SMS на указанном номере.",
      "SentCodeTypeEmailCode": "Проверьте почту, привязанную к Telegram.",
      "SentCodeTypeCall": "Ожидайте звонок на указанный номер.",
    }
    return {
      "status": "code_sent",
      "message": hints.get(delivery, "Telegram принял запрос. Проверьте подсказки в приложении Telegram."),
    }

  async def submit_code(self, telegram_id: int, code: str) -> dict:
    async with self.user_lock(telegram_id):
      return await self._submit_code(telegram_id, code)

  async def _submit_code(self, telegram_id: int, code: str) -> dict:
    pending = self.pending.get(telegram_id)
    if pending is None or pending.expires_at <= time.monotonic():
      await self._discard(telegram_id)
      raise ValueError("Срок действия запроса истёк. Начните авторизацию заново")
    try:
      await pending.client.sign_in(
        phone=pending.phone,
        code=code.strip().replace(" ", ""),
        phone_code_hash=pending.phone_code_hash,
      )
    except SessionPasswordNeededError:
      pending.needs_password = True
      return {"status": "password_required", "message": "Введите пароль двухэтапной проверки Telegram"}
    except PhoneCodeInvalidError as exc:
      raise ValueError("Код неверный. Проверьте его и попробуйте ещё раз") from exc
    except PhoneCodeExpiredError as exc:
      await self._discard(telegram_id)
      raise ValueError("Код истёк. Начните авторизацию заново") from exc
    except Exception:
      logger.exception("Telegram code verification failed for user %s", telegram_id)
      raise ValueError("Telegram не принял код. Проверьте код и попробуйте ещё раз")
    return await self._finish(telegram_id, pending)

  async def submit_password(self, telegram_id: int, password: str) -> dict:
    async with self.user_lock(telegram_id):
      return await self._submit_password(telegram_id, password)

  async def _submit_password(self, telegram_id: int, password: str) -> dict:
    pending = self.pending.get(telegram_id)
    if pending is None or not pending.needs_password or pending.expires_at <= time.monotonic():
      await self._discard(telegram_id)
      raise ValueError("Сессия авторизации истекла. Начните заново")
    try:
      await pending.client.sign_in(password=password)
    except PasswordHashInvalidError as exc:
      raise ValueError("Пароль двухэтапной проверки неверный") from exc
    except Exception:
      logger.exception("Telegram 2FA verification failed for user %s", telegram_id)
      raise ValueError("Telegram не принял пароль двухэтапной проверки")
    return await self._finish(telegram_id, pending)

  async def _finish(self, telegram_id: int, pending: PendingLogin) -> dict:
    user = await pending.client.get_me()
    if user.id != telegram_id:
      await pending.client.disconnect()
      self.pending.pop(telegram_id, None)
      shutil.rmtree(self.settings.users_dir / str(telegram_id) / ".auth", ignore_errors=True)
      raise ValueError("В Mini App и на экране входа должен быть один и тот же Telegram-аккаунт")
    await pending.client.disconnect()

    user_dir = self.settings.users_dir / str(telegram_id)
    auth_session = user_dir / ".auth" / "login.session"
    if not auth_session.is_file():
      self.pending.pop(telegram_id, None)
      raise RuntimeError("Telegram authorization succeeded but the session file was not created")
    try:
      result = await self.orchestrator.replace_session(
        telegram_id, pending.device["profile"], pending.device["language"],
      )
    except Exception as exc:
      logger.exception("Could not save session for user %s", telegram_id)
      raise RuntimeError(
        "Не удалось подтвердить сохранение сессии и запуск. Обновите состояние в «Мой userbot» "
        "и попробуйте запуск с сохранённой сессией."
      ) from exc
    finally:
      self.pending.pop(telegram_id, None)
    shutil.rmtree(user_dir / ".auth", ignore_errors=True)
    return {
      "status": "session_saved",
      "startup_error": result.get("startup_error", False),
      "message": (
        "Сессия сохранена, но userbot не удалось запустить. Попробуйте запуск с сохранённой сессией"
        if result.get("startup_error")
        else "Сессия сохранена, userbot запускается. Модули можно выбрать в настройках"
      ),
      "telegram_user": user.username or user.first_name,
    }

  async def cancel(self, telegram_id: int) -> None:
    async with self.user_lock(telegram_id):
      await self._discard(telegram_id)

  async def _discard(self, telegram_id: int) -> None:
    pending = self.pending.pop(telegram_id, None)
    if pending:
      try:
        await pending.client.disconnect()
      except Exception:
        logger.exception("Failed to close pending Telegram auth client for %s", telegram_id)
    auth_dir = self.settings.users_dir / str(telegram_id) / ".auth"
    shutil.rmtree(auth_dir, ignore_errors=True)

  async def _expire_pending(self) -> None:
    now = time.monotonic()
    for telegram_id, pending in list(self.pending.items()):
      lock = self.user_lock(telegram_id)
      if pending.expires_at <= now and not lock.locked():
        async with lock:
          if self.pending.get(telegram_id) is pending:
            await self._discard(telegram_id)
