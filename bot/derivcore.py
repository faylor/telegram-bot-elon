"""Options, shorts and limit/stop orders for the bags game. No Telegram code.

Everything a player holds lives in one Redis key per player:
  Deriv_{chat}_{user}  JSON {"next_id": n, "options": [...], "shorts": [...], "orders": [...]}

Money moves through gamecore (user_spent_usd / buy / sell / update_parking), so the
balance, trade counter and Free Parking work exactly like ordinary trades.

  Options  Cash-settled at expiry. Put pays (strike - price) per coin if below the
           strike, call pays (price - strike) if above. Loss is capped at the premium.
           Premium = Black-Scholes fair value x HOUSE_EDGE; the edge goes to Free Parking.
  Shorts   Put up collateral; profit = (entry - price) x coins, coins = collateral / entry.
           Liquidated when the loss reaches LIQUIDATION of the collateral.
  Orders   limitbuy: buy when price <= trigger (cash reserved now, refunded on cancel).
           limitsell: sell when price >= trigger. stop: sell when price <= trigger.
           Sell orders sell a fraction of whatever is held when they trigger.
"""
import json
import math

from . import gamecore
from .keys import FEE

HOUSE_EDGE = 1.10        # premium charged = fair value x 1.10
LIQUIDATION = 0.90       # short closed when it has lost 90% of its collateral
MIN_VOL, MAX_VOL = 0.30, 3.00
MIN_DAYS, MAX_DAYS = 1, 14
DAY = 86400
YEAR_DAYS = 365.0


def deriv_key(chat_id, user_id):
    return f"Deriv_{chat_id}_{user_id}"


def deriv_pattern(chat_id="*"):
    return f"Deriv_{chat_id}_*"


def _decode(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def load(r, chat_id, user_id):
    raw = r.get(deriv_key(chat_id, user_id))
    book = json.loads(_decode(raw)) if raw is not None else {}
    book.setdefault("next_id", 1)
    for field in ("options", "shorts", "orders"):
        book.setdefault(field, [])
    return book


def save(r, chat_id, user_id, book):
    if book["options"] or book["shorts"] or book["orders"]:
        r.set(deriv_key(chat_id, user_id), json.dumps(book))
    else:
        r.delete(deriv_key(chat_id, user_id))


def _new_id(book):
    n = book["next_id"]
    book["next_id"] = n + 1
    return n


# ---------- pricing ----------

def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(kind, spot, strike, days, vol):
    """Black-Scholes value per coin, zero interest rate."""
    t = max(days, 1e-6) / YEAR_DAYS
    if vol <= 0:
        return max(0.0, strike - spot) if kind == "put" else max(0.0, spot - strike)
    d1 = (math.log(spot / strike) + 0.5 * vol * vol * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    if kind == "call":
        return spot * _ncdf(d1) - strike * _ncdf(d2)
    return strike * _ncdf(-d2) - spot * _ncdf(-d1)


def annual_vol(closes):
    """Annualised volatility from daily closes, clamped to a sane range."""
    closes = [float(c) for c in closes if c and float(c) > 0]
    if len(closes) < 3:
        return 0.8
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    mean = sum(rets) / len(rets)
    var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
    return min(MAX_VOL, max(MIN_VOL, math.sqrt(var) * math.sqrt(YEAR_DAYS)))


def parse_strike(text, spot, kind):
    """'-10%' / '+5%' / '10%' (out of the money by that much) / '65000' / None (5% OTM)."""
    if text is None or text == "":
        pct = 5.0
    else:
        t = text.strip().replace(",", "")
        if t.endswith("%"):
            pct = abs(float(t[:-1].lstrip("+")))
        else:
            value = float(t.lstrip("$"))
            if value <= 0:
                raise ValueError("strike must be above 0")
            return value
    return spot * (1 - pct / 100) if kind == "put" else spot * (1 + pct / 100)


def parse_days(text):
    """'3', '3d', '' -> days (default 3), within MIN_DAYS..MAX_DAYS."""
    t = (text or "3").strip().lower().rstrip("d")
    days = int(float(t))
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f"expiry must be {MIN_DAYS}-{MAX_DAYS} days")
    return days


def parse_option_args(tokens, spot, kind):
    """Option arguments in any order:
      -3% / +10%      strike as % from the price (sign optional; puts go below, calls above)
      3d / 7days      expiry
      $250 / 250      amount; 25%c or 'cash%' style isn't needed: 'x%' with no sign after a
                      strike is already set means % of cash
      65000           a bare number close to the price (a third to triple it) is a strike price
    Returns {"strike", "pct", "days", "amount"} with amount as text for the caller to
    turn into dollars (it may be '25%' of cash), or None if not given."""
    strike = pct = days = amount = None
    for raw in tokens:
        t = raw.strip().lower().replace(",", "")
        if not t:
            continue
        if t.endswith(("d", "day", "days")) and t.rstrip("days").replace(".", "").isdigit():
            days = parse_days(t.rstrip("days") or "3")
        elif t.endswith("%") and (strike is None or t[0] in "+-"):
            pct = abs(float(t[:-1].lstrip("+-")))
            strike = parse_strike(f"{pct}%", spot, kind)
        elif t.endswith("%"):
            amount = t                                   # % of cash once the strike is set
        elif t.startswith("$"):
            amount = t[1:]
        else:
            value = float(t)
            if strike is None and spot / 3 <= value <= spot * 3:
                strike = value
                pct = round(abs(value / spot - 1) * 100, 1)
            elif amount is None:
                amount = t
            else:
                raise ValueError(f"not sure what {raw} is")
    if strike is None:
        pct = 5.0
        strike = parse_strike(None, spot, kind)
    if days is None:
        days = 3
    return {"strike": strike, "pct": pct, "days": days, "amount": amount}


def quote(kind, spot, strike, days, vol):
    """Premium per coin the player pays, and the fair part of it."""
    fair = bs_price(kind, spot, strike, days, vol)
    return fair * HOUSE_EDGE, fair


# ---------- options ----------

def open_option(r, chat_id, user_id, kind, coin, spot, strike, days, spend, vol, now):
    """Buy options for `spend`. Returns the contract dict, or {"error": ...}."""
    if kind not in ("put", "call"):
        return {"error": "kind"}
    premium, fair = quote(kind, spot, strike, days, vol)
    if premium <= spot * 1e-6:
        return {"error": "worthless"}  # so far out of the money it's free: not offered
    if spend <= 0:
        return {"error": "amount"}
    paid = gamecore.user_spent_usd(r, chat_id, user_id, spend, coin)
    if paid is None:
        return {"error": "balance"}
    edge = spend * (1 - 1 / HOUSE_EDGE)
    gamecore.update_parking(r, chat_id, edge)
    book = load(r, chat_id, user_id)
    contract = {"id": _new_id(book), "kind": kind, "coin": coin, "strike": strike,
                "qty": spend / premium, "premium": premium, "paid": spend,
                "opened": now, "expires": now + days * DAY, "spot_at_open": spot}
    book["options"].append(contract)
    save(r, chat_id, user_id, book)
    return dict(contract, edge=edge, balance=paid[0])


def option_payoff(contract, price):
    if contract["kind"] == "put":
        return max(0.0, contract["strike"] - price) * contract["qty"]
    return max(0.0, price - contract["strike"]) * contract["qty"]


# ---------- shorts ----------

def open_short(r, chat_id, user_id, coin, spot, collateral, now):
    if collateral <= 0:
        return {"error": "amount"}
    fee = collateral * FEE
    paid = gamecore.user_spent_usd(r, chat_id, user_id, collateral + fee, coin)
    if paid is None:
        return {"error": "balance"}
    gamecore.update_parking(r, chat_id, fee)
    book = load(r, chat_id, user_id)
    short = {"id": _new_id(book), "coin": coin, "entry": spot, "coins": collateral / spot,
             "collateral": collateral, "opened": now,
             "liquidation": spot * (1 + LIQUIDATION)}
    book["shorts"].append(short)
    save(r, chat_id, user_id, book)
    return dict(short, fee=fee, balance=paid[0])


def short_pnl(short, price):
    return (short["entry"] - price) * short["coins"]


def _close_short(r, chat_id, user_id, short, price, free_trade):
    """Pays back collateral + P&L - fee (never below zero). Returns the event."""
    pnl = short_pnl(short, price)
    gross = max(0.0, short["collateral"] + pnl)
    fee = gross * FEE
    back = gross - fee
    result = gamecore.user_spent_usd(r, chat_id, user_id, -back, short["coin"], free_trades=free_trade)
    gamecore.update_parking(r, chat_id, fee)
    return {"type": "short_closed", "id": short["id"], "coin": short["coin"], "price": price,
            "pnl": back - short["collateral"], "returned": back,
            "balance": result[0] if result else None}


def cover(r, chat_id, user_id, price_fn, ref):
    """Close shorts by id ('7') or coin ('btc'). Returns list of events (empty if none)."""
    book = load(r, chat_id, user_id)
    ref = str(ref).strip().lower()
    hits = [s for s in book["shorts"] if str(s["id"]) == ref or s["coin"] == ref]
    events = []
    for short in hits:
        price = price_fn(short["coin"])
        if not price:
            events.append({"type": "no_price", "coin": short["coin"]})
            continue
        events.append(_close_short(r, chat_id, user_id, short, price, free_trade=False))
        book["shorts"].remove(short)
    save(r, chat_id, user_id, book)
    return events


# ---------- orders ----------

def place_order(r, chat_id, user_id, kind, coin, trigger, amount=None, fraction=None, now=0):
    """limitbuy needs `amount` (cash, reserved now). limitsell/stop take `fraction` of the
    holding when triggered (default all)."""
    if trigger <= 0:
        return {"error": "price"}
    book = load(r, chat_id, user_id)
    order = {"id": None, "kind": kind, "coin": coin, "trigger": trigger, "placed": now}
    if kind == "limitbuy":
        if not amount or amount <= 0:
            return {"error": "amount"}
        if gamecore.user_spent_usd(r, chat_id, user_id, amount, coin, free_trades=True) is None:
            return {"error": "balance"}
        order["reserved"] = amount
    elif kind in ("limitsell", "stop"):
        if gamecore.get_position(r, chat_id, coin, user_id) is None:
            return {"error": "not_held"}
        order["fraction"] = min(1.0, max(0.01, fraction or 1.0))
    else:
        return {"error": "kind"}
    order["id"] = _new_id(book)
    book["orders"].append(order)
    save(r, chat_id, user_id, book)
    return order


def cancel(r, chat_id, user_id, ref):
    """Cancel an order by id, refunding reserved cash. Options and shorts can't be
    cancelled (close a short with cover). Returns the order or None."""
    book = load(r, chat_id, user_id)
    for order in book["orders"]:
        if str(order["id"]) == str(ref).strip():
            book["orders"].remove(order)
            if order.get("reserved"):
                gamecore.user_spent_usd(r, chat_id, user_id, -order["reserved"], order["coin"],
                                        free_trades=True)
            save(r, chat_id, user_id, book)
            return order
    return None


def _fill(r, chat_id, user_id, order, price):
    coin = order["coin"]
    if order["kind"] == "limitbuy":
        gamecore.user_spent_usd(r, chat_id, user_id, -order["reserved"], coin, free_trades=True)
        bought = gamecore.buy(r, chat_id, user_id, coin, order["reserved"], price)
        return {"type": "order_filled", "id": order["id"], "kind": "limitbuy", "coin": coin,
                "price": price, "spent": order["reserved"],
                "coins": order["reserved"] / price if bought else 0}
    position = gamecore.get_position(r, chat_id, coin, user_id)
    if position is None:
        return {"type": "order_dropped", "id": order["id"], "kind": order["kind"], "coin": coin}
    held = float(position["coins"])
    coins = held if order["fraction"] >= 1 else held * order["fraction"]
    sold = gamecore.sell(r, chat_id, user_id, coin, coins, price,
                         buy_price=float(position[gamecore.BALANCE_FIELD]), available_coins=held)
    if "error" in sold:
        return {"type": "order_dropped", "id": order["id"], "kind": order["kind"], "coin": coin}
    gamecore.update_parking(r, chat_id, sold["fee"])
    return {"type": "order_filled", "id": order["id"], "kind": order["kind"], "coin": coin,
            "price": price, "coins": coins, "proceeds": sold["proceeds"],
            "pnl": sold["profit_or_loss"]}


def _triggered(order, price):
    if order["kind"] in ("limitbuy", "stop"):
        return price <= order["trigger"]
    return price >= order["trigger"]


# ---------- the 5-minute check ----------

def process(r, chat_id, user_id, price_fn, now):
    """Settle expired options, warn about ones expiring within WARN_HOURS, liquidate
    shorts, fill triggered orders. Returns events."""
    book = load(r, chat_id, user_id)
    events = []
    for contract in list(book["options"]):
        if now < contract["expires"]:
            if not contract.get("warned") and contract["expires"] - now <= WARN_HOURS * 3600:
                price = price_fn(contract["coin"])
                if price:
                    contract["warned"] = True
                    events.append({"type": "option_expiring", "id": contract["id"],
                                   "kind": contract["kind"], "coin": contract["coin"],
                                   "strike": contract["strike"], "price": price,
                                   "hours": (contract["expires"] - now) / 3600,
                                   "payout_now": option_payoff(contract, price), "paid": contract["paid"]})
            continue
        price = price_fn(contract["coin"])
        if not price:
            continue  # try again next round
        payout = option_payoff(contract, price)
        if payout > 0:
            gamecore.user_spent_usd(r, chat_id, user_id, -payout, contract["coin"], free_trades=True)
        book["options"].remove(contract)
        events.append({"type": "option_expired", "id": contract["id"], "kind": contract["kind"],
                       "coin": contract["coin"], "strike": contract["strike"], "price": price,
                       "payout": payout, "pnl": payout - contract["paid"]})
    for short in list(book["shorts"]):
        price = price_fn(short["coin"])
        if price and price >= short["liquidation"]:
            event = _close_short(r, chat_id, user_id, short, price, free_trade=True)
            event["type"] = "short_liquidated"
            events.append(event)
            book["shorts"].remove(short)
    for order in list(book["orders"]):
        price = price_fn(order["coin"])
        if price and _triggered(order, price):
            book["orders"].remove(order)
            save(r, chat_id, user_id, book)  # before filling: buy/sell write other keys
            events.append(_fill(r, chat_id, user_id, order, price))
    save(r, chat_id, user_id, book)
    return events


def option_mark(contract, price, vol=None, now=None):
    """What an open option is worth now: fair Black-Scholes value for the time left
    (no house edge) when the coin's volatility is known, else its payout if it
    expired now. At expiry both are the same."""
    days_left = max(0.0, (contract["expires"] - (now or 0)) / DAY) if now else 0.0
    if vol and days_left > 0:
        return bs_price(contract["kind"], price, contract["strike"], days_left, vol) * contract["qty"]
    return option_payoff(contract, price)


def sell_option(r, chat_id, user_id, ref, price, vol, now):
    """Sell an open option back before expiry at its fair value less the house edge
    (the mirror of buying: buy at fair x 1.10, sell at fair / 1.10).
    Returns an event, or None if there's no such option."""
    book = load(r, chat_id, user_id)
    for c in book["options"]:
        if str(c["id"]) == str(ref).strip():
            fair = option_mark(c, price, vol, now)
            proceeds = fair / HOUSE_EDGE
            gamecore.update_parking(r, chat_id, fair - proceeds)
            result = gamecore.user_spent_usd(r, chat_id, user_id, -proceeds, c["coin"])
            book["options"].remove(c)
            save(r, chat_id, user_id, book)
            return {"type": "option_sold", "id": c["id"], "kind": c["kind"], "coin": c["coin"],
                    "strike": c["strike"], "price": price, "proceeds": proceeds,
                    "pnl": proceeds - c["paid"], "balance": result[0] if result else None}
    return None


WARN_HOURS = 6


def value(r, chat_id, user_id, price_fn, vol_fn=None, now=None):
    """For the ladder and /bag: options at fair value (or payout-if-expired-now without
    vol_fn), shorts at collateral + P&L, reserved order cash."""
    book = load(r, chat_id, user_id)
    total = 0.0
    for c in book["options"]:
        price = price_fn(c["coin"])
        if price:
            vol = vol_fn(c["coin"]) if vol_fn else None
            total += option_mark(c, price, vol, now)
    for s in book["shorts"]:
        price = price_fn(s["coin"])
        total += max(0.0, s["collateral"] + (short_pnl(s, price) if price else 0))
    for o in book["orders"]:
        total += o.get("reserved", 0)
    return total


def has_anything(r, chat_id, user_id):
    return r.get(deriv_key(chat_id, user_id)) is not None
