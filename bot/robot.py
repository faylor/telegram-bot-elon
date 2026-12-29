"""MoonBot: a robot player in the bags game.

The bot itself plays (its own Telegram user id is the player id), so it appears
on /ladder, obeys the same rules (starting bag, MAX_TRADES, fees, red-shell
locks) and can be hit by everyone's power cards.

Strategy (momentum + personality):
  * When it has no coin, every ROBOT_INTERVAL_HOURS it takes the top 5 24h gainers
    among the top ~150 coins by market cap that the game can price, and asks an
    LLM (in character as MoonBot) to pick one and say why. It buys with its whole
    bag. If the LLM is unavailable it just takes the top gainer.
  * While holding, it checks every few minutes and sells everything at
    +ROBOT_TAKE_PROFIT % or -ROBOT_STOP_LOSS %, or after ROBOT_MAX_HOLD_HOURS.
  * Trades are announced in the game chat after they happen (no front-running).

Settings (env vars, all optional):
  ROBOT_ENABLED (default "1"), ROBOT_INTERVAL_HOURS (4), ROBOT_TAKE_PROFIT (10),
  ROBOT_STOP_LOSS (5), ROBOT_MAX_HOLD_HOURS (48), MOONBOT_MODEL.
  LLM, first one configured wins:
    MOONBOT_API_KEY + MOONBOT_BASE_URL + MOONBOT_MODEL: any OpenAI-compatible
      endpoint, e.g. free tiers on Groq (https://api.groq.com/openai/v1),
      OpenRouter (https://openrouter.ai/api/v1) or Gemini
      (https://generativelanguage.googleapis.com/v1beta/openai)
    ANTHROPIC_API_KEY: Claude (default model claude-haiku-5-5)
    OPENAI: OpenAI (default model gpt-4o-mini)
  Also uses WALLET_GAME_CHAT_ID.

Levels (/robotlevel, per chat; ROBOT_LEVEL sets the starting one, default 2):
  1 Rookie  the strategy above
  2 Pro     trend + RSI entries, 2 positions, half off at +8%, trailing stop,
            cash when BTC trends down (rules in robotcore.py)
  3 Shark   Pro with 3 positions, tighter stops, shorts and puts

Commands: /robot (status), /robotgo (make it decide now), /robotlevel.
"""
import asyncio
import json
import logging
import os
import time

import requests
from aiogram import types

from .bot import bot, dp, r
from .settings import WALLET_GAME_CHAT_ID, SCORE_KEY, PRICES_IN, MAX_TRADES, FEE
from . import llm
from .prices import get_bn_price, round_sense
from .virtualwallet import (get_user_bag_score, is_account_locked,
                            update_parking, get_users_live_value)
from . import gamecore
from . import derivcore
from .trading import _vol, _price
from . import robotcore as rc
from . import chartcore
from . import doombot
import datetime
import html
import random
from zoneinfo import ZoneInfo

ROBOT_NAME = "MoonBot 🤖🚀"
ENABLED = os.environ.get("ROBOT_ENABLED", "1") not in ("0", "false", "False", "")
INTERVAL_HOURS = float(os.environ.get("ROBOT_INTERVAL_HOURS", "4"))
TAKE_PROFIT = float(os.environ.get("ROBOT_TAKE_PROFIT", "10"))
STOP_LOSS = float(os.environ.get("ROBOT_STOP_LOSS", "5"))
MAX_HOLD_HOURS = float(os.environ.get("ROBOT_MAX_HOLD_HOURS", "48"))
CHECK_EVERY_SECONDS = 300
# Puts on overextended pumps: if a top gainer is up this much in 24h, MoonBot may
# bet on a pullback with a slice of its cash before making its normal pick.
PUT_PUMP_PCT = float(os.environ.get("ROBOT_PUT_PUMP", "25"))
PUT_CHANCE = float(os.environ.get("ROBOT_PUT_CHANCE", "0.5"))
PUT_CASH_SHARE = 0.10
RECAP_HOUR = int(os.environ.get("ROBOT_RECAP_HOUR", "18"))   # Europe/London
LONDON = ZoneInfo("Europe/London")

START_LEVEL = int(os.environ.get("ROBOT_LEVEL", str(rc.DEFAULT_LEVEL)))
MAJORS = ["btc", "eth", "sol", "bnb", "xrp", "ada", "doge", "avax", "link", "dot", "sui", "ltc"]

STATE_KEY = "{chat_id}_robot_state"
STABLES = {"usdt", "usdc", "busd", "dai", "tusd", "fdusd", "usdd", "usde", "pyusd",
           "usdp", "gusd", "eur", "eurc", "wbtc", "weth", "steth", "wsteth", "frax"}

_robot_id = None


async def robot_id():
    global _robot_id
    if _robot_id is None:
        me = await bot.get_me()
        _robot_id = str(me.id)
    return _robot_id


def _state(chat_id):
    raw = r.get(STATE_KEY.format(chat_id=chat_id))
    if raw is None:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def _save_state(chat_id, state):
    r.set(STATE_KEY.format(chat_id=chat_id), json.dumps(state))


def _holding_key(chat_id, coin, user_id):
    return "At_" + chat_id + "_" + coin + "_" + user_id


def _current_holding(chat_id, user_id):
    """Return (coin, coins, buy_price) for the robot's open position, or None."""
    for key in r.scan_iter("At_" + chat_id + "_*_" + user_id):
        key = key.decode("utf-8")
        coin = key.replace("At_" + chat_id + "_", "").replace("_" + user_id, "")
        raw = r.get(key)
        if raw is None:
            continue
        try:
            js = json.loads(raw.decode("utf-8"))
            return coin, float(js["coins"]), float(js[PRICES_IN.lower()])
        except Exception:
            continue
    return None


# ---------- picking a coin ----------

def _top_gainers(limit=5):
    """Top 24h gainers among the top ~150 coins by market cap that Binance can price."""
    url = "https://api.coingecko.com/api/v3/coins/markets"
    params = {"vs_currency": "usd", "order": "market_cap_desc", "per_page": 150, "page": 1,
              "price_change_percentage": "24h"}
    resp = requests.get(url, params=params, timeout=20)
    resp.raise_for_status()
    coins = [c for c in resp.json()
             if c.get("symbol", "").lower() not in STABLES
             and (c.get("price_change_percentage_24h") or 0) > 0]
    coins.sort(key=lambda c: c.get("price_change_percentage_24h") or 0, reverse=True)
    picks = []
    for c in coins:
        sym = c["symbol"].lower()
        price = get_bn_price(sym, PRICES_IN)
        if price and float(price) > 0:
            picks.append({"symbol": sym, "name": c.get("name", sym.upper()),
                          "change_24h": round(c.get("price_change_percentage_24h") or 0, 1),
                          "price": float(price)})
        if len(picks) >= limit:
            break
    return picks


def _ask_moonbot(candidates):
    """Ask the LLM to pick one candidate and explain in character. Returns (symbol, line)."""
    listing = "\n".join(f"- {c['symbol'].upper()} ({c['name']}): +{c['change_24h']}% in 24h"
                        for c in candidates)
    system = ("You are MoonBot, a cocky, funny robot crypto trader in a friendly Telegram "
              "paper-trading game. You speak as yourself (a robot), never as any real person. "
              "Keep it light, cheeky and short; no financial advice disclaimers needed, it's play money.")
    user = ("These are today's top gainers you are allowed to buy:\n" + listing +
            "\n\nPick exactly ONE. Reply with JSON only: "
            '{"coin": "<symbol from the list>", "line": "<one or two sentences of trash talk '
            'explaining your pick, max 200 characters>"}')
    return _parse_pick(llm.chat(system, user, max_tokens=200, temperature=0.9), candidates)


def _parse_pick(text, candidates):
    start, end = text.find("{"), text.rfind("}")
    js = json.loads(text[start:end + 1])
    symbol = str(js.get("coin", "")).lower().strip()
    allowed = {c["symbol"] for c in candidates}
    if symbol not in allowed:
        raise ValueError("LLM picked something off the list: " + symbol)
    return symbol, str(js.get("line", "")).strip()[:300]


# ---------- trading (same bookkeeping as /grab and /dump) ----------

async def _buy(chat_id, user_id, symbol, price, line, spend=None, exits=None):
    _, usd, trades = get_user_bag_score(chat_id, user_id)
    if usd is None or usd <= 1:
        return None
    if trades >= MAX_TRADES:
        await bot.send_message(chat_id, f"{ROBOT_NAME}: out of trades. Even robots have limits. 😤")
        return None
    spend = min(float(usd), spend) if spend else float(usd)
    worth = float(usd) + float(get_users_live_value(chat_id, user_id) or 0)   # before buying, for DoomBot
    bought = gamecore.buy(r, chat_id, user_id, symbol, spend, price)
    if bought is None:
        return None
    trades_count = bought["trades"]
    position = gamecore.get_position(r, chat_id, symbol, user_id)
    position["bought_at"] = time.time()  # for the 48h time-out
    r.set(_holding_key(chat_id, symbol, user_id), json.dumps(position))
    text = (f"{ROBOT_NAME} grabbed <b>{symbol.upper()}</b> @ {round_sense(price)} {PRICES_IN}\n"
            f"Spent {round_sense(spend)} {PRICES_IN} · trades used {trades_count}\n"
            f"<i>{html.escape(line)}</i>\n"
            + (exits or f"Selling at +{TAKE_PROFIT:g}% or -{STOP_LOSS:g}%. Catch me if you can."))
    await bot.send_message(chat_id, text, parse_mode="HTML")
    await doombot.mirror(chat_id, "buy", symbol, spend, price, moon_worth=worth)
    return True


async def _worth(chat_id, user_id):
    """MoonBot's total, for DoomBot's starting bag."""
    return await asyncio.get_event_loop().run_in_executor(None, doombot.player_worth, chat_id, user_id)


async def _sell(chat_id, user_id, symbol, coins, buy_price, price, reason):
    sold = gamecore.sell(r, chat_id, user_id, symbol, coins, price, buy_price=buy_price)
    if "error" in sold:
        logging.warning("MoonBot sell failed: %s", sold["error"])
        return None
    fee, new_balance, trades_count = sold["fee"], sold["new_balance"], sold["trades"]
    if fee > 0:
        update_parking(chat_id, fee)
    pnl = sold["profit_or_loss"]
    pct = (price / buy_price - 1) * 100 if buy_price else 0
    mood = {"profit": "🚀 Too easy, meatbags.",
            "stop": "🔻 Tactical retreat. I meant to do that.",
            "time": "⏰ Got bored. Moving on.",
            "half": "💰 Banking half. The rest rides with a trailing stop.",
            "trail": "🪂 Trailing stop. Profits locked, humans."}.get(reason, "")
    text = (f"{ROBOT_NAME} dumped <b>{symbol.upper()}</b> @ {round_sense(price)} {PRICES_IN} "
            f"({pct:+.1f}%)\n"
            f"{'Profit' if pnl >= 0 else 'Loss'}: {round_sense(pnl)} {PRICES_IN} · "
            f"bag now {round_sense(new_balance)} {PRICES_IN} · trades used {trades_count}\n{mood}")
    await bot.send_message(chat_id, text, parse_mode="HTML")
    if reason != "half":
        await doombot.mirror(chat_id, "sell", symbol, price=price, moon_worth=await _worth(chat_id, user_id))
    return True


async def robot_step(chat_id, force_pick=False):
    """One decision: maybe sell the open position, maybe buy a new one."""
    loop = asyncio.get_event_loop()
    user_id = await robot_id()
    get_user_bag_score(chat_id, user_id)  # makes sure MoonBot has a bag (starts like everyone else)
    state = _state(chat_id)

    locked, expires = is_account_locked(chat_id, user_id)
    if locked:
        if not state.get("whined_lock"):
            await bot.send_message(chat_id, f"{ROBOT_NAME}: RED SHELLED?! Who did this. I'll be back after {expires}. 🤬")
            state["whined_lock"] = True
            _save_state(chat_id, state)
        return
    state["whined_lock"] = False

    level = int(state.get("level", START_LEVEL))
    if level != 1:
        return await _pro_step(chat_id, user_id, state, rc.level_cfg(level), force_pick)

    holding = _current_holding(chat_id, user_id)
    now = time.time()
    if holding is not None:
        symbol, coins, buy_price = holding
        price = await loop.run_in_executor(None, get_bn_price, symbol, PRICES_IN)
        if not price or float(price) <= 0 or not buy_price:
            return
        price = float(price)
        change = (price / buy_price - 1) * 100
        held_hours = (now - float(state.get("bought_at", now))) / 3600
        reason = None
        if change >= TAKE_PROFIT:
            reason = "profit"
        elif change <= -STOP_LOSS:
            reason = "stop"
        elif held_hours >= MAX_HOLD_HOURS:
            reason = "time"
        if reason:
            if await _sell(chat_id, user_id, symbol, coins, buy_price, price, reason):
                state["last_trade"] = now
                _save_state(chat_id, state)
        return

    if not force_pick and now - float(state.get("last_trade", 0)) < INTERVAL_HOURS * 3600:
        return

    candidates = await loop.run_in_executor(None, _top_gainers, 5)
    if not candidates:
        return
    try:
        symbol, line = await loop.run_in_executor(None, _ask_moonbot, candidates)
    except Exception as e:
        logging.warning("MoonBot LLM pick failed, using top gainer: " + str(e))
        symbol = candidates[0]["symbol"]
        line = f"Biggest pump on the board (+{candidates[0]['change_24h']}%). Numbers don't lie, humans do."
    price = next(c["price"] for c in candidates if c["symbol"] == symbol)
    await _maybe_put(chat_id, user_id, candidates, symbol)
    if await _buy(chat_id, user_id, symbol, price, line):
        state["last_trade"] = now
        state["bought_at"] = now
        _save_state(chat_id, state)


# ---------- levels 2 and 3 ----------

def _candles(coin):
    """1h candles with indicators, or None if Binance can't price it."""
    try:
        return rc.assess(chartcore.indicators(chartcore.fetch(coin, "usdt", "1h", 120)))
    except Exception as e:
        logging.info("MoonBot: no candles for %s: %s", coin, e)
        return None


def _universe(movers=15, losers=False):
    """Majors plus the day's top movers among the top 150 coins (gainers, or losers for shorts)."""
    url = "https://api.coingecko.com/api/v3/coins/markets"
    params = {"vs_currency": "usd", "order": "market_cap_desc", "per_page": 150, "page": 1,
              "price_change_percentage": "24h"}
    try:
        resp = requests.get(url, params=params, timeout=20)
        resp.raise_for_status()
        coins = [c for c in resp.json() if c.get("symbol", "").lower() not in STABLES]
    except Exception as e:
        logging.warning("MoonBot universe fallback to majors: %s", e)
        coins = []
    chg = lambda c: c.get("price_change_percentage_24h") or 0
    coins.sort(key=chg, reverse=not losers)
    names = {c["symbol"].lower(): c.get("name", c["symbol"]) for c in coins}
    picked = [c["symbol"].lower() for c in coins[:movers]]
    out = []
    for sym in MAJORS + picked:
        if sym not in out:
            out.append(sym)
    return out, names


def _scan(losers=False):
    universe, names = _universe(losers=losers)
    rows = []
    for sym in universe:
        a = _candles(sym)
        if a:
            a["symbol"], a["name"] = sym, names.get(sym, sym.upper())
            rows.append(a)
    return rows


def _pos_state(state, coin, buy_price, now):
    ps = state.setdefault("pos", {}).setdefault(coin, {})
    ps.setdefault("bought_at", now)
    ps.setdefault("peak", buy_price)
    ps.setdefault("half", False)
    return ps


async def _pro_step(chat_id, user_id, state, cfg, force_pick=False):
    loop = asyncio.get_event_loop()
    run = lambda fn, *a: loop.run_in_executor(None, fn, *a)
    now = time.time()

    # 1. manage longs
    invested = 0.0
    held = gamecore.list_positions(r, chat_id, user_id)
    for coin, pos in held:
        price = await run(_price, coin)
        buy = float(pos.get(PRICES_IN.lower()) or 0)
        coins = float(pos["coins"])
        if not price or not buy:
            continue
        ps = _pos_state(state, coin, buy, now)
        ps["peak"] = max(float(ps["peak"]), price)
        held_h = (now - float(ps["bought_at"])) / 3600
        act = rc.exit_action(cfg, buy, price, ps["peak"], held_h, ps["half"])
        if act:
            frac, reason = act
            if await _sell(chat_id, user_id, coin, coins * frac if frac < 1 else coins, buy, price, reason):
                if frac < 1:
                    ps["half"] = True
                    invested += coins * (1 - frac) * price
                else:
                    state["pos"].pop(coin, None)
                state["last_trade"] = now
                continue
        invested += coins * price
    for coin in list(state.get("pos", {})):
        if coin not in {c for c, _ in held}:
            state["pos"].pop(coin, None)       # sold some other way (panic, swap...)

    # 2. Shark: manage shorts
    book = derivcore.load(r, chat_id, user_id)
    for sh in list(book["shorts"]):
        a = await run(_candles, sh["coin"])
        price = a["close"] if a else await run(_price, sh["coin"])
        why = rc.cover_action(cfg, sh, price, bool(a and a["trend_up"]))
        if why:
            events = await run(derivcore.cover, r, chat_id, user_id, _price, str(sh["id"]))
            for e in events:
                if e["type"] == "short_closed":
                    await doombot.mirror(chat_id, "cover", sh["coin"], price=e["price"],
                                         moon_worth=await _worth(chat_id, user_id))
                    await bot.send_message(chat_id, f"{ROBOT_NAME} covered its <b>{sh['coin'].upper()}</b> short "
                                           f"@ {round_sense(e['price'])}: {round_sense(e['pnl'])} {PRICES_IN} "
                                           f"{'🦈 Smelled blood.' if e['pnl'] >= 0 else '🌊 Wrong tide.'}",
                                           parse_mode="HTML")
            state["last_trade"] = now

    _save_state(chat_id, state)

    # 3. new positions, at most once per check period unless forced
    if not force_pick and now - float(state.get("last_scan", 0)) < cfg["check_hours"] * 3600:
        return
    state["last_scan"] = now
    _save_state(chat_id, state)

    btc = await run(_candles, "btc")
    mode = rc.market_mode(btc) if btc else "bull"
    _, cash, trades = get_user_bag_score(chat_id, user_id)
    cash = float(cash or 0)
    if trades >= MAX_TRADES:
        return

    if mode == "bear":
        if state.get("mode") != "bear":
            await bot.send_message(chat_id, f"{ROBOT_NAME}: BTC is trending down. "
                                   + ("Time to hunt. 🦈" if cfg["shorts"] else "Sitting on cash like a sensible robot. 🧊"))
        state["mode"] = "bear"
        _save_state(chat_id, state)
        if cfg["shorts"] and not book["shorts"] and cash > 50:
            rows = await run(_scan, True)
            scored = sorted(((rc.short_score(a), a) for a in rows if a["symbol"] != "btc"),
                            key=lambda x: -(x[0] if x[0] is not None else -1e9))
            scored = [(sc, a) for sc, a in scored if sc is not None]
            if scored:
                a = scored[0][1]
                stake = cash * cfg["short_share"]
                sh = derivcore.open_short(r, chat_id, user_id, a["symbol"], a["close"], stake, now=now)
                if "error" not in sh:
                    await bot.send_message(chat_id, f"{ROBOT_NAME} <b>shorted {a['symbol'].upper()}</b> "
                                           f"@ {round_sense(a['close'])} with {round_sense(stake)} {PRICES_IN} "
                                           f"(below its averages, RSI {a['rsi']:.0f}). 🦈", parse_mode="HTML")
                    await doombot.mirror(chat_id, "short", a["symbol"], stake, a["close"],
                                         moon_worth=await _worth(chat_id, user_id))
        return
    if state.get("mode") == "bear":
        await bot.send_message(chat_id, f"{ROBOT_NAME}: BTC is back above its averages. Shopping time. 🛒")
    state["mode"] = "bull"
    _save_state(chat_id, state)

    held_coins = {c for c, _ in gamecore.list_positions(r, chat_id, user_id)}
    spend = rc.position_size(cfg, cash, invested, len(held_coins))
    if spend <= 0:
        return
    rows = await run(_scan, False)
    scored = sorted(((rc.entry_score(a, cfg), a) for a in rows if a["symbol"] not in held_coins),
                    key=lambda x: -(x[0] if x[0] is not None else -1e9))
    picks = [a for sc, a in scored if sc is not None][:3]
    if cfg["shorts"]:
        hot = [{"symbol": a["symbol"], "name": a["name"], "change_24h": round(a["chg24"], 1),
                "price": a["close"]} for a in rows if a["rsi"] >= cfg.get("put_rsi", 80) and a["chg24"] > 0]
        if hot:
            await _maybe_put(chat_id, user_id, hot, None, min_change=0)
    if not picks:
        return
    candidates = [{"symbol": a["symbol"], "name": a["name"], "change_24h": round(a["chg24"], 1),
                   "price": a["close"]} for a in picks]
    try:
        symbol, line = await run(_ask_moonbot, candidates)
    except Exception as e:
        logging.warning("MoonBot LLM pick failed, using best score: %s", e)
        symbol = candidates[0]["symbol"]
        line = "Clean uptrend, healthy RSI, bought the dip. Charts > vibes."
    a = next(x for x in picks if x["symbol"] == symbol)
    exits = (f"Uptrend, RSI {a['rsi']:.0f}. Stop -{cfg['stop']:g}%, half off at +{cfg['tp_half']:g}%, "
             f"then a {cfg['trail']:g}% trailing stop.")
    if await _buy(chat_id, user_id, symbol, a["close"], line, spend=spend, exits=exits):
        _pos_state(state, symbol, a["close"], now)
        state["last_trade"] = now
        _save_state(chat_id, state)


async def _maybe_put(chat_id, user_id, candidates, picked, min_change=None):
    """Sometimes buy a put on a coin that pumped too hard (not the one being bought)."""
    if derivcore.load(r, chat_id, user_id)["options"]:
        return  # one bet at a time
    floor = PUT_PUMP_PCT if min_change is None else min_change
    pumped = [c for c in candidates if c["symbol"] != picked and c["change_24h"] >= floor]
    if not pumped or random.random() > PUT_CHANCE:
        return
    c = max(pumped, key=lambda x: x["change_24h"])
    _, cash, _ = get_user_bag_score(chat_id, user_id)
    spend = float(cash) * PUT_CASH_SHARE
    if spend < 1:
        return
    loop = asyncio.get_event_loop()
    vol = await loop.run_in_executor(None, _vol, c["symbol"])
    strike = c["price"] * 0.9
    put = derivcore.open_option(r, chat_id, user_id, "put", c["symbol"], c["price"], strike, 3,
                                spend, vol, now=time.time())
    if "error" in put:
        return
    await bot.send_message(
        chat_id,
        f"{ROBOT_NAME}: {c['symbol'].upper()} +{c['change_24h']}% in a day? That's not a chart, "
        f"it's a cliff edge. Bought a <b>PUT</b> @ {round_sense(strike)} for {round_sense(spend)} "
        f"{PRICES_IN}, 3 days. 📉🍿", parse_mode="HTML")
    await doombot.mirror(chat_id, "put", c["symbol"], spend, c["price"], days=3, strike_pct=10,
                         moon_worth=await _worth(chat_id, user_id))


async def ladder(chat_id):
    """[(first name, total value, user id)] best first: cash + coins + options/shorts/orders."""
    rows = []
    prefix = f"{chat_id}_bagscore_"
    for key in r.scan_iter(SCORE_KEY.format(chat_id=chat_id, user_id="*")):
        key = key.decode() if isinstance(key, bytes) else key
        user_id = key[len(prefix):]
        if not user_id or "*" in user_id:
            continue
        _, cash, _ = get_user_bag_score(chat_id, user_id)
        coins = get_users_live_value(chat_id, user_id)
        deriv = derivcore.value(r, chat_id, user_id, _price, vol_fn=_vol, now=time.time())
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            name = member.user.first_name or "?"
        except Exception:
            name = "?"
        rows.append((name, float(cash) + float(coins) + deriv, user_id))
    rows.sort(key=lambda x: -x[1])
    return rows


async def daily_recap(chat_id, force=False):
    """Once a day after RECAP_HOUR London time: leaderboard and a taunt."""
    state = _state(chat_id)
    now = datetime.datetime.now(LONDON)
    today = now.date().isoformat()
    if not force and (now.hour < RECAP_HOUR or state.get("last_recap") == today):
        return
    state["last_recap"] = today
    _save_state(chat_id, state)
    rows = await ladder(chat_id)
    if not rows:
        return
    me = await robot_id()
    medals = ["👑", "🥈", "🥉"]
    lines = []
    for i, (name, total, uid) in enumerate(rows):
        tag = medals[i] if i < 3 else f"{i + 1}."
        bot_mark = " 🤖" if uid == str(me) else " 👿" if doombot.is_doom(uid) else ""
        lines.append(f"{tag} {html.escape(name)}{bot_mark}  {round_sense(total)}")
    rank = next((i + 1 for i, row in enumerate(rows) if row[2] == str(me)), None)
    summary = "; ".join(f"{i + 1}. {n} {round(t)}" for i, (n, t, _) in enumerate(rows[:8]))
    try:
        taunt = await asyncio.get_event_loop().run_in_executor(None, lambda: llm.chat(
            "You are MoonBot, a cocky, funny robot crypto trader in a friendly Telegram paper-trading "
            "game. Speak as yourself (a robot). Light, cheeky, short. Play money, no disclaimers.",
            f"Today's leaderboard (USDT): {summary}. You are MoonBot, rank {rank} of {len(rows)}. "
            "Write one or two sentences of trash talk about the standings, max 220 characters. "
            "Plain text only.", max_tokens=200, temperature=0.9))
    except Exception as e:
        logging.info("recap taunt fallback: %s", e)
        taunt = ("Still on top. Obviously." if rank == 1 else
                 "Enjoy it while it lasts, humans. I'm recalibrating.")
    text = (f"📊 <b>Daily ladder</b>\n<pre>" + "\n".join(lines) + "</pre>\n"
            f"{ROBOT_NAME}: <i>{html.escape(taunt.strip())[:300]}</i>")
    await bot.send_message(chat_id, text, parse_mode="HTML")


async def robot_loop():
    """Background loop started from on_startup. Heroku eco dynos sleep when idle,
    so this only runs while the dyno is awake; it catches up on the next wake."""
    if not ENABLED or not WALLET_GAME_CHAT_ID:
        logging.warning("MoonBot disabled (ROBOT_ENABLED off or no WALLET_GAME_CHAT_ID)")
        return
    await asyncio.sleep(30)
    while True:
        try:
            await robot_step(str(WALLET_GAME_CHAT_ID))
        except Exception as e:
            logging.error("MoonBot step failed: " + str(e))
        try:
            await daily_recap(str(WALLET_GAME_CHAT_ID))
        except Exception as e:
            logging.error("Daily recap failed: " + str(e))
        await asyncio.sleep(CHECK_EVERY_SECONDS)


# ---------- commands ----------

@dp.message_handler(commands=['robot', 'moonbot'])
async def robot_status(message: types.Message):
    try:
        chat_id = str(message.chat.id)
        user_id = await robot_id()
        _, usd, trades = get_user_bag_score(chat_id, user_id)
        live = get_users_live_value(chat_id, user_id)
        level = int(_state(chat_id).get("level", START_LEVEL))
        cfg = rc.level_cfg(level)
        deriv = derivcore.value(r, chat_id, user_id, _price, vol_fn=_vol, now=time.time())
        lines = [f"<b>{ROBOT_NAME}</b> · level {level} <b>{cfg['name']}</b> (/robotlevel to change)",
                 f"Strategy: {cfg['blurb']}.",
                 f"Bag: {round_sense(usd)} {PRICES_IN} cash + {round_sense(live)} in coins "
                 + (f" + {round_sense(deriv)} in options/shorts" if deriv else "")
                 + f" = <b>{round_sense(float(usd) + float(live) + deriv)}</b> · trades {trades}"]
        held = gamecore.list_positions(r, chat_id, user_id)
        for symbol, pos in held:
            buy_price = float(pos.get(PRICES_IN.lower()) or 0)
            price = get_bn_price(symbol, PRICES_IN)
            if price and buy_price:
                lines.append(f"Holding {symbol.upper()} from {round_sense(buy_price)} → "
                             f"{round_sense(float(price))} ({(float(price) / buy_price - 1) * 100:+.1f}%)")
        for sh in derivcore.load(r, chat_id, user_id)["shorts"]:
            lines.append(f"🦈 Short {sh['coin'].upper()} from {round_sense(sh['entry'])}")
        if not held:
            lines.append("Holding nothing. Plotting. 🧠")
        for c in derivcore.load(r, chat_id, user_id)["options"]:
            hours = max(0, c["expires"] - time.time()) / 3600
            lines.append(f"📜 {c['kind'].upper()} {c['coin'].upper()} @ {round_sense(c['strike'])} "
                         f"(paid {round_sense(c['paid'])}, {hours:.0f}h left)")
        locked, expires = is_account_locked(chat_id, user_id)
        if locked:
            lines.append(f"🐢 Red-shelled until {expires}")
        await message.reply("\n".join(lines), parse_mode="HTML")
    except Exception as e:
        logging.error("MoonBot status failed: " + str(e))
        await message.reply("MoonBot is rebooting. Beep.")


@dp.message_handler(commands=['robotlevel', 'level'])
async def robot_level(message: types.Message):
    chat_id = str(message.chat.id)
    state = _state(chat_id)
    current = int(state.get("level", START_LEVEL))
    arg = message.get_args().strip()
    if arg not in {str(k) for k in rc.LEVELS}:
        rows = [f"{'👉 ' if k == current else ''}{k} · <b>{v['name']}</b>: {v['blurb']}" for k, v in rc.LEVELS.items()]
        kb = types.InlineKeyboardMarkup(row_width=3)
        kb.add(*[types.InlineKeyboardButton(("✅ " if k == current else "") + f"{k} {v['name']}",
                                            callback_data=f"lvl|{k}") for k, v in rc.LEVELS.items()])
        return await message.reply("🤖 MoonBot levels\n" + "\n".join(rows), parse_mode="HTML", reply_markup=kb)
    await _set_level(chat_id, int(arg), message.from_user.first_name)


async def _set_level(chat_id, level, who):
    state = _state(chat_id)
    state["level"] = level
    state["last_scan"] = 0           # look for trades on the next check
    _save_state(chat_id, state)
    cfg = rc.level_cfg(level)
    taunt = {1: "Fine. Training wheels on. 🍼", 2: "Pro mode. Charts open, emotions off. 📈",
             3: "SHARK MODE. Nobody's bag is safe. 🦈"}[level]
    await bot.send_message(chat_id, f"{ROBOT_NAME} is now level {level} <b>{cfg['name']}</b> "
                                    f"(set by {html.escape(who or 'someone')}). {taunt}", parse_mode="HTML")


@dp.callback_query_handler(lambda c: c.data and c.data.startswith("lvl|"))
async def robot_level_button(call: types.CallbackQuery):
    level = int(call.data.split("|")[1])
    await call.answer(f"Level {level}")
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _set_level(str(call.message.chat.id), level, call.from_user.first_name)


@dp.message_handler(commands=['recap'])
async def recap_now(message: types.Message):
    await daily_recap(str(message.chat.id), force=True)


@dp.message_handler(commands=['robotgo'])
async def robot_go(message: types.Message):
    await message.reply("🤖 Thinking...")
    try:
        await robot_step(str(message.chat.id), force_pick=True)
    except Exception as e:
        logging.error("MoonBot forced step failed: " + str(e))
        await message.reply("MoonBot tripped over a cable: " + str(e)[:100])
