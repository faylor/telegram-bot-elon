"""MoonBot's trading rules for levels 2 (Pro) and 3 (Shark). No Telegram code.

Level 1 (Rookie) is the original strategy in robot.py: buy the biggest 24h gainer
with everything, sell at +10% / -5% / 48h.

Pro and Shark read 1-hour candles (chartcore.indicators: EMA 20/50, RSI 14):
  * Entry only in an uptrend (close > EMA20 > EMA50) with RSI in a band that has
    momentum but isn't overheated; pullbacks towards EMA20 score higher.
  * Market filter: when BTC is in a downtrend (close < EMA50 and EMA20 < EMA50) no
    new longs. Shark shorts the weakest downtrending coin instead.
  * Several smaller positions instead of one all-in bet.
  * Exits: hard stop, sell half at the first target, trailing stop on the rest
    once in profit, and a time-out for coins that go nowhere.
"""
import math

LEVELS = {
    1: {"name": "Rookie", "blurb": "chases the day's biggest pump with everything, +10% / -5%"},
    2: {"name": "Pro", "blurb": "trend + RSI filter, 2 positions, half off at +8%, 4% trailing stop, "
                                "cash when BTC turns down",
        "max_positions": 2, "size": 0.48, "stop": 5.0, "tp_half": 8.0, "trail": 4.0,
        "max_hold_h": 72, "flat_pct": 2.0, "rsi_lo": 50, "rsi_hi": 70, "check_hours": 1,
        "shorts": False},
    3: {"name": "Shark", "blurb": "Pro rules with 3 positions, tighter stops, shorts weak coins "
                                  "when BTC turns down, puts on overheated pumps",
        "max_positions": 3, "size": 0.32, "stop": 4.0, "tp_half": 6.0, "trail": 3.0,
        "max_hold_h": 48, "flat_pct": 1.5, "rsi_lo": 50, "rsi_hi": 72, "check_hours": 1,
        "shorts": True, "short_share": 0.25, "short_take": 8.0, "put_rsi": 80},
}
DEFAULT_LEVEL = 2


def level_cfg(level):
    return LEVELS.get(int(level), LEVELS[DEFAULT_LEVEL])


def assess(df):
    """Summary of a candle frame that has been through chartcore.indicators()."""
    last = df.iloc[-1]
    close, e20, e50, rsi = (float(last[k]) for k in ("close", "ema20", "ema50", "rsi"))
    day_ago = df["close"].iloc[-25] if len(df) >= 25 else df["close"].iloc[0]
    return {
        "close": close, "ema20": e20, "ema50": e50, "rsi": rsi,
        "trend_up": close > e20 > e50,
        "trend_down": close < e20 < e50,
        "dist20": (close / e20 - 1) * 100,            # % above EMA20
        "slope": (e20 / e50 - 1) * 100,               # how far EMA20 is above EMA50
        "chg24": (close / float(day_ago) - 1) * 100,
    }


def market_mode(btc):
    """'bear' when BTC is under its EMA50 with EMA20 below too, else 'bull'."""
    return "bear" if btc["close"] < btc["ema50"] and btc["ema20"] < btc["ema50"] else "bull"


def entry_score(a, cfg):
    """Higher is better; None means don't buy."""
    if not a["trend_up"] or not (cfg["rsi_lo"] <= a["rsi"] <= cfg["rsi_hi"]):
        return None
    if a["dist20"] > 6:          # stretched far above the average: wait for a pullback
        return None
    # strong, steady trend; closer to EMA20 (a pullback) is better; mid-band RSI best
    return a["slope"] * 2 - a["dist20"] - abs(a["rsi"] - 60) * 0.15 + min(a["chg24"], 15) * 0.2


def short_score(a):
    """For Shark in a bear market: the cleanest downtrend that isn't already oversold."""
    if not a["trend_down"] or a["rsi"] < 30 or a["rsi"] > 50:
        return None
    return -a["slope"] * 2 + a["dist20"] * -0.5


def exit_action(cfg, buy, price, peak, held_hours, half_taken):
    """What to do with a long. Returns (fraction to sell, reason) or None."""
    if not buy or not price:
        return None
    chg = (price / buy - 1) * 100
    if chg <= -cfg["stop"]:
        return 1.0, "stop"
    if not half_taken and chg >= cfg["tp_half"]:
        return 0.5, "half"
    peak = max(peak or buy, price)
    in_profit_peak = (peak / buy - 1) * 100 >= cfg["trail"]
    if in_profit_peak and price <= peak * (1 - cfg["trail"] / 100):
        return 1.0, "trail"
    if held_hours >= cfg["max_hold_h"] and chg < cfg["flat_pct"]:
        return 1.0, "time"
    return None


def cover_action(cfg, short, price, trend_up):
    """When Shark closes a short: target reached, or the trend flipped up."""
    if not price:
        return None
    gain = (short["entry"] / price - 1) * 100
    if gain >= cfg.get("short_take", 8):
        return "profit"
    if trend_up:
        return "trend"
    return None


def position_size(cfg, cash, invested, open_positions):
    """Cash to put into the next long: a share of the total bag, capped by cash."""
    if open_positions >= cfg["max_positions"]:
        return 0.0
    total = cash + invested
    want = total * cfg["size"]
    spend = min(cash, want)
    return spend if spend >= max(10.0, total * 0.05) else 0.0


def fmt_pct(x):
    return f"{x:+.1f}%" if math.isfinite(x) else "?"
