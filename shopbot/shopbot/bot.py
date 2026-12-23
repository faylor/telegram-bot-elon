"""Telegram commands for the shopping list (aiogram 3)."""
import datetime
import html
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (InlineQuery, InlineQueryResultArticle, InputTextMessageContent,
                           KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)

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
    "/fav  your usual items to tap onto the list (⏰ = due again)\n"
    "Type @shop_pig_bot then a few letters anywhere for suggestions\n"
    "/say dinner's ready  say it out loud in the kitchen\n"
    "/id  show this chat's id\n\n"
    "📝 James's jobs (the James list on the kitchen tablet)\n"
    "/job fix the gate, bins  add jobs for James\n"
    "/job bins out every tuesday  a repeating job (daily, weekly, fortnightly, monthly, every 3 days…)\n"
    "/jobs  see them and tap off what's done"
)
# Telegram only treats /letters as commands, so /+ and /- are matched as text.
ADD = r"(?s)^/(?:\+|import\b)(?:@\S+)?\s*(.*)$"
REMOVE = r"(?s)^/-(?:@\S+)?\s*(.*)$"


DUE = "⏰ "


class Shop(StatesGroup):
    ticking = State()


class Jobs(StatesGroup):
    ticking = State()


class Fav(StatesGroup):
    picking = State()


def _keyboard(items):
    return _name_keyboard([i["summary"] for i in items])


def _name_keyboard(names):
    # Three per row, like the old bot: the whole list fits on one screen.
    buttons = [KeyboardButton(text=n) for n in names]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([KeyboardButton(text=DONE)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, selective=True)


def make_router(ha, allowed_chat_ids, history, jobs=None):
    """`allowed_chat_ids`: set of ints. Anyone can find the bot on Telegram, so only
    these chats can see or change the list. /id works everywhere, for setting this up."""
    public = Router(name="public")
    router = Router(name="shopping")
    router.message.filter(F.chat.id.in_(allowed_chat_ids))

    @router.message.middleware()
    async def remember_user(handler, message, data):
        # Inline suggestions are only shown to people who use the list in an allowed chat.
        if message.from_user:
            history.saw_user(message.from_user.id)
        return await handler(message, data)

    async def fav_names():
        on_list = [i["summary"] for i in await ha.items()]
        due = history.due(exclude=on_list)
        usual = [n for n in history.favourites(limit=12, exclude=on_list + due)]
        return [DUE + n for n in due[:6]] + usual

    @public.inline_query()
    async def suggest(query: InlineQuery):
        if not history.knows_user(query.from_user.id):
            return await query.answer([], cache_time=0, is_personal=True)
        typed = " ".join(query.query.split())
        names = history.search(typed, limit=10)
        if typed and core.norm(typed) not in {core.norm(n) for n in names}:
            names = [typed] + names[:9]
        results = [InlineQueryResultArticle(
            id=str(i), title=name,
            description="new item" if core.norm(name) not in history.data["items"]
            else f"bought {history.data['items'][core.norm(name)]['bought']}×",
            input_message_content=InputTextMessageContent(message_text="/+ " + name))
            for i, name in enumerate(names)]
        await query.answer(results, cache_time=0, is_personal=True)

    @public.message(Command("id", ignore_case=True))
    async def chat_id(message: Message):
        await message.reply(f"This chat's id is {message.chat.id}")

    @router.message(CommandStart())
    @router.message(Command("help", ignore_case=True))
    async def help_(message: Message):
        await message.reply(HELP)

    @router.message(Command("pickup", "list", ignore_case=True))
    async def pickup(message: Message):
        await message.answer(core.format_list(await ha.items()), parse_mode="HTML")

    @router.message(F.text.regexp(ADD).as_("match"))
    async def add(message: Message, match):
        text = match.group(1)
        if not core.parse_items(text):
            return await message.reply("Add what? e.g. /+ milk, eggs, bread")
        added, already = await core.add_items(ha, text)
        history.added(added)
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
        history.bought(removed)
        parts = []
        if removed:
            parts.append(f"{message.from_user.first_name}, done. Bought " + ", ".join(removed))
        if missing:
            parts.append("not on the list (or matches more than one): " + ", ".join(missing))
        await message.reply(". ".join(parts) + ".")

    @router.message(Command("clearlist", ignore_case=True))
    async def clear(message: Message):
        cleared = await core.clear(ha)
        if not cleared:
            return await message.reply("The list was already empty.")
        await message.reply(f"Ticked off {len(cleared)} items (still under Completed in Home Assistant):\n"
                            + ", ".join(cleared))

    @router.message(Command("shop", ignore_case=True))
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
        if found:
            history.bought([message.text])
        if not found:
            # Usually a double tap, or someone else in the group ticked it first and this
            # person's buttons were out of date. Say so calmly and refresh their buttons.
            done_already = any(core.norm(i["summary"]) == core.norm(message.text) and i.get("status") == "completed"
                               for i in await ha.all_items())
            text = (f"Already ticked: {message.text.strip()}" if done_already
                    else f"Not on the list: {message.text.strip()}")
            if not left:
                await state.clear()
                return await message.reply(text + ". Got everything 🎉", reply_markup=ReplyKeyboardRemove())
            return await message.reply(text, reply_markup=_keyboard(left))
        if not left:
            await state.clear()
            return await message.reply("Got everything 🎉", reply_markup=ReplyKeyboardRemove())
        await message.reply("✓ " + message.text.strip(), reply_markup=_keyboard(left))

    # ---- /say: speak a message in the kitchen ----
    @router.message(Command("say", ignore_case=True))
    async def say(message: Message, command: CommandObject):
        text = " ".join((command.args or "").split())[:200]
        if not text:
            return await message.reply("Say what? e.g. /say dinner's ready")
        await ha.call("script", "announce", {"message": text})
        await message.reply("📢 Said it in the kitchen.")

    # ---- James's jobs: a second Home Assistant list (todo.james) ----
    @router.message(Command("job", ignore_case=True))
    async def job_add(message: Message, command: CommandObject):
        if jobs is None:
            return await message.reply("James's list isn't set up (JOBS_ENTITY).")
        text = command.args or ""
        if not core.parse_items(text):
            return await message.reply("Add what? e.g. /job fix the gate, take the bins out")
        summary, rule = core.split_repeat(text)
        if rule:
            # one repeating job; Home Assistant brings it back each time it's ticked off
            today = datetime.date.today()
            # first time: today for "daily/weekly…", the next named day (today included) for "every tuesday"
            due = core.next_due(rule, today - datetime.timedelta(days=1)) if core.names_a_day(rule) else today
            await jobs.add(summary, description="Repeat: " + rule, due_date=due.isoformat())
            return await message.reply(f"📝 For James: {summary} 🔁 {rule}, next {due:%a %-d %b}.")
        added, already = await core.add_items(jobs, text)
        parts = []
        if added:
            parts.append("📝 For James: " + ", ".join(added))
        if already:
            parts.append("already on his list: " + ", ".join(already))
        await message.reply(". ".join(parts) + ".")

    @router.message(Command("jobs", ignore_case=True))
    async def job_list(message: Message, state: FSMContext):
        if jobs is None:
            return await message.reply("James's list isn't set up (JOBS_ENTITY).")
        items = await jobs.items()
        if not items:
            return await message.reply("📝 James has no jobs. Add one with /job fix the gate")
        await state.set_state(Jobs.ticking)
        await message.reply(core.format_list(items, "📝 <b>James's jobs</b>") + "\nTap what's done:",
                            parse_mode="HTML", reply_markup=_keyboard(items))

    @router.message(StateFilter(Jobs.ticking), F.text.in_({DONE, "cancel", "Cancel"}))
    async def job_done(message: Message, state: FSMContext):
        await state.clear()
        left = await jobs.items()
        await message.reply("Ok." + (" Still to do: " + ", ".join(i["summary"] for i in left) if left else " All done 🎉"),
                            reply_markup=ReplyKeyboardRemove())

    @router.message(StateFilter(Jobs.ticking), F.text, ~F.text.startswith("/"))
    async def job_tap(message: Message, state: FSMContext):
        found, left = await core.tick(jobs, message.text)
        text = ("✓ " if found else "Already done: ") + message.text.strip()
        if not left:
            await state.clear()
            return await message.reply(text + ". All done 🎉", reply_markup=ReplyKeyboardRemove())
        await message.reply(text, reply_markup=_keyboard(left))

    @router.message(Command("fav", "usual", "suggest", ignore_case=True))
    async def fav(message: Message, state: FSMContext):
        names = await fav_names()
        if not names:
            return await message.reply("No favourites yet. They build up as you add and tick things off.")
        await state.set_state(Fav.picking)
        await message.reply("Tap to add (⏰ = usually bought by now):", reply_markup=_name_keyboard(names))

    @router.message(StateFilter(Fav.picking), F.text.in_({DONE, "cancel", "Cancel"}))
    async def fav_done(message: Message, state: FSMContext):
        await state.clear()
        await message.reply("Ok. /pickup to see the list.", reply_markup=ReplyKeyboardRemove())

    @router.message(StateFilter(Fav.picking), F.text, ~F.text.startswith("/"))
    async def fav_pick(message: Message, state: FSMContext):
        name = message.text.removeprefix(DUE).strip()
        added, already = await core.add_items(ha, name)
        history.added(added)
        names = await fav_names()
        text = ("➕ " + name) if added else (name + " is already on the list")
        if not names:
            await state.clear()
            return await message.reply(text, reply_markup=ReplyKeyboardRemove())
        await message.reply(text, reply_markup=_name_keyboard(names))

    # anything else that looks like one of our commands: say so instead of staying silent
    @router.message(F.text.regexp(r"^/[A-Za-z]\w*(?:@shop_pig_bot)?(?:\s|$)"))
    async def unknown(message: Message):
        await message.reply("I don't know that one. Try /help")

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
