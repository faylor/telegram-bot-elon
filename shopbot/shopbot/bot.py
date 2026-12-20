"""Telegram commands for the shopping list (aiogram 3)."""
import html
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove

from . import core
from .ha import HAError

DONE = "-- Done --"
HELP = (
    "🛒 Shopping list (synced with Home Assistant)\n\n"
    "/pickup  show the list, numbered\n"
    "/+ milk, eggs  add (commas or new lines for several)\n"
    "/- eggs  or  /- 2  tick off by name, number or part of a name\n"
    "/shop  tap items off while you're in the shop\n"
    "/clearlist  tick off everything\n"
    "/import  paste a list, one item per line\n"
    "/id  show this chat's id"
)
# Telegram only treats /letters as commands, so /+ and /- are matched as text.
ADD = r"(?s)^/(?:\+|import\b)(?:@\S+)?\s*(.*)$"
REMOVE = r"(?s)^/-(?:@\S+)?\s*(.*)$"


class Shop(StatesGroup):
    ticking = State()


def _keyboard(items):
    rows = [[KeyboardButton(text=i["summary"])] for i in items]
    rows.append([KeyboardButton(text=DONE)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, selective=True)


def make_router(ha, allowed_chat_ids):
    """`allowed_chat_ids`: set of ints. Anyone can find the bot on Telegram, so only
    these chats can see or change the list. /id works everywhere, for setting this up."""
    public = Router(name="public")
    router = Router(name="shopping")
    router.message.filter(F.chat.id.in_(allowed_chat_ids))

    @public.message(Command("id"))
    async def chat_id(message: Message):
        await message.reply(f"This chat's id is {message.chat.id}")

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def help_(message: Message):
        await message.reply(HELP)

    @router.message(Command("pickup", "list"))
    async def pickup(message: Message):
        await message.answer(core.format_list(await ha.items()), parse_mode="HTML")

    @router.message(F.text.regexp(ADD).as_("match"))
    async def add(message: Message, match):
        text = match.group(1)
        if not core.parse_items(text):
            return await message.reply("Add what? e.g. /+ milk, eggs, bread")
        added, already = await core.add_items(ha, text)
        parts = []
        if added:
            parts.append(f"Got it, added {len(added)}: " + ", ".join(added))
        if already:
            parts.append("already on the list: " + ", ".join(already))
        await message.reply(". ".join(parts) + ".")

    @router.message(F.text.regexp(REMOVE).as_("match"))
    async def remove(message: Message, match):
        text = match.group(1)
        if not core.parse_items(text):
            return await message.reply("Tick off what? e.g. /- eggs  or  /- 2  (numbers from /pickup)")
        removed, missing = await core.remove_items(ha, text)
        parts = []
        if removed:
            parts.append(f"{message.from_user.first_name}, done. Bought " + ", ".join(removed))
        if missing:
            parts.append("not on the list (or matches more than one): " + ", ".join(missing))
        await message.reply(". ".join(parts) + ".")

    @router.message(Command("clearlist"))
    async def clear(message: Message):
        cleared = await core.clear(ha)
        if not cleared:
            return await message.reply("The list was already empty.")
        await message.reply(f"Ticked off {len(cleared)} items (still under Completed in Home Assistant):\n"
                            + ", ".join(cleared))

    @router.message(Command("shop"))
    async def shop(message: Message, state: FSMContext):
        items = await ha.items()
        if not items:
            return await message.reply("Nothing on the list. Add with /+ bananas")
        await state.set_state(Shop.ticking)
        await message.reply("Tap what you've got:", reply_markup=_keyboard(items))

    @router.message(StateFilter(Shop.ticking), F.text.in_({DONE, "cancel", "Cancel"}))
    async def done(message: Message, state: FSMContext):
        await state.clear()
        left = await ha.items()
        text = "Done shopping." + (" Still to get: " + ", ".join(i["summary"] for i in left) if left else "")
        await message.reply(text, reply_markup=ReplyKeyboardRemove())

    @router.message(StateFilter(Shop.ticking), F.text, ~F.text.startswith("/"))
    async def tap(message: Message, state: FSMContext):
        found, left = await core.tick(ha, message.text)
        if not found:
            return await message.reply(f"Not on the list: {message.text}")
        if not left:
            await state.clear()
            return await message.reply("Got everything 🎉", reply_markup=ReplyKeyboardRemove())
        await message.reply("✓ " + message.text.strip(), reply_markup=_keyboard(left))

    @router.error()
    async def on_error(event):
        exc = event.exception
        logging.exception("handler failed", exc_info=exc)
        message = event.update.message
        if message is None:
            return
        if isinstance(exc, HAError):
            await message.reply("Home Assistant isn't answering: " + html.escape(str(exc))[:300])
        else:
            await message.reply("Something broke: " + html.escape(str(exc))[:300])

    root = Router(name="root")
    root.include_routers(public, router)
    return root
