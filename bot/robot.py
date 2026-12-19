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

Commands: /robot (status), /robotgo (make it decide now).
"""
import asyncio
import json
import logging
import os
import time

import requests
from aiogram import types

from .bot import bot, dp, r
from .settings import WALLET_GAME_CHAT_ID, SCORE_KEY, PRICES_IN, MAX_TRADES, FEE, OPENAI
from .prices import get_bn_price, round_sense
from .virtualwallet import (get_user_bag_score, user_spent_usd, is_account_locked,
                            update_parking, get_users_live_value)

ROBOT_NAME = "MoonBot 🤖🚀"
ENABLED = os.environ.get("ROBOT_ENABLED", "1") not in ("0", "false", "False", "")
INTERVAL_HOURS = float(os.environ.get("ROBOT_INTERVAL_HOURS", "4"))
TAKE_PROFIT = float(os.environ.get("ROBOT_TAKE_PROFIT", "10"))
STOP_LOSS = float(os.environ.get("ROBOT_STOP_LOSS", "5"))
MAX_HOLD_HOURS = float(os.environ.get("ROBOT_MAX_HOLD_HOURS", "48"))
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY")
CUSTOM_KEY = os.environ.get("MOONBOT_API_KEY")
CUSTOM_BASE = (os.environ.get("MOONBOT_BASE_URL") or "").rstrip("/")
if CUSTOM_KEY and CUSTOM_BASE:
    LLM_URL, LLM_KEY, DEFAULT_MODEL = CUSTOM_BASE + "/chat/completions", CUSTOM_KEY, ""
elif ANTHROPIC_KEY:
    LLM_URL, LLM_KEY, DEFAULT_MODEL = None, None, "claude-haiku-5-5"
else:
    LLM_URL, LLM_KEY, DEFAULT_MODEL = "https://api.openai.com/v1/chat/completions", OPENAI, "gpt-4o-mini"
MODEL = os.environ.get("MOONBOT_MODEL", DEFAULT_MODEL)
CHECK_EVERY_SECONDS = 300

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
    if not (CUSTOM_KEY and CUSTOM_BASE) and not ANTHROPIC_KEY and not OPENAI:
        raise RuntimeError("no LLM configured")
    if not MODEL:
        raise RuntimeError("set MOONBOT_MODEL for the custom endpoint")
    listing = "\n".join(f"- {c['symbol'].upper()} ({c['name']}): +{c['change_24h']}% in 24h"
                        for c in candidates)
    system = ("You are MoonBot, a cocky, funny robot crypto trader in a friendly Telegram "
              "paper-trading game. You speak as yourself (a robot), never as any real person. "
              "Keep it light, cheeky and short; no financial advice disclaimers needed, it's play money.")
    user = ("These are today's top gainers you are allowed to buy:\n" + listing +
            "\n\nPick exactly ONE. Reply with JSON only: "
            '{"coin": "<symbol from the list>", "line": "<one or two sentences of trash talk '
            'explaining your pick, max 200 characters>"}')
    if LLM_URL is None:
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": MODEL, "max_tokens": 200, "system": system,
                  "messages": [{"role": "user", "content": user}]},
            timeout=30)
        resp.raise_for_status()
        text = "".join(b.get("text", "") for b in resp.json().get("content", []))
        return _parse_pick(text, candidates)
    resp = requests.post(
        LLM_URL,
        headers={"Authorization": "Bearer " + LLM_KEY, "Content-Type": "application/json"},
        json={"model": MODEL, "temperature": 0.9, "max_tokens": 200,
              "messages": [{"role": "system", "content": system},
                           {"role": "user", "content": user}]},
        timeout=30)
    resp.raise_for_status()
    return _parse_pick(resp.json()["choices"][0]["message"]["content"], candidates)


def _parse_pick(text, candidates):
    start, end = text.find("{"), text.rfind("}")
    js = json.loads(text[start:end + 1])
    symbol = str(js.get("coin", "")).lower().strip()
    allowed = {c["symbol"] for c in candidates}
    if symbol not in allowed:
        raise ValueError("LLM picked something off the list: " + symbol)
    return symbol, str(js.get("line", "")).strip()[:300]


# ---------- trading (same bookkeeping as /grab and /dump) ----------

async def _buy(chat_id, user_id, symbol, price, line):
    _, usd, trades = get_user_bag_score(chat_id, user_id)
    if usd is None or usd <= 1:
        return None
    if trades >= MAX_TRADES:
        await bot.send_message(chat_id, f"{ROBOT_NAME}: out of trades. Even robots have limits. 😤")
        return None
    spend = float(usd)
    result = user_spent_usd(chat_id, user_id, spend, symbol)
    if result is None:
        return None
    remaining, trades_count = result
    coins = spend / price
    r.set(_holding_key(chat_id, symbol, user_id),
          json.dumps({PRICES_IN.lower(): price, "coins": coins, "bought_at": time.time()}))
    text = (f"{ROBOT_NAME} grabbed <b>{symbol.upper()}</b> @ {round_sense(price)} {PRICES_IN}\n"
            f"Spent {round_sense(spend)} {PRICES_IN} · trades used {trades_count}\n"
            f"<i>{line}</i>\n"
            f"Selling at +{TAKE_PROFIT:g}% or -{STOP_LOSS:g}%. Catch me if you can.")
    await bot.send_message(chat_id, text, parse_mode="HTML")
    return True


async def _sell(chat_id, user_id, symbol, coins, buy_price, price, reason):
    sale_usd = coins * price
    fee = sale_usd * FEE
    proceeds = sale_usd - fee
    result = user_spent_usd(chat_id, user_id, -1 * proceeds, symbol)
    if result is None:
        return None
    new_balance, trades_count = result
    r.delete(_holding_key(chat_id, symbol, user_id))
    if fee > 0:
        update_parking(chat_id, fee)
    pnl = proceeds - buy_price * coins
    pct = (price / buy_price - 1) * 100 if buy_price else 0
    mood = {"profit": "🚀 Too easy, meatbags.",
            "stop": "🔻 Tactical retreat. I meant to do that.",
            "time": "⏰ Got bored. Moving on."}.get(reason, "")
    text = (f"{ROBOT_NAME} dumped <b>{symbol.upper()}</b> @ {round_sense(price)} {PRICES_IN} "
            f"({pct:+.1f}%)\n"
            f"{'Profit' if pnl >= 0 else 'Loss'}: {round_sense(pnl)} {PRICES_IN} · "
            f"bag now {round_sense(new_balance)} {PRICES_IN} · trades used {trades_count}\n{mood}")
    await bot.send_message(chat_id, text, parse_mode="HTML")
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
    if await _buy(chat_id, user_id, symbol, price, line):
        state["last_trade"] = now
        state["bought_at"] = now
        _save_state(chat_id, state)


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
        await asyncio.sleep(CHECK_EVERY_SECONDS)


# ---------- commands ----------

@dp.message_handler(commands=['robot', 'moonbot'])
async def robot_status(message: types.Message):
    try:
        chat_id = str(message.chat.id)
        user_id = await robot_id()
        _, usd, trades = get_user_bag_score(chat_id, user_id)
        live = get_users_live_value(chat_id, user_id)
        holding = _current_holding(chat_id, user_id)
        lines = [f"<b>{ROBOT_NAME}</b>",
                 f"Strategy: buys a top-5 24h gainer, sells at +{TAKE_PROFIT:g}% / -{STOP_LOSS:g}% "
                 f"or after {MAX_HOLD_HOURS:g}h. New pick every {INTERVAL_HOURS:g}h when empty-handed.",
                 f"Bag: {round_sense(usd)} {PRICES_IN} cash + {round_sense(live)} in coins "
                 f"= <b>{round_sense(float(usd) + float(live))}</b> · trades {trades}"]
        if holding:
            symbol, coins, buy_price = holding
            price = get_bn_price(symbol, PRICES_IN)
            if price and buy_price:
                lines.append(f"Holding {symbol.upper()} from {round_sense(buy_price)} → "
                             f"{round_sense(float(price))} ({(float(price) / buy_price - 1) * 100:+.1f}%)")
        else:
            lines.append("Holding nothing. Plotting. 🧠")
        locked, expires = is_account_locked(chat_id, user_id)
        if locked:
            lines.append(f"🐢 Red-shelled until {expires}")
        await message.reply("\n".join(lines), parse_mode="HTML")
    except Exception as e:
        logging.error("MoonBot status failed: " + str(e))
        await message.reply("MoonBot is rebooting. Beep.")


@dp.message_handler(commands=['robotgo'])
async def robot_go(message: types.Message):
    await message.reply("🤖 Thinking...")
    try:
        await robot_step(str(message.chat.id), force_pick=True)
    except Exception as e:
        logging.error("MoonBot forced step failed: " + str(e))
        await message.reply("MoonBot tripped over a cable: " + str(e)[:100])
