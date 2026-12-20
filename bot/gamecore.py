"""Bags game logic with no Telegram, network or settings dependencies.

Every function takes the Redis client `r` as its first argument so it can be
tested against an in-memory stand-in (tests/fakeredis.py). The Telegram
handlers in virtualwallet.py, robot.py and bets.py call into this module.

Redis layout (unchanged from the original bot, so the live game carries on):
  {chat}_bagscore_{user}   JSON {"live": 0, "usdt": balance, "trades": n}
  At_{chat}_{coin}_{user}  JSON {"usdt": buy price, "coins": amount}
  {chat}_baglock_{user}    JSON {"expires": "YYYY-MM-DD HH:MM:SS[.ffffff]"}  (red shell)
  Free-Parking-{chat}      JSON {"usd": pot}
"""
import datetime
import json
import logging

from .keys import (SCORE_KEY, SCORE_LOG_KEY, TRADE_LOCK_KEY, PARKING_KEY, PRICES_IN,
                   FEE, STARTING_BALANCE, position_key, position_pattern,
                   coin_from_position_key)

BALANCE_FIELD = PRICES_IN.lower()
PERCENT_CHOICES = {"100%": 1.0, "75%": 0.75, "50%": 0.5, "25%": 0.25}


def _decode(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


# ---------- parsing ----------

def get_symbol_list(symbols):
    """'btc,eth' / 'btc eth' / 'btc' -> list of symbols."""
    if "," in symbols:
        return symbols.split(",")
    if " " in symbols:
        return symbols.split()
    return [symbols]


def amount_from_choice(text, available):
    """Reply-keyboard answer -> amount. '25%'..'100%' of `available`, else a number.

    Returns None for 'cancel'. Raises ValueError for anything else unparseable.
    """
    choice = str(text).strip()
    if choice.lower() == "cancel":
        return None
    if choice in PERCENT_CHOICES:
        return float(available) * PERCENT_CHOICES[choice]
    return float(choice)


# ---------- balances ----------

def get_user_bag_score(r, chat_id, user_id):
    """(live, balance, trades). Creates a starting bag for a new player."""
    try:
        key = SCORE_KEY.format(chat_id=str(chat_id), user_id=user_id)
        js = r.get(key)
        if js is not None:
            js = json.loads(_decode(js))
            return float(js["live"]), float(js[BALANCE_FIELD]), int(js["trades"])
        amount = 1 if BALANCE_FIELD == "btc" else STARTING_BALANCE
        r.set(key, json.dumps({"live": 0, BALANCE_FIELD: amount, "trades": 0}))
        return 0, amount, 0
    except Exception as e:
        logging.error("FAILED to save user score for bag:" + str(e))


def user_spent_usd(r, chat_id, user_id, usd, coin, free_trades=False):
    """Take `usd` off the balance (negative adds). Returns (new_balance, trades) or None
    if the balance would go below zero. Counts a trade unless free_trades."""
    try:
        _, account_usd, trade_count = get_user_bag_score(r, chat_id, user_id)
        if account_usd is None:
            account_usd = 0
        new_account_usd = account_usd - usd
        if new_account_usd < 0:
            return None
        new_account_usd = round(new_account_usd, 8)
        new_trades_count = trade_count if free_trades else trade_count + 1
        key = SCORE_KEY.format(chat_id=str(chat_id), user_id=user_id)
        r.set(key, json.dumps({"live": 0, BALANCE_FIELD: new_account_usd, "trades": new_trades_count}))
        r.delete(SCORE_LOG_KEY.format(chat_id=str(chat_id), user_id=user_id))
        return new_account_usd, new_trades_count
    except Exception as e:
        logging.error("FAILED to save user score for bag:" + str(e))
        return None


def add_tokens_to_user(r, chat_id, user_id, tokens):
    """Give back `tokens` trades (power card)."""
    try:
        key = SCORE_KEY.format(chat_id=str(chat_id), user_id=str(user_id))
        save = r.get(key)
        if save is not None:
            js = json.loads(_decode(save))
            js["trades"] = int(js["trades"]) - tokens
            r.set(key, json.dumps(js))
    except Exception as e:
        logging.error("add_tokens_to_user: " + str(e))


def add_coin_to_user(r, chat_id, user_id, amount=20000):
    """Add `amount` to the balance (power card)."""
    try:
        key = SCORE_KEY.format(chat_id=str(chat_id), user_id=str(user_id))
        save = r.get(key)
        if save is not None:
            js = json.loads(_decode(save))
            if BALANCE_FIELD in js:
                js[BALANCE_FIELD] = float(js[BALANCE_FIELD]) + amount
                r.set(key, json.dumps(js))
    except Exception as e:
        logging.error("add_coin_to_user: " + str(e))


# ---------- positions ----------

def get_position(r, chat_id, coin, user_id):
    """{"usdt": buy price, "coins": n} or None."""
    raw = r.get(position_key(chat_id, coin, user_id))
    if raw is None:
        return None
    return json.loads(_decode(raw))


def list_positions(r, chat_id, user_id):
    """[(coin, position dict)] for everything a user holds in a chat."""
    out = []
    for key in r.scan_iter(position_pattern(chat_id, user_id)):
        key = _decode(key)
        coin = coin_from_position_key(key, str(chat_id), str(user_id))
        raw = r.get(key)
        if coin is None or raw is None:
            continue
        out.append((coin, json.loads(_decode(raw))))
    return out


def count_open_positions(r, chat_id, user_id):
    return sum(1 for _ in r.scan_iter(position_pattern(chat_id, user_id)))


def buy(r, chat_id, user_id, coin, spend, price, free_trades=False):
    """Spend `spend` on `coin` at `price`. Adds to an existing holding; the stored
    buy price becomes the average paid per coin across both buys.

    Returns {"remaining_balance", "trades", "coins"} (coins = total now held),
    or None if the balance is too low.
    """
    result = user_spent_usd(r, chat_id, user_id, spend, coin, free_trades=free_trades)
    if result is None:
        return None
    remaining_balance, trades = result
    coins = spend / price
    buy_price = price
    current = get_position(r, chat_id, coin, user_id)
    if current is not None:
        held = float(current["coins"])
        held_price = float(current.get(BALANCE_FIELD) or 0)
        if held > 0 and held_price > 0:
            buy_price = (held * held_price + spend) / (held + coins)
        coins = coins + held
    r.set(position_key(chat_id, coin, user_id), json.dumps({BALANCE_FIELD: buy_price, "coins": coins}))
    return {"remaining_balance": remaining_balance, "trades": trades, "coins": coins}


def sell(r, chat_id, user_id, coin, coins, sale_price, buy_price, available_coins=None,
         free_trades=False):
    """Sell `coins` of `coin` at `sale_price`, minus FEE. Removes the holding when it
    reaches zero. Does not touch Free Parking: the caller adds result["fee"].

    Returns a dict with sale_usd, fee, proceeds, profit_or_loss, new_balance, trades,
    remaining_coins; or {"error": ...}.
    """
    if available_coins is None:
        position = get_position(r, chat_id, coin, user_id)
        available_coins = float(position["coins"]) if position else 0
    if coins <= 0 or available_coins == 0 or sale_price == 0:
        return {"error": "nothing_to_sell"}
    if available_coins < coins:
        return {"error": "more_than_available"}

    key = position_key(chat_id, coin, user_id)
    position = get_position(r, chat_id, coin, user_id)
    if position is None:
        # Checked before paying out, so a vanished holding can't be sold twice.
        return {"error": "position_missing"}

    sale_usd = coins * sale_price
    fee = sale_usd * FEE
    proceeds = sale_usd - fee
    result = user_spent_usd(r, chat_id, user_id, -1 * proceeds, coin, free_trades=free_trades)
    if result is None:
        return {"error": "balance_update_failed"}
    new_balance, trades = result
    remaining = available_coins - coins
    if remaining == 0:
        r.delete(key)
    else:
        position["coins"] = remaining
        r.set(key, json.dumps(position))
    return {"sale_usd": sale_usd, "fee": fee, "proceeds": proceeds,
            "profit_or_loss": proceeds - buy_price * coins,
            "new_balance": new_balance, "trades": trades, "remaining_coins": remaining}


# ---------- Free Parking ----------

def update_parking(r, chat_id, amount):
    """Add `amount` (may be negative) to the pot. Returns the new pot, or None if amount is 0."""
    if amount == 0:
        return None
    key = PARKING_KEY.format(chat_id=chat_id)
    value = r.get(key)
    if value is not None:
        js = json.loads(_decode(value))
        js["usd"] = js["usd"] + amount
        r.set(key, json.dumps(js))
        return js["usd"]
    r.set(key, json.dumps({"usd": amount}))
    return amount


def get_parking(r, chat_id):
    value = r.get(PARKING_KEY.format(chat_id=chat_id))
    if value is not None:
        return json.loads(_decode(value))["usd"]
    return 0


# ---------- power cards ----------

def _parse_expiry(value):
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(value, fmt)
        except (TypeError, ValueError):
            continue
    return None


def lock_account(r, chat_id, user_id, hours=24, now=None):
    """Red shell: lock a player out of trading. Returns the expiry."""
    now = now or datetime.datetime.now()
    expires = now + datetime.timedelta(hours=hours)
    r.set(TRADE_LOCK_KEY.format(chat_id=chat_id, user_id=user_id),
          json.dumps({"expires": str(expires)}))
    return expires


def is_account_locked(r, chat_id, user_id, now=None):
    """(locked, expiry). Clears an expired lock."""
    key = TRADE_LOCK_KEY.format(chat_id=chat_id, user_id=user_id)
    saves = r.get(key)
    if saves is not None:
        js = json.loads(_decode(saves))
        if "expires" in js:
            expiry = _parse_expiry(js["expires"])
            if expiry is not None and (now or datetime.datetime.now()) < expiry:
                return True, expiry
            r.delete(key)
    return False, None


def swap_users_bags(r, chat_id, user_id_one, user_id_two):
    """Ghost card: swap balances and holdings between two players. 1 on success, 0 on failure."""
    try:
        chat_id, user_id_one, user_id_two = str(chat_id), str(user_id_one), str(user_id_two)
        key_one = SCORE_KEY.format(chat_id=chat_id, user_id=user_id_one)
        key_two = SCORE_KEY.format(chat_id=chat_id, user_id=user_id_two)
        js_one = json.loads(_decode(r.get(key_one)))
        js_two = json.loads(_decode(r.get(key_two)))
        js_one[BALANCE_FIELD], js_two[BALANCE_FIELD] = js_two[BALANCE_FIELD], js_one[BALANCE_FIELD]
        r.set(key_one, json.dumps(js_one))
        r.set(key_two, json.dumps(js_two))

        holdings_one = list_positions(r, chat_id, user_id_one)
        holdings_two = list_positions(r, chat_id, user_id_two)
        for coin, _ in holdings_one:
            r.delete(position_key(chat_id, coin, user_id_one))
        for coin, _ in holdings_two:
            r.delete(position_key(chat_id, coin, user_id_two))
        for coin, pos in holdings_one:
            r.set(position_key(chat_id, coin, user_id_two), json.dumps(pos))
        for coin, pos in holdings_two:
            r.set(position_key(chat_id, coin, user_id_one), json.dumps(pos))
        return 1
    except Exception as e:
        logging.warning("Couldnt swap bags:" + str(e))
        return 0
