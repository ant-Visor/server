import asyncio
import logging
from collections.abc import Awaitable, Callable

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from .module_inventory import ModuleInventory

logger = logging.getLogger(__name__)


def notification_batches(updates: dict[str, dict[str, str]]):
  header = "Доступны обновления модулей:\n\n"
  footer = '\nДля применения откройте настройки и нажмите «Перезапустить».'
  text = header
  revisions = {}
  for name, revision in updates.items():
    entry = f'{name[:100]} · {revision["commit"][:7]}\n{revision["message"][:240]}\n\n'
    if revisions and len(text + entry + footer) > 3500:
      yield text + footer, revisions
      text, revisions = header, {}
    text += entry
    revisions[name] = revision["commit"]
  if revisions:
    yield text + footer, revisions


async def notify_updates(
  inventory: ModuleInventory,
  available: dict[str, dict[str, str]],
  send: Callable[[int, str], Awaitable[None]],
  user_lock,
  selected_modules: Callable[[int], list[str]],
) -> dict:
  result = {"sent": 0, "skipped": 0, "failed": []}
  # Read the user list once, but recheck each user's current selection under its lock.
  for key in inventory.users():
    user_id = int(key)
    with user_lock(user_id):
      installed = inventory.installed(user_id)
      notified = inventory.notified(user_id)
      selected = set(selected_modules(user_id))
      updates = {
        name: available[name] for name, commit in installed.items()
        if name in selected and name in available
        and commit != available[name]["commit"]
        and notified.get(name) != available[name]["commit"]
      }
      if not updates:
        result["skipped"] += 1
        continue
      try:
        for text, revisions in notification_batches(updates):
          await send(user_id, text)
          inventory.mark_notified(user_id, revisions)
      except Exception as exc:
        # Do not log API URLs/tokens or mark failed deliveries as sent.
        logger.warning("Module notification failed for %s: %s", user_id, type(exc).__name__)
        result["failed"].append(user_id)
      else:
        result["sent"] += 1
  return result


async def send_update_notifications(
  token: str, webapp_url: str, inventory: ModuleInventory, available: dict,
  user_lock, selected_modules,
) -> dict:
  if not token or not webapp_url.startswith("https://"):
    raise ValueError("Для уведомлений нужны BOT_TOKEN и HTTPS WEBAPP_URL")
  keyboard = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(
      text="Настройки", web_app=WebAppInfo(url=f"{webapp_url.rstrip('/')}/?page=set"),
    ),
  ]])
  async with Bot(token=token) as bot:
    async def send(user_id: int, text: str) -> None:
      await bot.send_message(user_id, text, reply_markup=keyboard, parse_mode=None)
      await asyncio.sleep(0.05)

    return await notify_updates(inventory, available, send, user_lock, selected_modules)
