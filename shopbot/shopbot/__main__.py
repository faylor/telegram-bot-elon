"""Run with `python -m shopbot`. Settings come from environment variables:

  TELEGRAM_TOKEN     token from @BotFather (a new bot, not the game bot)
  HA_URL             Home Assistant's address, e.g. http://192.168.50.192 (HA OS VM, port 80)
  HA_TOKEN           Home Assistant long-lived access token
  ALLOWED_CHAT_IDS   comma-separated chat ids that may use the list (send /id to find one)
  JOBS_ENTITY        second list for /job and /jobs (default todo.james; empty to turn off)
  TODO_ENTITY        optional, default todo.shopping_list
  HISTORY_FILE       optional, default /data/history.json (mount /data as a volume)

Uses long polling, so nothing on the home network has to be reachable from the internet.
"""
import asyncio
import logging
import os
import sys

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from .bot import make_router
from .history import History
from .ha import HAError, HomeAssistantTodo


def _settings():
    missing = [k for k in ("TELEGRAM_TOKEN", "HA_URL", "HA_TOKEN") if not os.environ.get(k, "").strip()]
    if missing:
        sys.exit("Missing settings: " + ", ".join(missing))
    allowed = {int(x) for x in os.environ.get("ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x}
    return (os.environ["TELEGRAM_TOKEN"].strip(), os.environ["HA_URL"].strip(),
            os.environ["HA_TOKEN"].strip(), os.environ.get("TODO_ENTITY", "todo.shopping_list").strip(),
            allowed)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token, ha_url, ha_token, entity, allowed = _settings()
    if not allowed:
        logging.warning("ALLOWED_CHAT_IDS is empty: only /id will answer. Send /id in your chat, "
                        "put the number in ALLOWED_CHAT_IDS and restart.")
    ha = HomeAssistantTodo(ha_url, ha_token, entity)
    history = History(os.environ.get("HISTORY_FILE", "/data/history.json").strip())
    try:
        await ha.check()
        logging.info("Connected to Home Assistant, using %s", entity)
        if history.seed([i["summary"] for i in await ha.all_items()]):
            logging.info("Seeded favourites from Home Assistant (%d items)", len(history.data["items"]))
    except HAError as e:
        logging.error("%s (the bot will keep trying on each command)", e)
    bot = Bot(token)
    dp = Dispatcher()
    jobs_entity = os.environ.get("JOBS_ENTITY", "todo.james").strip()
    jobs = HomeAssistantTodo(ha_url, ha_token, jobs_entity) if jobs_entity else None
    dp.include_router(make_router(ha, allowed, history, jobs))
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        # the "/" menu in Telegram, so nobody has to remember or type the commands
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in [
            ("pickup", "Show the shopping list"), ("shop", "Tap items off in the shop"),
            ("fav", "Add your usual items"), ("jobs", "James's jobs"), ("job", "Add a job for James"),
            ("say", "Say something in the kitchen"), ("help", "All commands")]])
        await dp.start_polling(bot)
    finally:
        await ha.close()
        if jobs is not None:
            await jobs.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
