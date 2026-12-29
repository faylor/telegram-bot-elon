"""DoomBot 👿📉: MoonBot's evil twin. Takes the opposite side of every MoonBot trade.

  MoonBot buys a coin       -> DoomBot shorts it with the same stake
  MoonBot sells it all      -> DoomBot covers that short (half-sells leave it open)
  MoonBot shorts (Shark)    -> DoomBot buys the coin
  MoonBot covers            -> DoomBot sells it
  MoonBot buys a put        -> DoomBot buys a call the same distance above, same days

It's a virtual player: no Telegram account, a fixed negative player id that can't
clash with real users (Telegram user ids are positive). bot.get_chat_member is
wrapped so the ladder, recaps and settlement messages show its name.
It starts with as much as MoonBot is worth at that moment, for a fair head-to-head.
Stakes match MoonBot's in dollars, capped by DoomBot's cash. Settlement, liquidation
and option expiry run through the normal 5-minute trading loop.

/doombot shows its bag; /doombot off|on per chat; /doombot match sets its cash so
its total equals MoonBot's (positions kept).
"""
import asyncio
import json
import logging
import time

from aiogram import types

from .bot import bot, dp, r
from .keys import FEE, PRICES_IN, SCORE_KEY
from . import gamecore
from . import derivcore
from .prices import round_sense
from .trading import _price, _vol

DOOM_ID = "-6660666"
DOOM_NAME = "DoomBot 👿📉"
STATE_KEY = "{chat_id}_doombot_state"

_real_get_chat_member = bot.get_chat_member


async def _get_chat_member(chat_id, user_id, *args, **kwargs):
    if str(user_id) == DOOM_ID:
        user = types.User(id=int(DOOM_ID), is_bot=True, first_name="DoomBot")
        return types.ChatMember(user=user, status="member")
    return await _real_get_chat_member(chat_id, user_id, *args, **kwargs)


bot.get_chat_member = _get_chat_member


def _state(chat_id):
    raw = r.get(STATE_KEY.format(chat_id=chat_id))
    try:
        return json.loads(raw) if raw is not None else {}
    except ValueError:
        return {}


def _save(chat_id, state):
    r.set(STATE_KEY.format(chat_id=chat_id), json.dumps(state))


def enabled(chat_id):
    return _state(chat_id).get("on", True)


def ensure_bag(chat_id, starting):
    """Create DoomBot's bag the first time, with `starting` cash (MoonBot's worth)."""
    key = SCORE_KEY.format(chat_id=str(chat_id), user_id=DOOM_ID)
    if r.get(key) is None:
        r.set(key, json.dumps({"live": 0, PRICES_IN.lower(): round(float(starting), 2), "trades": 0}))
        return True
    return False


def has_bag(chat_id):
    return r.get(SCORE_KEY.format(chat_id=str(chat_id), user_id=DOOM_ID)) is not None


def player_worth(chat_id, user_id):
    """Cash + coins at today's price + options/shorts/orders, as on the ladder."""
    chat_id, user_id = str(chat_id), str(user_id)
    _, cash, _ = gamecore.get_user_bag_score(r, chat_id, user_id)
    coins = sum(float(pos["coins"]) * (_price(c) or 0) for c, pos in gamecore.list_positions(r, chat_id, user_id))
    return float(cash or 0) + coins + derivcore.value(r, chat_id, user_id, _price, vol_fn=_vol, now=time.time())


def match(chat_id, moon_id):
    """Top DoomBot's cash up (or down) so its total equals MoonBot's. Returns
    (moon total, doom total before, doom total after)."""
    chat_id = str(chat_id)
    moon = player_worth(chat_id, moon_id)
    ensure_bag(chat_id, moon)
    before = player_worth(chat_id, DOOM_ID)
    key = SCORE_KEY.format(chat_id=chat_id, user_id=DOOM_ID)
    js = json.loads(r.get(key))
    cash = float(js[PRICES_IN.lower()])
    js[PRICES_IN.lower()] = round(max(0.0, cash + moon - before), 2)
    r.set(key, json.dumps(js))
    return moon, before, player_worth(chat_id, DOOM_ID)


def _cash(chat_id):
    _, cash, _ = gamecore.get_user_bag_score(r, str(chat_id), DOOM_ID)
    return float(cash or 0)


async def _say(chat_id, text):
    await bot.send_message(chat_id, f"{DOOM_NAME}: {text}", parse_mode="HTML")


async def mirror(chat_id, kind, coin, amount=0.0, price=None, days=3, strike_pct=10.0, moon_worth=None):
    """Called by MoonBot after each of its trades. Never raises."""
    chat_id = str(chat_id)
    try:
        if not enabled(chat_id):
            return
        if not has_bag(chat_id):
            if moon_worth is None:
                return  # never start with the default new-player bag: wait for MoonBot's worth
            ensure_bag(chat_id, moon_worth)
            await _say(chat_id, f"I'm awake. Starting with {round_sense(moon_worth)} {PRICES_IN}, same as "
                                "MoonBot. Whatever it does, I do the opposite. 😈")
        locked, _ = gamecore.is_account_locked(r, chat_id, DOOM_ID)
        if locked:
            return
        loop = asyncio.get_event_loop()
        price = price or await loop.run_in_executor(None, _price, coin)
        if not price:
            return
        now = time.time()
        sym = coin.upper()
        if kind == "buy":
            stake = min(amount, _cash(chat_id) / (1 + FEE))   # a short also pays the fee on top
            if stake < 1:
                return
            sh = derivcore.open_short(r, chat_id, DOOM_ID, coin, price, stake, now=now)
            if "error" not in sh:
                await _say(chat_id, f"MoonBot bought {sym}? I'm <b>shorting</b> it. {round_sense(stake)} {PRICES_IN} "
                                    f"@ {round_sense(price)} says it dumps. 📉")
        elif kind == "sell":
            events = derivcore.cover(r, chat_id, DOOM_ID, lambda c: price if c == coin else _price(c), coin)
            for e in events:
                if e["type"] == "short_closed":
                    await _say(chat_id, f"Covered my {sym} short @ {round_sense(e['price'])}: "
                                        f"{'+' if e['pnl'] >= 0 else ''}{round_sense(e['pnl'])} {PRICES_IN} "
                                        f"{'😈' if e['pnl'] >= 0 else '😤'}")
        elif kind == "short":
            stake = min(amount, _cash(chat_id))
            if stake < 1 or gamecore.buy(r, chat_id, DOOM_ID, coin, stake, price) is None:
                return
            await _say(chat_id, f"MoonBot shorted {sym}? I'm <b>buying</b> it. {round_sense(stake)} {PRICES_IN} "
                                f"@ {round_sense(price)}. 🚀")
        elif kind == "cover":
            pos = gamecore.get_position(r, chat_id, coin, DOOM_ID)
            if pos is None:
                return
            sold = gamecore.sell(r, chat_id, DOOM_ID, coin, float(pos["coins"]), price,
                                 buy_price=float(pos.get(PRICES_IN.lower()) or 0))
            if "error" not in sold:
                gamecore.update_parking(r, chat_id, sold["fee"])
                await _say(chat_id, f"Sold my {sym} @ {round_sense(price)}: "
                                    f"{'+' if sold['profit_or_loss'] >= 0 else ''}{round_sense(sold['profit_or_loss'])} "
                                    f"{PRICES_IN}.")
        elif kind == "put":
            stake = min(amount, _cash(chat_id))
            if stake < 1:
                return
            strike = price * (1 + strike_pct / 100)
            vol = await loop.run_in_executor(None, _vol, coin)
            c = derivcore.open_option(r, chat_id, DOOM_ID, "call", coin, price, strike, days, stake,
                                      vol, now=now)
            if "error" not in c:
                await _say(chat_id, f"MoonBot thinks {sym} dumps? I bought a <b>CALL</b> @ {round_sense(strike)} "
                                    f"for {round_sense(stake)} {PRICES_IN}, {days} days. 🚀")
    except Exception as e:
        logging.error("DoomBot mirror %s %s failed: %s", kind, coin, e)


@dp.message_handler(commands=['doombot', 'doom'])
async def doom_status(message: types.Message):
    chat_id = str(message.chat.id)
    arg = message.get_args().strip().lower()
    if arg in ("match", "even", "reset"):
        me = await bot.get_me()
        loop = asyncio.get_event_loop()
        moon, before, after = await loop.run_in_executor(None, match, chat_id, me.id)
        return await message.reply(f"⚖️ Evened up: MoonBot is worth {round_sense(moon)} {PRICES_IN}, so "
                                   f"{DOOM_NAME} went from {round_sense(before)} to {round_sense(after)} "
                                   f"(cash adjusted, positions kept). May the better bot win.")
    if arg in ("off", "on"):
        state = _state(chat_id)
        state["on"] = arg == "on"
        _save(chat_id, state)
        return await message.reply(f"{DOOM_NAME} is {'back. 😈' if arg == 'on' else 'asleep. For now.'}")
    if r.get(SCORE_KEY.format(chat_id=chat_id, user_id=DOOM_ID)) is None:
        return await message.reply(f"{DOOM_NAME} hasn't woken up here yet. It joins on MoonBot's next trade "
                                   f"(/robotgo to hurry it).")
    _, cash, trades = gamecore.get_user_bag_score(r, chat_id, DOOM_ID)
    lines = [f"<b>{DOOM_NAME}</b> · does the opposite of MoonBot"
             + ("" if enabled(chat_id) else " (asleep: /doombot on)")]
    coins_value = 0.0
    for coin, pos in gamecore.list_positions(r, chat_id, DOOM_ID):
        p = _price(coin)
        buy = float(pos.get(PRICES_IN.lower()) or 0)
        coins_value += float(pos["coins"]) * p
        lines.append(f"Holding {coin.upper()} from {round_sense(buy)} → {round_sense(p)} "
                     f"({(p / buy - 1) * 100 if buy and p else 0:+.1f}%)")
    book = derivcore.load(r, chat_id, DOOM_ID)
    for s in book["shorts"]:
        p = _price(s["coin"])
        lines.append(f"📉 Short {s['coin'].upper()} from {round_sense(s['entry'])} → {round_sense(p)} "
                     f"(P&L {round_sense(derivcore.short_pnl(s, p)) if p else '?'})")
    for c in book["options"]:
        lines.append(f"📜 {c['kind'].upper()} {c['coin'].upper()} @ {round_sense(c['strike'])} (paid {round_sense(c['paid'])})")
    deriv = derivcore.value(r, chat_id, DOOM_ID, _price, vol_fn=_vol, now=time.time())
    total = float(cash) + coins_value + deriv
    lines.append(f"Bag: {round_sense(cash)} cash + {round_sense(coins_value)} coins + {round_sense(deriv)} "
                 f"shorts/options = <b>{round_sense(total)}</b> {PRICES_IN} · trades {trades}")
    await message.reply("\n".join(lines), parse_mode="HTML")


def is_doom(user_id):
    return str(user_id) == DOOM_ID


__all__ = ["mirror", "DOOM_ID", "DOOM_NAME", "is_doom"]
