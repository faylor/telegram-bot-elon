"""Options, shorts and limit/stop orders: Telegram commands and the settlement loop.
Rules live in derivcore.py (tested).

Imported first in bot.py: older handlers match regexes anywhere in the text (one
grabs any command containing '$'), so these exact commands must be registered
before them. Keep this module free of imports that register handlers.

  /put xrp -3% 3d 1000   any order; /put or /put xrp alone gives a quote with buttons
  /call btc +10% 7d 25%
  /short sol 200|25%          /cover sol | /cover 7
  /limitbuy btc 60000 200|25% /limitsell btc 80000 [50%]   /stop btc 55000 [100%]
  /positions                  /cancelorder 7   (orders only)   /sellopt 3 (sell an option early)
"""
import asyncio
import html
import logging
import time

import requests
from aiogram import types

from .bot import bot, dp, r
from .settings import PRICES_IN
from . import derivcore as d
from . import gamecore
from .prices import get_bn_price, round_sense

CHECK_EVERY_SECONDS = 300
HELP = ("Trades: /put /call /short /cover /limitbuy /limitsell /stop /positions /cancelorder\n"
        "e.g. /put btc -10% 3d 200 · /short sol 25% · /stop eth 2500")


def _price(coin):
    try:
        p = float(get_bn_price(coin, PRICES_IN) or 0)
    except Exception:
        p = 0.0
    return p if p > 0 else 0.0


def daily_closes(coin, days=31):
    url = "https://api.binance.com/api/v3/klines"
    params = {"symbol": coin.upper() + PRICES_IN, "interval": "1d", "limit": days}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    return [float(k[4]) for k in resp.json()]


def _vol(coin):
    """30-day annualised volatility, cached for an hour (ladder and /bag value options with it)."""
    cached = r.get(f"vol_{coin}")
    if cached is not None:
        return float(cached)
    try:
        vol = d.annual_vol(daily_closes(coin))
        r.set(f"vol_{coin}", vol, ex=3600)
        return vol
    except Exception as e:
        logging.info("vol fallback for %s: %s", coin, e)
        return d.annual_vol([])


def _amount(text, chat_id, user_id):
    """'200', '$200', '25%' (of cash) -> dollars."""
    t = text.strip().replace(",", "").lstrip("$")
    if t.endswith("%"):
        _, cash, _ = gamecore.get_user_bag_score(r, chat_id, user_id)
        return float(cash) * float(t[:-1]) / 100
    return float(t)


def _cash(chat_id, user_id):
    _, cash, _ = gamecore.get_user_bag_score(r, chat_id, user_id)
    return float(cash or 0)


NO_CASH = "⛔ You have $0 cash left, so you can't trade. /dump a coin to free some up."


def _broke(chat_id, user_id):
    return _cash(chat_id, user_id) <= 0.005


def _money_problem(amount_text, spend, chat_id, user_id):
    """Friendly reason a stake can't be paid, or None if it's fine."""
    cash = _cash(chat_id, user_id)
    if cash <= 0.005:
        return NO_CASH
    if spend is None or spend <= 0:
        return "Pick an amount above $0."
    if spend > cash + 1e-9:
        return f"That's {_usd(spend)} but you only have {_usd(cash)} cash."
    return None


def _fraction(text):
    if not text:
        return 1.0
    t = text.strip().rstrip("%")
    return float(t) / 100


async def _run(fn, *args):
    return await asyncio.get_event_loop().run_in_executor(None, fn, *args)


async def _guard(message):
    """Common checks; returns (chat_id, user_id, args) or None after replying."""
    locked, expires = gamecore.is_account_locked(r, message.chat.id, message.from_user.id)
    if locked:
        await message.reply(f"RED SHELL! No trading until {expires}. 🐢")
        return None
    return str(message.chat.id), str(message.from_user.id), message.get_args().split()


def _usd(x):
    return "$" + str(round_sense(x))


# ---------- options ----------
# Typed:   /put xrp -3% 3d 1000   (any order; no amount = quote with buttons)
# Buttons: /put or /put xrp -> a live quote with strike / expiry / amount buttons.
# Each button's callback data carries the whole selection, so nothing is stored:
#   o|<p or c>|<coin>|<owner user id>|<strike %>|<days>|<amount code>|<action>
# amount code: dollars ('250'), '<n>p' for n% of cash, '0' for none yet.
# action: 's' show/update, 'b' buy, 'x' close.

POPULAR = ["btc", "eth", "sol", "xrp", "doge", "ada"]
STRIKES = [3, 5, 10, 20]
EXPIRIES = [1, 3, 7, 14]
AMOUNTS = ["100", "250", "500", "1000", "25p", "50p"]


def _amount_label(code):
    return f"{code[:-1]}% cash" if code.endswith("p") else f"${code}"


def _amount_text(code):
    return code[:-1] + "%" if code.endswith("p") else code


def _cb(kind, coin, owner, pct, days, amt, act):
    pct_s = f"{pct:g}"
    return f"o|{kind[0]}|{coin}|{owner}|{pct_s}|{days}|{amt}|{act}"


def _keyboard(kind, coin, owner, pct, days, amt):
    kb = types.InlineKeyboardMarkup(row_width=4)
    sign = "-" if kind == "put" else "+"
    mark = lambda on, text: ("✅ " if on else "") + text
    kb.row(*[types.InlineKeyboardButton(mark(float(pct) == s_, f"{sign}{s_}%"),
                                        callback_data=_cb(kind, coin, owner, s_, days, amt, "s"))
             for s_ in STRIKES])
    kb.row(*[types.InlineKeyboardButton(mark(int(days) == d_, f"{d_}d"),
                                        callback_data=_cb(kind, coin, owner, pct, d_, amt, "s"))
             for d_ in EXPIRIES])
    for row in (AMOUNTS[:3], AMOUNTS[3:]):
        kb.row(*[types.InlineKeyboardButton(mark(amt == a_, _amount_label(a_)),
                                            callback_data=_cb(kind, coin, owner, pct, days, a_, "s"))
                 for a_ in row])
    buy_text = f"🟢 Buy {kind.upper()} for {_amount_label(amt)}" if amt != "0" else "👆 pick an amount"
    kb.row(types.InlineKeyboardButton(buy_text, callback_data=_cb(kind, coin, owner, pct, days, amt,
                                                                  "b" if amt != "0" else "s")),
           types.InlineKeyboardButton("✖", callback_data=_cb(kind, coin, owner, pct, days, amt, "x")))
    return kb


def _coin_keyboard(kind, owner):
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(*[types.InlineKeyboardButton(c.upper(), callback_data=_cb(kind, c, owner, 5, 3, "0", "s"))
             for c in POPULAR])
    kb.row(types.InlineKeyboardButton("✖ Close", callback_data=_cb(kind, "x", owner, 5, 3, "0", "x")))
    return kb


def _quote_text(kind, coin, spot, strike, days, vol, premium, spend=None, cash=None):
    word = "below" if kind == "put" else "above"
    icon = "📉" if kind == "put" else "📈"
    lines = [f"{icon} <b>{kind.upper()} {coin.upper()}</b> · strike {_usd(strike)} "
             f"({(strike / spot - 1) * 100:+.1f}%) · {days} day{'s' if days != 1 else ''}",
             f"Now {_usd(spot)} · volatility {vol:.0%} · premium {_usd(premium)} per {coin.upper()}"]
    if spend:
        qty = spend / premium
        lines.append(f"<b>{_usd(spend)}</b> covers {round_sense(qty)} {coin.upper()}. If it's {word} "
                     f"{_usd(strike)} at expiry you get the difference × {round_sense(qty)}; "
                     f"otherwise you lose the {_usd(spend)}.")
    else:
        lines.append(f"Pays the difference per coin if {coin.upper()} is {word} {_usd(strike)} "
                     f"at expiry; otherwise you lose what you paid.")
    if cash is not None:
        lines.append(f"💵 Your cash: {_usd(cash)}")
    return "\n".join(lines)


async def _market(coin):
    spot = await _run(_price, coin)
    if not spot:
        raise ValueError(f"No price for {coin.upper()} right now.")
    return spot, await _run(_vol, coin)


def _buy_option(chat_id, user_id, kind, coin, spot, strike, days, spend, vol):
    """Returns the reply text (success or the reason it failed)."""
    c = d.open_option(r, chat_id, user_id, kind, coin, spot, strike, days, spend, vol, now=time.time())
    if "error" in c:
        reasons = {"balance": "Not enough cash.", "worthless": "That strike is too far away to price.",
                   "amount": "Amount has to be more than 0."}
        return False, reasons.get(c["error"], c["error"])
    return True, (f"📜 #{c['id']} {kind.upper()} {round_sense(c['qty'])} {coin.upper()} @ {_usd(strike)}, "
                  f"expires in {days}d. Paid {_usd(spend)} ({_usd(c['edge'])} house edge to Free Parking). "
                  f"Cash {_usd(c['balance'])}. /positions")


async def _option(message, kind):
    g = await _guard(message)
    if g is None:
        return
    chat_id, user_id, args = g
    if _broke(chat_id, user_id):
        return await message.reply(NO_CASH)
    if not args:
        return await message.reply(f"{'📉' if kind == 'put' else '📈'} {kind.upper()} on which coin? "
                                   f"(or type /{kind} xrp -5% 3d 250)",
                                   reply_markup=_coin_keyboard(kind, user_id))
    coin = args[0].lower()
    if _broke(chat_id, user_id):
        return await message.reply(NO_CASH)
    try:
        spot, vol = await _market(coin)
        a = d.parse_option_args(args[1:], spot, kind)
        premium, _ = d.quote(kind, spot, a["strike"], a["days"], vol)
        if a["amount"] is None:
            pct = a["pct"] if a["pct"] in STRIKES else round(a["pct"], 1)
            return await message.reply(_quote_text(kind, coin, spot, a["strike"], a["days"], vol, premium,
                                                   cash=_cash(chat_id, user_id)),
                                       parse_mode="HTML",
                                       reply_markup=_keyboard(kind, coin, user_id, pct, a["days"], "0"))
        spend = _amount(a["amount"], chat_id, user_id)
    except ValueError as e:
        return await message.reply(f"Didn't get that: {e}\ne.g. /{kind} {coin} -5% 3d 250, or /{kind} {coin} for buttons")
    problem = _money_problem(a["amount"], spend, chat_id, user_id)
    if problem:
        return await message.reply(problem)
    _, text = _buy_option(chat_id, user_id, kind, coin, spot, a["strike"], a["days"], spend, vol)
    await message.reply(text)


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("o|"))
async def option_buttons(call: types.CallbackQuery):
    try:
        _, k, coin, owner, pct, days, amt, act = call.data.split("|")
    except ValueError:
        return await call.answer()
    kind = "put" if k == "p" else "call"
    if str(call.from_user.id) != owner:
        return await call.answer(f"These are someone else's buttons. Type /{kind} for your own.",
                                 show_alert=True)
    if act == "x":
        return await _close(call)
    chat_id = str(call.message.chat.id)
    pct, days = float(pct), int(days)
    if _broke(chat_id, owner):
        await call.answer()
        return await _edit(call, NO_CASH, _close_only(_cb(kind, coin, owner, pct, days, amt, "x")))
    try:
        spot, vol = await _market(coin)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    strike = d.parse_strike(f"{pct}%", spot, kind)
    premium, _ = d.quote(kind, spot, strike, days, vol)
    if act == "b":
        locked, expires = gamecore.is_account_locked(r, chat_id, owner)
        if locked:
            return await call.answer(f"RED SHELL! No trading until {expires}.", show_alert=True)
        # One purchase per quote message, even if Buy is tapped twice quickly.
        if not r.set(f"optbuy_{chat_id}_{call.message.message_id}", "1", nx=True, ex=600):
            return await call.answer()
        spend = _amount(_amount_text(amt), chat_id, owner)
        problem = _money_problem(amt, spend, chat_id, owner)
        if problem:
            r.delete(f"optbuy_{chat_id}_{call.message.message_id}")
            return await call.answer(problem, show_alert=True)
        ok, text = _buy_option(chat_id, owner, kind, coin, spot, strike, days, spend, vol)
        if not ok:
            r.delete(f"optbuy_{chat_id}_{call.message.message_id}")
            return await call.answer(text, show_alert=True)
        await call.answer("Bought ✅")
        return await call.message.edit_text(text)
    spend = _amount(_amount_text(amt), chat_id, owner) if amt != "0" else None
    await call.answer()
    try:
        await call.message.edit_text(_quote_text(kind, coin, spot, strike, days, vol, premium, spend,
                                                 cash=_cash(chat_id, owner)),
                                     parse_mode="HTML",
                                     reply_markup=_keyboard(kind, coin, owner, pct, days, amt))
    except Exception as e:  # "message is not modified" when the same button is tapped again
        logging.debug("edit skipped: %s", e)


@dp.message_handler(commands=['put'])
async def buy_put(message: types.Message):
    await _option(message, "put")


@dp.message_handler(commands=['call'])
async def buy_call(message: types.Message):
    await _option(message, "call")


# ---------- shorts ----------

@dp.message_handler(commands=['short'])
async def short(message: types.Message):
    g = await _guard(message)
    if g is None:
        return
    chat_id, user_id, args = g
    if _broke(chat_id, user_id):
        return await message.reply(NO_CASH)
    if not args:
        return await message.reply("📉 SHORT which coin? (or type /short sol 250)",
                                   reply_markup=_coin_buttons(lambda c: _scb(c, user_id, "0", "s"), close_cb=_scb("x", user_id, "0", "x")))
    if len(args) < 2:
        try:
            text, kb = await _short_screen(args[0].lower(), user_id, "0", chat_id)
        except ValueError as e:
            return await message.reply(str(e))
        return await message.reply(text, parse_mode="HTML", reply_markup=kb)
    coin = args[0].lower()
    try:
        amount = _amount(args[1], chat_id, user_id)
    except ValueError:
        return await message.reply("Amount like 200 or 25%")
    problem = _money_problem(args[1], amount, chat_id, user_id)
    if problem:
        return await message.reply(problem)
    spot = await _run(_price, coin)
    if not spot:
        return await message.reply(f"No price for {coin.upper()} right now.")
    s = d.open_short(r, chat_id, user_id, coin, spot, amount, now=time.time())
    if "error" in s:
        return await message.reply("Not enough cash." if s["error"] == "balance" else "Amount has to be more than 0.")
    await message.reply(f"📉 #{s['id']} SHORT {round_sense(s['coins'])} {coin.upper()} @ {_usd(spot)} "
                        f"with {_usd(amount)} collateral. Liquidated at {_usd(s['liquidation'])}. "
                        f"/cover {coin} to close.")


@dp.message_handler(commands=['cover'])
async def cover(message: types.Message):
    g = await _guard(message)
    if g is None:
        return
    chat_id, user_id, args = g
    if not args:
        return await message.reply("/cover COIN  or  /cover ID  (see /positions)")
    events = await _run(d.cover, r, chat_id, user_id, _price, args[0])
    if not events:
        return await message.reply("No short like that. See /positions")
    await message.reply("\n".join(_describe(e) for e in events))


# ---------- orders ----------

async def _order(message, kind):
    g = await _guard(message)
    if g is None:
        return
    chat_id, user_id, args = g
    usage = {"limitbuy": "/limitbuy COIN PRICE AMOUNT  e.g. /limitbuy btc 60000 200",
             "limitsell": "/limitsell COIN PRICE [PERCENT]  e.g. /limitsell btc 80000 50%",
             "stop": "/stop COIN PRICE [PERCENT]  e.g. /stop eth 2500"}[kind]
    need = 3 if kind == "limitbuy" else 2
    if kind == "limitbuy" and _broke(chat_id, user_id):
        return await message.reply(NO_CASH)
    if len(args) < need:
        if not args:
            text, kb = await _order_coin_picker(kind, chat_id, user_id)
            return await message.reply(text, reply_markup=kb)
        default_amt = "0" if kind == "limitbuy" else "f100"
        try:
            text, kb = await _order_screen(kind, args[0].lower(), user_id, ORDER_PCTS[kind][1], default_amt, chat_id)
        except ValueError as e:
            return await message.reply(str(e))
        return await message.reply(text, parse_mode="HTML", reply_markup=kb)
    coin = args[0].lower()
    try:
        trigger = float(args[1].replace(",", "").lstrip("$"))
        if kind == "limitbuy":
            spend = _amount(args[2], chat_id, user_id)
            problem = _money_problem(args[2], spend, chat_id, user_id)
            if problem:
                return await message.reply(problem)
            o = d.place_order(r, chat_id, user_id, kind, coin, trigger, amount=spend, now=time.time())
        else:
            o = d.place_order(r, chat_id, user_id, kind, coin, trigger,
                              fraction=_fraction(args[2] if len(args) > 2 else None), now=time.time())
    except ValueError:
        return await message.reply(usage)
    if "error" in o:
        reasons = {"balance": "Not enough cash.", "not_held": f"You don't hold any {coin.upper()}.",
                   "amount": "Amount has to be more than 0.", "price": "Price has to be more than 0."}
        return await message.reply(reasons.get(o["error"], o["error"]))
    what = {"limitbuy": f"buy {_usd(o.get('reserved', 0))} of {coin.upper()} at or below",
            "limitsell": f"sell {o.get('fraction', 1):.0%} of your {coin.upper()} at or above",
            "stop": f"sell {o.get('fraction', 1):.0%} of your {coin.upper()} if it drops to"}[kind]
    await message.reply(f"⏳ #{o['id']} Will {what} {_usd(trigger)} (checked every 5 min). /cancelorder {o['id']}")


@dp.message_handler(commands=['limitbuy'])
async def limit_buy(message: types.Message):
    await _order(message, "limitbuy")


@dp.message_handler(commands=['limitsell'])
async def limit_sell(message: types.Message):
    await _order(message, "limitsell")


@dp.message_handler(commands=['stop'])
async def stop_order(message: types.Message):
    await _order(message, "stop")


@dp.message_handler(commands=['cancelorder'])
async def cancel_order(message: types.Message):
    args = message.get_args().split()
    if not args:
        return await message.reply("/cancelorder ID  (order ids are in /positions)")
    o = d.cancel(r, str(message.chat.id), str(message.from_user.id), args[0])
    if o is None:
        return await message.reply("No order with that id. Options run to expiry; shorts close with /cover.")
    extra = f", {_usd(o['reserved'])} back in your cash" if o.get("reserved") else ""
    await message.reply(f"Cancelled #{o['id']}{extra}.")


# ---------- positions ----------

async def _positions_view(chat_id, user_id):
    """(text, keyboard) for /positions; shorts get Cover buttons, orders Cancel buttons."""
    book = d.load(r, chat_id, user_id)
    if not (book["options"] or book["shorts"] or book["orders"]):
        return "No options, shorts or orders. Tap /trade to start.", None
    coins = {x["coin"] for part in ("options", "shorts", "orders") for x in book[part]}
    prices = {}
    for c in coins:
        prices[c] = await _run(_price, c)
    now = time.time()
    lines = []
    kb = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for c in book["options"]:
        p = prices.get(c["coin"]) or 0
        left = max(0, c["expires"] - now) / 3600
        worth = d.option_mark(c, p, await _run(_vol, c["coin"]), now) if p else 0
        payout = d.option_payoff(c, p) if p else 0
        if p:
            buttons.append(types.InlineKeyboardButton(f"💵 Sell #{c['id']} for {_usd(worth / d.HOUSE_EDGE)}",
                                                      callback_data=f"q|{user_id}|s|{c['id']}"))
        lines.append(f"📜 #{c['id']} {c['kind'].upper()} {c['coin'].upper()} @ {_usd(c['strike'])} "
                     f"x{round_sense(c['qty'])} · now {_usd(p)} · worth {_usd(worth)} (paid {_usd(c['paid'])}, "
                     f"pays {_usd(payout)} if it ended now) · {left:.0f}h left")
    for sh in book["shorts"]:
        p = prices.get(sh["coin"]) or 0
        pnl = d.short_pnl(sh, p) if p else 0
        lines.append(f"📉 #{sh['id']} SHORT {sh['coin'].upper()} from {_usd(sh['entry'])} · now {_usd(p)} "
                     f"· P&L {'+' if pnl >= 0 else '-'}{_usd(abs(pnl))} · liq {_usd(sh['liquidation'])}")
        buttons.append(types.InlineKeyboardButton(f"✅ Cover #{sh['id']} {sh['coin'].upper()}",
                                                  callback_data=f"q|{user_id}|c|{sh['id']}"))
    for o in book["orders"]:
        lines.append(f"⏳ #{o['id']} {o['kind']} {o['coin'].upper()} @ {_usd(o['trigger'])} "
                     f"· now {_usd(prices.get(o['coin']) or 0)}")
        buttons.append(types.InlineKeyboardButton(f"✖ Cancel #{o['id']} {o['kind']}",
                                                  callback_data=f"q|{user_id}|o|{o['id']}"))
    if buttons:
        kb.add(*buttons)
    kb.row(types.InlineKeyboardButton("🔄 Refresh", callback_data=f"q|{user_id}|r|0"),
           types.InlineKeyboardButton("✖ Close", callback_data=f"q|{user_id}|x|0"))
    return "\n".join(lines), kb


async def _sell_option(chat_id, user_id, ref):
    book = d.load(r, chat_id, user_id)
    c = next((x for x in book["options"] if str(x["id"]) == str(ref).strip()), None)
    if c is None:
        return None
    price = await _run(_price, c["coin"])
    if not price:
        return {"type": "no_price", "coin": c["coin"]}
    vol = await _run(_vol, c["coin"])
    return d.sell_option(r, chat_id, user_id, ref, price, vol, time.time())


@dp.message_handler(commands=['sellopt', 'selloption'])
async def sell_option_cmd(message: types.Message):
    args = message.get_args().split()
    if not args:
        return await message.reply("/sellopt ID  sells an option back early (ids in /positions, or tap Sell there)")
    event = await _sell_option(str(message.chat.id), str(message.from_user.id), args[0].lstrip("#"))
    await message.reply(_describe(event) if event else "No open option with that id. See /positions")


@dp.message_handler(commands=['positions', 'pos'])
async def positions(message: types.Message):
    text, kb = await _positions_view(str(message.chat.id), str(message.from_user.id))
    await message.reply(text, reply_markup=kb)


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("q|"))
async def positions_buttons(call: types.CallbackQuery):
    _, owner, act, ref = call.data.split("|")
    if str(call.from_user.id) != owner:
        return await call.answer("Those are someone else's positions. Type /positions for yours.",
                                 show_alert=True)
    chat_id = str(call.message.chat.id)
    note = None
    if act == "x":
        return await _close(call)
    if act == "s":
        event = await _sell_option(chat_id, owner, ref)
        note = _describe(event) if event else "Already gone."
    elif act == "c":
        events = await _run(d.cover, r, chat_id, owner, _price, ref)
        note = "\n".join(_describe(e) for e in events) if events else "Already closed."
    elif act == "o":
        o = d.cancel(r, chat_id, owner, ref)
        note = (f"Cancelled #{o['id']}" + (f", {_usd(o['reserved'])} back in your cash" if o.get("reserved") else "")
                if o else "Already gone.")
    await call.answer()
    if note:
        await call.message.reply(note)
    text, kb = await _positions_view(chat_id, owner)
    try:
        await call.message.edit_text(text, reply_markup=kb)
    except Exception as e:
        logging.debug("edit skipped: %s", e)


# ---------- buttons for shorts, orders and the /trade menu ----------
# short:  s|<coin>|<owner>|<amount code>|<action s/b/x>
# order:  r|<lb ls st>|<coin>|<owner>|<trigger % from price>|<amount or fraction code>|<action>
# menu:   m|<owner>|<what>

ORDER_KINDS = {"lb": "limitbuy", "ls": "limitsell", "st": "stop"}
ORDER_CODES = {v: k for k, v in ORDER_KINDS.items()}
ORDER_PCTS = {"limitbuy": [-3, -5, -10, -20], "stop": [-5, -10, -15, -20], "limitsell": [5, 10, 20, 50]}
FRACTIONS = ["f25", "f50", "f100"]


def _scb(coin, owner, amt, act):
    return f"s|{coin}|{owner}|{amt}|{act}"


def _rcb(kind, coin, owner, pct, amt, act):
    return f"r|{ORDER_CODES[kind]}|{coin}|{owner}|{pct:g}|{amt}|{act}"


def _coin_buttons(make_cb, coins=None, close_cb=None):
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(*[types.InlineKeyboardButton(c.upper(), callback_data=make_cb(c)) for c in (coins or POPULAR)])
    if close_cb:
        kb.row(types.InlineKeyboardButton("✖ Close", callback_data=close_cb))
    return kb


def _close_only(cb):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("✖ Close", callback_data=cb))
    return kb


def _mark(on, text):
    return ("✅ " if on else "") + text


async def _short_screen(coin, owner, amt, chat_id):
    if _broke(chat_id, owner):
        return NO_CASH, _close_only(_scb(coin, owner, amt, "x"))
    spot = await _run(_price, coin)
    if not spot:
        raise ValueError(f"No price for {coin.upper()} right now.")
    text = (f"📉 <b>SHORT {coin.upper()}</b> · now {_usd(spot)}\n"
            f"Profit if it falls. Closed automatically (losing almost all of it) if it rises "
            f"{d.LIQUIDATION:.0%}, to {_usd(spot * (1 + d.LIQUIDATION))}.")
    if amt != "0":
        text += f"\nStake: <b>{_amount_label(amt)}</b> = {_usd(_amount(_amount_text(amt), chat_id, owner))}"
    text += f"\n💵 Your cash: {_usd(_cash(chat_id, owner))}"
    kb = types.InlineKeyboardMarkup(row_width=3)
    for row in (AMOUNTS[:3], AMOUNTS[3:]):
        kb.row(*[types.InlineKeyboardButton(_mark(amt == a, _amount_label(a)), callback_data=_scb(coin, owner, a, "s"))
                 for a in row])
    go = f"🟢 Open short for {_amount_label(amt)}" if amt != "0" else "👆 pick an amount"
    kb.row(types.InlineKeyboardButton(go, callback_data=_scb(coin, owner, amt, "b" if amt != "0" else "s")),
           types.InlineKeyboardButton("✖", callback_data=_scb(coin, owner, amt, "x")))
    return text, kb


async def _order_coin_picker(kind, chat_id, owner):
    if kind == "limitbuy":
        coins, prompt = POPULAR, "⏳ LIMIT BUY which coin? Buys automatically when the price drops."
    else:
        coins = [c for c, _ in gamecore.list_positions(r, chat_id, owner)][:9]
        if not coins:
            return "You don't hold any coins to put a sell order on. /grab one first.", None
        prompt = ("🛑 STOP: sell automatically if which coin falls?" if kind == "stop"
                  else "🎯 LIMIT SELL: sell automatically when which coin rises?")
    default_amt = "0" if kind == "limitbuy" else "f100"
    kb = _coin_buttons(lambda c: _rcb(kind, c, owner, ORDER_PCTS[kind][1], default_amt, "s"), coins,
                       close_cb=_rcb(kind, "x", owner, 0, default_amt, "x"))
    return prompt, kb


async def _order_screen(kind, coin, owner, pct, amt, chat_id):
    if kind == "limitbuy" and _broke(chat_id, owner):
        return NO_CASH, _close_only(_rcb(kind, coin, owner, pct, amt, "x"))
    spot = await _run(_price, coin)
    if not spot:
        raise ValueError(f"No price for {coin.upper()} right now.")
    trigger = spot * (1 + pct / 100)
    if kind == "limitbuy":
        what = (f"Buy {_amount_label(amt) if amt != '0' else '…'} of {coin.upper()} "
                f"when it drops to {_usd(trigger)}")
        icon = "⏳ <b>LIMIT BUY"
    else:
        frac = amt[1:] + "%"
        verb = "falls to" if kind == "stop" else "rises to"
        what = f"Sell {frac} of your {coin.upper()} when it {verb} {_usd(trigger)}"
        icon = "🛑 <b>STOP" if kind == "stop" else "🎯 <b>LIMIT SELL"
    text = f"{icon} {coin.upper()}</b> · now {_usd(spot)}\n{what} ({pct:+g}%). Checked every 5 min."
    if kind == "limitbuy":
        text += f"\n💵 Your cash: {_usd(_cash(chat_id, owner))}"
    kb = types.InlineKeyboardMarkup(row_width=4)
    kb.row(*[types.InlineKeyboardButton(_mark(float(pct) == p, f"{p:+d}%"),
                                        callback_data=_rcb(kind, coin, owner, p, amt, "s"))
             for p in ORDER_PCTS[kind]])
    if kind == "limitbuy":
        for row in (AMOUNTS[:3], AMOUNTS[3:]):
            kb.row(*[types.InlineKeyboardButton(_mark(amt == a, _amount_label(a)),
                                                callback_data=_rcb(kind, coin, owner, pct, a, "s")) for a in row])
    else:
        kb.row(*[types.InlineKeyboardButton(_mark(amt == f, f[1:] + "% of it"),
                                            callback_data=_rcb(kind, coin, owner, pct, f, "s")) for f in FRACTIONS])
    ready = amt != "0"
    go = "🟢 Place order" if ready else "👆 pick an amount"
    kb.row(types.InlineKeyboardButton(go, callback_data=_rcb(kind, coin, owner, pct, amt, "b" if ready else "s")),
           types.InlineKeyboardButton("✖", callback_data=_rcb(kind, coin, owner, pct, amt, "x")))
    return text, kb


async def _close(call):
    """✖ button: delete the message; if Telegram won't, strip it to 'Closed'."""
    await call.answer("Closed")
    try:
        await call.message.delete()
    except Exception as e:
        logging.info("couldn't delete button message (%s), editing instead", e)
        try:
            await call.message.edit_text("Closed.", reply_markup=None)
        except Exception:
            await call.message.edit_reply_markup(reply_markup=None)


async def _check_owner(call, owner, cmd):
    if str(call.from_user.id) != owner:
        await call.answer(f"These are someone else's buttons. Type /{cmd} for your own.", show_alert=True)
        return False
    return True


async def _edit(call, text, kb=None):
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        logging.debug("edit skipped: %s", e)


def _once(chat_id, message_id):
    """True the first time a confirm button is used on a message (double-tap guard)."""
    return bool(r.set(f"btnbuy_{chat_id}_{message_id}", "1", nx=True, ex=600))


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("s|"))
async def short_buttons(call: types.CallbackQuery):
    _, coin, owner, amt, act = call.data.split("|")
    if not await _check_owner(call, owner, "short"):
        return
    if act == "x":
        return await _close(call)
    chat_id = str(call.message.chat.id)
    if act == "b":
        locked, expires = gamecore.is_account_locked(r, chat_id, owner)
        if locked:
            return await call.answer(f"RED SHELL! No trading until {expires}.", show_alert=True)
        if not _once(chat_id, call.message.message_id):
            return await call.answer()
        spot = await _run(_price, coin)
        amount = _amount(_amount_text(amt), chat_id, owner)
        problem = _money_problem(amt, amount, chat_id, owner)
        if problem:
            r.delete(f"btnbuy_{chat_id}_{call.message.message_id}")
            return await call.answer(problem, show_alert=True)
        sh = d.open_short(r, chat_id, owner, coin, spot, amount, now=time.time()) if spot else {"error": "price"}
        if "error" in sh:
            r.delete(f"btnbuy_{chat_id}_{call.message.message_id}")
            reasons = {"balance": "Not enough cash.", "price": f"No price for {coin.upper()} right now."}
            return await call.answer(reasons.get(sh["error"], "Amount has to be more than 0."), show_alert=True)
        await call.answer("Shorted ✅")
        return await _edit(call, f"📉 #{sh['id']} SHORT {round_sense(sh['coins'])} {coin.upper()} @ {_usd(spot)} "
                                 f"with {_usd(amount)}. Auto-close at {_usd(sh['liquidation'])}. "
                                 f"Cover it from /positions.")
    await call.answer()
    try:
        text, kb = await _short_screen(coin, owner, amt, chat_id)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    await _edit(call, text, kb)


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("r|"))
async def order_buttons(call: types.CallbackQuery):
    _, code, coin, owner, pct, amt, act = call.data.split("|")
    kind = ORDER_KINDS[code]
    if not await _check_owner(call, owner, kind):
        return
    if act == "x":
        return await _close(call)
    chat_id, pct = str(call.message.chat.id), float(pct)
    if act == "b":
        locked, expires = gamecore.is_account_locked(r, chat_id, owner)
        if locked:
            return await call.answer(f"RED SHELL! No trading until {expires}.", show_alert=True)
        if not _once(chat_id, call.message.message_id):
            return await call.answer()
        spot = await _run(_price, coin)
        trigger = spot * (1 + pct / 100) if spot else 0
        if kind == "limitbuy":
            spend = _amount(_amount_text(amt), chat_id, owner)
            problem = _money_problem(amt, spend, chat_id, owner)
            if problem:
                r.delete(f"btnbuy_{chat_id}_{call.message.message_id}")
                return await call.answer(problem, show_alert=True)
            o = d.place_order(r, chat_id, owner, kind, coin, trigger, amount=spend, now=time.time())
        else:
            o = d.place_order(r, chat_id, owner, kind, coin, trigger, fraction=int(amt[1:]) / 100,
                              now=time.time())
        if "error" in o:
            r.delete(f"btnbuy_{chat_id}_{call.message.message_id}")
            reasons = {"balance": "Not enough cash.", "not_held": f"You don't hold any {coin.upper()} now.",
                       "price": f"No price for {coin.upper()} right now."}
            return await call.answer(reasons.get(o["error"], o["error"]), show_alert=True)
        await call.answer("Order placed ✅")
        return await _edit(call, f"⏳ #{o['id']} {kind} {coin.upper()} at {_usd(trigger)} placed. "
                                 f"Cancel it from /positions.")
    await call.answer()
    try:
        text, kb = await _order_screen(kind, coin, owner, pct, amt, chat_id)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    await _edit(call, text, kb)


MENU = [("📉 Put", "put"), ("📈 Call", "call"), ("🩳 Short", "short"),
        ("⏳ Limit buy", "limitbuy"), ("🎯 Limit sell", "limitsell"), ("🛑 Stop", "stop"),
        ("📋 My positions", "positions")]


@dp.message_handler(commands=['trade', 'menu'])
async def trade_menu(message: types.Message):
    owner = str(message.from_user.id)
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(*[types.InlineKeyboardButton(t, callback_data=f"m|{owner}|{w}") for t, w in MENU])
    kb.row(types.InlineKeyboardButton("✖ Close", callback_data=f"m|{owner}|x"))
    await message.reply("What do you fancy?", reply_markup=kb)


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("m|"))
async def menu_buttons(call: types.CallbackQuery):
    _, owner, what = call.data.split("|")
    if not await _check_owner(call, owner, "trade"):
        return
    chat_id = str(call.message.chat.id)
    await call.answer()
    if what in ("put", "call", "short", "limitbuy") and _broke(chat_id, owner):
        return await _edit(call, NO_CASH, _close_only(f"m|{owner}|x"))
    if what == "x":
        return await _close(call)
    if what in ("put", "call"):
        return await _edit(call, f"{'📉' if what == 'put' else '📈'} {what.upper()} on which coin?",
                           _coin_keyboard(what, owner))
    if what == "short":
        return await _edit(call, "📉 SHORT which coin?", _coin_buttons(lambda c: _scb(c, owner, "0", "s"), close_cb=_scb("x", owner, "0", "x")))
    if what in ORDER_CODES:
        text, kb = await _order_coin_picker(what, chat_id, owner)
        return await _edit(call, text, kb)
    if what == "positions":
        text, kb = await _positions_view(chat_id, owner)
        return await _edit(call, text, kb)


# ---------- settlement loop ----------

def _describe(e, who=""):
    who = (who + " ") if who else ""
    sign = lambda x: ("+" if x >= 0 else "-") + _usd(abs(x))
    t = e["type"]
    if t == "option_expired":
        if e["payout"] > 0:
            return (f"💰 {who}#{e['id']} {e['kind'].upper()} {e['coin'].upper()} @ {_usd(e['strike'])} "
                    f"expired in the money at {_usd(e['price'])}: paid out {_usd(e['payout'])} ({sign(e['pnl'])})")
        return (f"🫠 {who}#{e['id']} {e['kind'].upper()} {e['coin'].upper()} @ {_usd(e['strike'])} "
                f"expired worthless at {_usd(e['price'])} ({sign(e['pnl'])})")
    if t == "option_sold":
        return (f"💵 {who}#{e['id']} sold the {e['kind'].upper()} {e['coin'].upper()} @ {_usd(e['strike'])} "
                f"early for {_usd(e['proceeds'])} ({sign(e['pnl'])})")
    if t == "option_expiring":
        side = "in the money" if e["payout_now"] > 0 else "out of the money"
        pays = f"pays {_usd(e['payout_now'])} if it ended now" if e["payout_now"] > 0 else \
            f"pays nothing unless {e['coin'].upper()} gets {'below' if e['kind'] == 'put' else 'above'} {_usd(e['strike'])}"
        return (f"⏳ {who}#{e['id']} {e['kind'].upper()} {e['coin'].upper()} @ {_usd(e['strike'])} expires in "
                f"{e['hours']:.0f}h. {e['coin'].upper()} is {_usd(e['price'])}, {side}: {pays}. "
                f"Paid {_usd(e['paid'])}. Sell it early from /positions.")
    if t == "short_liquidated":
        return (f"💥 {who}#{e['id']} SHORT {e['coin'].upper()} LIQUIDATED at {_usd(e['price'])} "
                f"({sign(e['pnl'])})")
    if t == "short_closed":
        return f"✅ {who}#{e['id']} covered {e['coin'].upper()} at {_usd(e['price'])}: {sign(e['pnl'])}"
    if t == "order_filled":
        if e["kind"] == "limitbuy":
            return (f"🛒 {who}#{e['id']} limit buy filled: {round_sense(e['coins'])} {e['coin'].upper()} "
                    f"at {_usd(e['price'])}")
        label = "stop" if e["kind"] == "stop" else "limit sell"
        return (f"🔔 {who}#{e['id']} {label} filled: sold {round_sense(e['coins'])} {e['coin'].upper()} "
                f"at {_usd(e['price'])} ({sign(e['pnl'])})")
    if t == "order_dropped":
        return f"🗑 {who}#{e['id']} {e['kind']} on {e['coin'].upper()} dropped: nothing left to sell"
    if t == "no_price":
        return f"No price for {e['coin'].upper()} right now, try again shortly."
    return str(e)


async def _name(chat_id, user_id):
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return html.escape(member.user.first_name or "someone")
    except Exception:
        return "someone"


async def settle_all():
    """One pass over every player with options, shorts or orders."""
    cache = {}

    def price(coin):
        if coin not in cache:
            cache[coin] = _price(coin)
        return cache[coin]

    keys = [k.decode() if isinstance(k, bytes) else k for k in r.scan_iter(d.deriv_pattern())]
    for key in keys:
        chat_id, user_id = key[len("Deriv_"):].rsplit("_", 1)
        try:
            events = await _run(d.process, r, chat_id, user_id, price, time.time())
        except Exception as e:
            logging.error("settle %s failed: %s", key, e)
            continue
        if events:
            who = await _name(chat_id, user_id)
            await bot.send_message(chat_id, "\n".join(_describe(e, who) for e in events))


async def trading_loop():
    await asyncio.sleep(45)
    while True:
        try:
            await settle_all()
        except Exception as e:
            logging.error("trading loop: %s", e)
        await asyncio.sleep(CHECK_EVERY_SECONDS)
