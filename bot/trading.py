"""Options, shorts and limit/stop orders: Telegram commands and the settlement loop.
Rules live in derivcore.py (tested).

Imported first in bot.py: older handlers match regexes anywhere in the text (one
grabs any command containing '$'), so these exact commands must be registered
before them. Keep this module free of imports that register handlers.

  /put btc [-5%|65000] [3d] [$200|25%]   no amount = just a quote
  /call btc [+5%|80000] [3d] [$200|25%]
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

async def _option(message, kind):
    g = await _guard(message)
    if g is None:
        return
    chat_id, user_id, args = g
    if not args:
        ex = "-10%" if kind == "put" else "+10%"
        return await message.reply(f"/{kind} COIN [strike] [days] [amount]\n"
                                   f"e.g. /{kind} btc {ex} 3d 200  (no amount = quote)")
    coin = args[0].lower()
    try:
        spot = await _run(_price, coin)
        if not spot:
            return await message.reply(f"No price for {coin.upper()} right now.")
        strike = d.parse_strike(args[1] if len(args) > 1 else None, spot, kind)
        days = d.parse_days(args[2] if len(args) > 2 else None)
        vol = await _run(_vol, coin)
        premium, _ = d.quote(kind, spot, strike, days, vol)
        if len(args) < 4:
            word = "below" if kind == "put" else "above"
            return await message.reply(
                f"{kind.upper()} {coin.upper()} strike {_usd(strike)} ({(strike / spot - 1) * 100:+.1f}%), "
                f"{days}d. Now {_usd(spot)}, vol {vol:.0%}.\n"
                f"Premium {_usd(premium)} per coin. Pays the difference per coin if {coin.upper()} "
                f"is {word} {_usd(strike)} at expiry; otherwise you lose the premium.\n"
                f"Buy: /{kind} {coin} {args[1] if len(args) > 1 else ''} {days}d 200".replace("  ", " "))
        spend = _amount(args[3], chat_id, user_id)
    except ValueError as e:
        return await message.reply(f"Didn't get that: {e}")
    c = d.open_option(r, chat_id, user_id, kind, coin, spot, strike, days, spend, vol, now=time.time())
    if "error" in c:
        reasons = {"balance": "Not enough cash.", "worthless": "That strike is too far away to price.",
                   "amount": "Amount has to be more than 0."}
        return await message.reply(reasons.get(c["error"], c["error"]))
    await message.reply(
        f"📜 #{c['id']} {kind.upper()} {round_sense(c['qty'])} {coin.upper()} @ {_usd(strike)}, "
        f"expires in {days}d. Paid {_usd(spend)} ({_usd(c['edge'])} house edge to Free Parking). "
        f"Cash {_usd(c['balance'])}.")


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
