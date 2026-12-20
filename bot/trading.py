"""Options, shorts and limit/stop orders: Telegram commands and the settlement loop.
Rules live in derivcore.py (tested).

Imported first in bot.py: older handlers match regexes anywhere in the text (one
grabs any command containing '$'), so these exact commands must be registered
before them. Keep this module free of imports that register handlers.

  /put xrp -3% 3d 1000   any order; /put or /put xrp alone gives a quote with buttons
  /call btc +10% 7d 25%
  /short sol 200|25%          /cover sol | /cover 7
  /limitbuy btc 60000 200|25% /limitsell btc 80000 [50%]   /stop btc 55000 [100%]
  /positions                  /cancelorder 7   (orders only)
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
    try:
        return d.annual_vol(daily_closes(coin))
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
    return kb


def _quote_text(kind, coin, spot, strike, days, vol, premium, spend=None):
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
    if not args:
        return await message.reply(f"{'📉' if kind == 'put' else '📈'} {kind.upper()} on which coin? "
                                   f"(or type /{kind} xrp -5% 3d 250)",
                                   reply_markup=_coin_keyboard(kind, user_id))
    coin = args[0].lower()
    try:
        spot, vol = await _market(coin)
        a = d.parse_option_args(args[1:], spot, kind)
        premium, _ = d.quote(kind, spot, a["strike"], a["days"], vol)
        if a["amount"] is None:
            pct = a["pct"] if a["pct"] in STRIKES else round(a["pct"], 1)
            return await message.reply(_quote_text(kind, coin, spot, a["strike"], a["days"], vol, premium),
                                       parse_mode="HTML",
                                       reply_markup=_keyboard(kind, coin, user_id, pct, a["days"], "0"))
        spend = _amount(a["amount"], chat_id, user_id)
    except ValueError as e:
        return await message.reply(f"Didn't get that: {e}\ne.g. /{kind} {coin} -5% 3d 250, or /{kind} {coin} for buttons")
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
        await call.answer("Closed")
        return await call.message.delete()
    chat_id = str(call.message.chat.id)
    pct, days = float(pct), int(days)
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
        ok, text = _buy_option(chat_id, owner, kind, coin, spot, strike, days, spend, vol)
        if not ok:
            r.delete(f"optbuy_{chat_id}_{call.message.message_id}")
            return await call.answer(text, show_alert=True)
        await call.answer("Bought ✅")
        return await call.message.edit_text(text)
    spend = _amount(_amount_text(amt), chat_id, owner) if amt != "0" else None
    await call.answer()
    try:
        await call.message.edit_text(_quote_text(kind, coin, spot, strike, days, vol, premium, spend),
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
    if len(args) < 2:
        return await message.reply("/short COIN AMOUNT  e.g. /short sol 200  or  /short sol 25%\n"
                                   f"Profit if it falls; liquidated if it rises {d.LIQUIDATION:.0%}.")
    coin = args[0].lower()
    try:
        amount = _amount(args[1], chat_id, user_id)
    except ValueError:
        return await message.reply("Amount like 200 or 25%")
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
    if len(args) < need:
        return await message.reply(usage)
    coin = args[0].lower()
    try:
        trigger = float(args[1].replace(",", "").lstrip("$"))
        if kind == "limitbuy":
            o = d.place_order(r, chat_id, user_id, kind, coin, trigger,
                              amount=_amount(args[2], chat_id, user_id), now=time.time())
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

@dp.message_handler(commands=['positions', 'pos'])
async def positions(message: types.Message):
    chat_id, user_id = str(message.chat.id), str(message.from_user.id)
    book = d.load(r, chat_id, user_id)
    if not (book["options"] or book["shorts"] or book["orders"]):
        return await message.reply("No options, shorts or orders. " + HELP)
    coins = {x["coin"] for part in ("options", "shorts", "orders") for x in book[part]}
    prices = {}
    for c in coins:
        prices[c] = await _run(_price, c)
    now = time.time()
    lines = []
    for c in book["options"]:
        p = prices.get(c["coin"]) or 0
        left = max(0, c["expires"] - now) / 3600
        worth = d.option_payoff(c, p) if p else 0
        lines.append(f"📜 #{c['id']} {c['kind'].upper()} {c['coin'].upper()} @ {_usd(c['strike'])} "
                     f"x{round_sense(c['qty'])} · now {_usd(p)} · worth {_usd(worth)} of {_usd(c['paid'])} "
                     f"· {left:.0f}h left")
    for s in book["shorts"]:
        p = prices.get(s["coin"]) or 0
        pnl = d.short_pnl(s, p) if p else 0
        lines.append(f"📉 #{s['id']} SHORT {s['coin'].upper()} from {_usd(s['entry'])} · now {_usd(p)} "
                     f"· P&L {'+' if pnl >= 0 else '-'}{_usd(abs(pnl))} · liq {_usd(s['liquidation'])}")
    for o in book["orders"]:
        lines.append(f"⏳ #{o['id']} {o['kind']} {o['coin'].upper()} @ {_usd(o['trigger'])} "
                     f"· now {_usd(prices.get(o['coin']) or 0)}")
    await message.reply("\n".join(lines))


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
