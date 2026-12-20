"""Button versions of /grab and /dump for when no coin is given.

  /grab   -> coin buttons -> amount buttons -> bought
  /dump   -> buttons for the coins you hold (value and P&L) -> 25/50/100% -> sold

'/grab btc' and '/dump btc' still go to the original handlers in virtualwallet.py:
these only answer the bare commands, which used to get no reply at all.
Callback data:  g|<coin>|<owner>|<amount code>|<action>   d|<coin>|<owner>|<percent>|<action>
"""
import html
import logging

from aiogram import types

from .bot import dp, r
from .keys import MAX_TRADES, PRICES_IN
from . import gamecore
from .prices import round_sense
from .trading import (POPULAR, AMOUNTS, NO_CASH, _amount, _amount_label, _amount_text, _broke,
                      _cash, _close, _close_only, _check_owner, _edit, _mark, _money_problem,
                      _once, _price, _run, _usd)

SELL_PCTS = [25, 50, 100]


def _bare(message):
    return not message.get_args().strip()


def _locked_text(chat_id, user_id):
    locked, expires = gamecore.is_account_locked(r, chat_id, user_id)
    return f"🐢 RED SHELL! No trading until {expires}." if locked else None


# ---------- /grab ----------

def _gcb(coin, owner, amt, act):
    return f"g|{coin}|{owner}|{amt}|{act}"


def _grab_coins(owner):
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(*[types.InlineKeyboardButton(c.upper(), callback_data=_gcb(c, owner, "0", "s")) for c in POPULAR])
    kb.row(types.InlineKeyboardButton("✖ Close", callback_data=_gcb("x", owner, "0", "x")))
    return kb


async def _grab_screen(coin, owner, amt, chat_id):
    if _broke(chat_id, owner):
        return NO_CASH, _close_only(_gcb(coin, owner, amt, "x"))
    spot = await _run(_price, coin)
    if not spot:
        raise ValueError(f"No price for {coin.upper()} right now.")
    text = f"🛒 <b>GRAB {coin.upper()}</b> · now {_usd(spot)}\n💵 Your cash: {_usd(_cash(chat_id, owner))}"
    if amt != "0":
        spend = _amount(_amount_text(amt), chat_id, owner)
        text += f"\nSpend <b>{_usd(spend)}</b> → {round_sense(spend / spot)} {coin.upper()}"
    kb = types.InlineKeyboardMarkup(row_width=3)
    for row in (AMOUNTS[:3], AMOUNTS[3:] + ["100p"]):
        kb.row(*[types.InlineKeyboardButton(_mark(amt == a, "All cash" if a == "100p" else _amount_label(a)),
                                            callback_data=_gcb(coin, owner, a, "s")) for a in row])
    go = f"🟢 Buy {coin.upper()}" if amt != "0" else "👆 pick an amount"
    kb.row(types.InlineKeyboardButton(go, callback_data=_gcb(coin, owner, amt, "b" if amt != "0" else "s")),
           types.InlineKeyboardButton("✖", callback_data=_gcb(coin, owner, amt, "x")))
    return text, kb


@dp.message_handler(_bare, commands=['grab'])
async def grab_buttons_start(message: types.Message):
    chat_id, owner = str(message.chat.id), str(message.from_user.id)
    locked = _locked_text(chat_id, owner)
    if locked:
        return await message.reply(locked)
    if _broke(chat_id, owner):
        return await message.reply(NO_CASH)
    await message.reply("🛒 Grab which coin? (or type /grab sol)", reply_markup=_grab_coins(owner))


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("g|"))
async def grab_buttons(call: types.CallbackQuery):
    _, coin, owner, amt, act = call.data.split("|")
    if not await _check_owner(call, owner, "grab"):
        return
    if act == "x":
        return await _close(call)
    chat_id = str(call.message.chat.id)
    if act == "b":
        problem = _locked_text(chat_id, owner)
        _, _, trades = gamecore.get_user_bag_score(r, chat_id, owner)
        if not problem and trades >= MAX_TRADES:
            problem = f"You've used all {MAX_TRADES} trades."
        spend = _amount(_amount_text(amt), chat_id, owner)
        problem = problem or _money_problem(amt, spend, chat_id, owner)
        if problem:
            return await call.answer(problem, show_alert=True)
        if not _once(chat_id, call.message.message_id):
            return await call.answer()
        spot = await _run(_price, coin)
        bought = gamecore.buy(r, chat_id, owner, coin, spend, spot) if spot else None
        if bought is None:
            r.delete(f"btnbuy_{chat_id}_{call.message.message_id}")
            return await call.answer("Couldn't buy right now, try again.", show_alert=True)
        await call.answer("Bought ✅")
        name = html.escape(call.from_user.first_name or "You")
        return await _edit(call, f"🛒 {name} grabbed {round_sense(spend / spot)} {coin.upper()} @ {_usd(spot)} "
                                 f"for {_usd(spend)}. Cash left {_usd(bought['remaining_balance'])} · "
                                 f"trades {bought['trades']}")
    await call.answer()
    try:
        text, kb = await _grab_screen(coin, owner, amt, chat_id)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    await _edit(call, text, kb)


# ---------- /dump ----------

def _dcb(coin, owner, pct, act):
    return f"d|{coin}|{owner}|{pct}|{act}"


async def _holdings(chat_id, owner):
    """[(coin, coins, buy price, price now)] for what the player holds."""
    out = []
    for coin, pos in gamecore.list_positions(r, chat_id, owner):
        price = await _run(_price, coin)
        out.append((coin, float(pos["coins"]), float(pos.get(PRICES_IN.lower()) or 0), price))
    return out


async def _dump_coins(chat_id, owner):
    held = await _holdings(chat_id, owner)
    if not held:
        return "You don't hold any coins. /grab one first.", None
    kb = types.InlineKeyboardMarkup(row_width=2)
    lines = ["💸 <b>Dump which coin?</b>"]
    buttons = []
    for coin, coins, buy, price in held:
        value = coins * price
        pnl = (price / buy - 1) * 100 if buy and price else 0
        lines.append(f"{coin.upper()}: {_usd(value)} ({pnl:+.1f}%)")
        buttons.append(types.InlineKeyboardButton(f"{coin.upper()} {pnl:+.0f}%",
                                                  callback_data=_dcb(coin, owner, 0, "s")))
    kb.add(*buttons)
    kb.row(types.InlineKeyboardButton("✖ Close", callback_data=_dcb("x", owner, 0, "x")))
    return "\n".join(lines), kb


async def _dump_screen(coin, owner, pct, chat_id):
    pos = gamecore.get_position(r, chat_id, coin, owner)
    if pos is None:
        return f"You don't hold any {coin.upper()} any more.", _close_only(_dcb(coin, owner, pct, "x"))
    price = await _run(_price, coin)
    if not price:
        raise ValueError(f"No price for {coin.upper()} right now.")
    coins, buy = float(pos["coins"]), float(pos.get(PRICES_IN.lower()) or 0)
    pnl = (price / buy - 1) * 100 if buy else 0
    text = (f"💸 <b>DUMP {coin.upper()}</b> · now {_usd(price)} · you paid {_usd(buy)} ({pnl:+.1f}%)\n"
            f"You hold {round_sense(coins)} {coin.upper()} = {_usd(coins * price)}")
    if pct:
        part = coins * pct / 100
        text += f"\nSell <b>{pct}%</b> = {round_sense(part)} {coin.upper()} ≈ {_usd(part * price)} before the fee"
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.row(*[types.InlineKeyboardButton(_mark(pct == p, f"{p}%"), callback_data=_dcb(coin, owner, p, "s"))
             for p in SELL_PCTS])
    go = f"🔴 Sell {pct}%" if pct else "👆 pick how much"
    kb.row(types.InlineKeyboardButton(go, callback_data=_dcb(coin, owner, pct, "b" if pct else "s")),
           types.InlineKeyboardButton("✖", callback_data=_dcb(coin, owner, pct, "x")))
    return text, kb


@dp.message_handler(_bare, commands=['dump'])
async def dump_buttons_start(message: types.Message):
    chat_id, owner = str(message.chat.id), str(message.from_user.id)
    locked = _locked_text(chat_id, owner)
    if locked:
        return await message.reply(locked)
    text, kb = await _dump_coins(chat_id, owner)
    await message.reply(text, parse_mode="HTML", reply_markup=kb)


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("d|"))
async def dump_buttons(call: types.CallbackQuery):
    _, coin, owner, pct, act = call.data.split("|")
    if not await _check_owner(call, owner, "dump"):
        return
    if act == "x":
        return await _close(call)
    chat_id, pct = str(call.message.chat.id), int(pct)
    if act == "b":
        locked = _locked_text(chat_id, owner)
        if locked:
            return await call.answer(locked, show_alert=True)
        pos = gamecore.get_position(r, chat_id, coin, owner)
        if pos is None:
            return await call.answer(f"You don't hold any {coin.upper()} any more.", show_alert=True)
        if not _once(chat_id, call.message.message_id):
            return await call.answer()
        price = await _run(_price, coin)
        held = float(pos["coins"])
        coins = held if pct >= 100 else held * pct / 100
        sold = gamecore.sell(r, chat_id, owner, coin, coins, price,
                             buy_price=float(pos.get(PRICES_IN.lower()) or 0), available_coins=held) \
            if price else {"error": "price"}
        if "error" in sold:
            r.delete(f"btnbuy_{chat_id}_{call.message.message_id}")
            return await call.answer("Couldn't sell right now, try again.", show_alert=True)
        parking = gamecore.update_parking(r, chat_id, sold["fee"])
        pnl = sold["profit_or_loss"]
        await call.answer("Sold ✅")
        name = html.escape(call.from_user.first_name or "You")
        return await _edit(call, f"💸 {name} dumped {round_sense(coins)} {coin.upper()} @ {_usd(price)}: "
                                 f"{'+' if pnl >= 0 else '-'}{_usd(abs(pnl))} "
                                 f"{'🚀' if pnl >= 0 else '🔻'}\nCash now {_usd(sold['new_balance'])} · "
                                 f"fee {_usd(sold['fee'])} to Free Parking ({_usd(parking or 0)})")
    await call.answer()
    try:
        if coin == "_":
            text, kb = await _dump_coins(chat_id, owner)
        else:
            text, kb = await _dump_screen(coin, owner, pct, chat_id)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    await _edit(call, text, kb)


logging.debug("quicktrade buttons registered")
