"""Shopping list commands. Logic lives in shopcore.py (tested).

  /pickup                 show the list, numbered
  /+ milk, eggs, bread    add (commas or new lines for several)
  /- eggs, 2, milk        remove by name, number, or part of a name
  /shop                   tap items off on a keyboard while shopping
  /clearlist              empty the list
"""
import logging
import re

from aiogram import types
from aiogram.dispatcher import filters, FSMContext
from aiogram.dispatcher.filters.state import State, StatesGroup

from .bot import dp, r, bot
from . import shopcore

DONE = "-- Done --"


class ShopForm(StatesGroup):
    item = State()


def _args(match):
    """Text after /+ or /-, without an @botname mention."""
    return re.sub(r"^@\S+", "", match.group(1)).strip()


def _keyboard(items):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, selective=True)
    markup.add(*items)
    markup.add(DONE)
    return markup


@dp.message_handler(commands=['pickup'])
async def pickup_list(message: types.Message):
    items = shopcore.get_list(r, message.chat.id)
    await bot.send_message(chat_id=message.chat.id, text=shopcore.format_list(items), parse_mode="HTML")


# Anchored to the start: aiogram 2 searches the whole message text, so an
# unanchored '+' or '-' would catch other commands that merely contain one.
@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=[r'(?s)^/\+(.*)']))
async def add_to_shop(message: types.Message, regexp_command):
    try:
        text = _args(regexp_command)
        if not text:
            return await message.reply("Add what? e.g. /+ milk, eggs, bread")
        added, already = shopcore.add_items(r, message.chat.id, text)
        parts = []
        if added:
            parts.append("Got it, added " + ", ".join(added))
        if already:
            parts.append("already on the list: " + ", ".join(already))
        await message.reply(". ".join(parts) + ".")
    except Exception as e:
        logging.warning("shop add failed: " + str(e))
        await message.reply(f'{message.from_user.first_name} Fail. Try again.')


@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=[r'(?s)^/-(.*)']))
async def remove_from_shop(message: types.Message, regexp_command):
    try:
        text = _args(regexp_command)
        if not text:
            return await message.reply("Remove what? e.g. /- eggs  or  /- 2  (numbers from /pickup)")
        removed, missing = shopcore.remove_items(r, message.chat.id, text)
        parts = []
        if removed:
            parts.append(f"{message.from_user.first_name}, done. Bought " + ", ".join(removed))
        if missing:
            parts.append("not on the list (or matches more than one): " + ", ".join(missing))
        await message.reply(". ".join(parts) + ".")
    except Exception as e:
        logging.warning("shop remove failed: " + str(e))
        await message.reply(f'{message.from_user.first_name} Fail. Try again.')


@dp.message_handler(commands=['clearlist'])
async def clear_shop(message: types.Message):
    items = shopcore.get_list(r, message.chat.id)
    shopcore.clear(r, message.chat.id)
    if not items:
        return await message.reply("The list was already empty.")
    # Show what went, so it can be pasted back with /+ if this was a mistake.
    await message.reply("Cleared " + str(len(items)) + " items:\n" + ", ".join(items))


@dp.message_handler(commands=['shop'])
async def start_shopping(message: types.Message, state: FSMContext):
    items = shopcore.get_list(r, message.chat.id)
    if not items:
        return await message.reply(f'{message.from_user.first_name} Nothing on the list. Add with /+ bananas')
    await ShopForm.item.set()
    await message.reply("Tap what you've got:", reply_markup=_keyboard(items))


@dp.message_handler(lambda message: message.text in ["cancel", "Cancel", DONE], state=ShopForm.item)
async def stop_shopping(message: types.Message, state: FSMContext):
    await state.finish()
    left = shopcore.get_list(r, message.chat.id)
    text = "Done shopping." + (f" Still to get: {', '.join(left)}" if left else "")
    return await message.reply(text, reply_markup=types.ReplyKeyboardRemove())


@dp.message_handler(state=ShopForm.item)
async def process_shop_list(message: types.Message, state: FSMContext):
    try:
        found, left = shopcore.tick(r, message.chat.id, message.text)
        if not found:
            return await message.reply(f'{message.from_user.first_name}, not on the list: {message.text}')
        if not left:
            await state.finish()
            return await message.reply("Got everything 🎉", reply_markup=types.ReplyKeyboardRemove())
        await message.reply("✓ " + message.text.strip(), reply_markup=_keyboard(left))
    except Exception as e:
        logging.error("SHOP ERROR:" + str(e))
        await state.finish()
        await message.reply(f'{message.from_user.first_name} Fail. ' + str(e), reply_markup=types.ReplyKeyboardRemove())
