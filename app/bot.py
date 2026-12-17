import asyncio
import logging

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import CommandStart
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from .settings import load_settings

logging.basicConfig(
  level=logging.INFO,
  format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ub.bot")
settings = load_settings()
router = Router(name="control-bot")


@router.message(CommandStart())
async def start(message: Message) -> None:
  if not settings.webapp_url.startswith("https://"):
    await message.answer(
      "Панель регистрации ещё не настроена. Администратору нужно указать публичный HTTPS WEBAPP_URL."
    )
    return

  keyboard = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Регистрация", web_app=WebAppInfo(url=settings.webapp_url))],
    [InlineKeyboardButton(text="Настройки", web_app=WebAppInfo(url=f"{settings.webapp_url}/?page=set"))],
  ])
  await message.answer(
    "Регистрация: создать новую сессию Telegram с выбором устройства и языка.\nНастройки: выбрать модули, изменить устройство и запустить userbot с сохранённой сессией.",
    reply_markup=keyboard,
  )


async def main() -> None:
  if not settings.bot_token:
    raise RuntimeError("BOT_TOKEN is not set")
  bot = Bot(token=settings.bot_token)
  dispatcher = Dispatcher()
  dispatcher.include_router(router)
  await bot.set_my_commands([BotCommand(command="start", description="Регистрация и настройки")])
  try:
    await dispatcher.start_polling(bot)
  finally:
    await bot.session.close()


if __name__ == "__main__":
  asyncio.run(main())
