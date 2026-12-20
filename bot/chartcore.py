"""Chart data and rendering. No Telegram code; render_* return PNG bytes.

Data comes from Binance klines (public, no key). Drawing is plain matplotlib, so
the look is fully controlled: header with price and change, candles with EMA 20/50
and a Bollinger band, volume, RSI with overbought/oversold zones, optional
labelled Fibonacci levels.
"""
import io
import math

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import gridspec  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import requests  # noqa: E402

BG = "#0D1117"
PANEL = "#0D1117"
GRID = "#1C2330"
TEXT = "#E6EDF3"
MUTED = "#7D8590"
UP = "#22C55E"
DOWN = "#F43F5E"
EMA20 = "#FACC15"
EMA50 = "#60A5FA"
BAND = "#60A5FA"
GOLD = "#F59E0B"

INTERVALS = ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h",
             "1d", "3d", "1w", "1M"]
_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200,
            "4h": 14400, "6h": 21600, "8h": 28800, "12h": 43200, "1d": 86400,
            "3d": 259200, "1w": 604800, "1M": 2592000}
_ALIASES = {"m": "1m", "h": "1h", "60m": "1h", "d": "1d", "24h": "1d", "w": "1w", "7d": "1w",
            "1mo": "1M", "month": "1M"}

FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1]
FIB_EXT = [1.272, 1.618]


class ChartError(ValueError):
    pass


# ---------- parsing ----------

def parse_interval(text, default="1h"):
    """'4h', 'H', '1D', '15', '3600' (seconds, old style) -> Binance interval."""
    if not text:
        return default
    t = text.strip()
    if t in INTERVALS:
        return t
    low = t.lower()
    if low in _ALIASES:
        return _ALIASES[low]
    if low in INTERVALS:
        return low
    if low.isdigit():
        n = int(low)
        if n < 60:                       # '15' means 15 minutes
            n *= 60
        return min(_SECONDS, key=lambda k: abs(_SECONDS[k] - n))
    raise ChartError(f"Unknown period '{text}'. Try 1m 5m 15m 1h 4h 1d 1w")


def parse_args(args, default_interval="1h", default_bars=120):
    """['btc', '4h', '200', 'btc'] -> (coin, quote, interval, bars). Any order after the coin:
    a number is bars, a period is the interval, a coin name is the quote currency."""
    if not args:
        raise ChartError("Which coin? e.g. /chart btc 4h")
    coin, quote, interval, bars = args[0].lower(), "usdt", default_interval, default_bars
    got_interval = False
    for a in args[1:]:
        if a.isdigit():
            n = int(a)
            # Old style '/fibs btc 60 80': a first bare number under 60 is minutes,
            # or an exact period in seconds; anything else is the number of bars.
            if not got_interval and (n < 60 or n in _SECONDS.values()):
                interval, got_interval = parse_interval(a), True
            else:
                bars = max(20, min(500, n))
        else:
            try:
                interval, got_interval = parse_interval(a, default_interval), True
            except ChartError:
                if a.isalpha() and 2 <= len(a) <= 6:
                    quote = a.lower()
                else:
                    raise
    if coin == quote:
        raise ChartError(f"{coin.upper()} against itself is a flat line.")
    return coin, quote, interval, bars


# ---------- data ----------

def fetch(coin, quote="usdt", interval="1h", bars=120, timeout=15):
    """Binance klines -> DataFrame indexed by open time (UTC), float columns."""
    symbol = (coin + quote).upper()
    resp = requests.get("https://api.binance.com/api/v3/klines",
                        params={"symbol": symbol, "interval": interval, "limit": min(1000, bars + 60)},
                        timeout=timeout)
    if resp.status_code == 400:
        raise ChartError(f"Binance doesn't list {coin.upper()}/{quote.upper()}.")
    resp.raise_for_status()
    return frame(resp.json())


def frame(klines):
    if not klines:
        raise ChartError("No price history returned.")
    df = pd.DataFrame([k[:6] for k in klines], columns=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    return df.set_index("time")


def indicators(df):
    df = df.copy()
    c = df["close"]
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    mid = c.rolling(20).mean()
    sd = c.rolling(20).std()
    df["bb_up"], df["bb_lo"] = mid + 2 * sd, mid - 2 * sd
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = (100 - 100 / (1 + rs)).fillna(100)
    df["vol_ma"] = df["volume"].rolling(20).mean()
    return df


def fib_levels(df, extend=False):
    """Retracement prices measured over the visible swing. In an up-move (low came
    first) 0 is the high and 1 the low; in a down-move the other way round."""
    hi, lo = df["high"].max(), df["low"].min()
    up = df["low"].idxmin() < df["high"].idxmax()
    levels = FIB_LEVELS + (FIB_EXT if extend else [])
    span = hi - lo
    out = []
    for lv in levels:
        price = hi - span * lv if up else lo + span * lv
        out.append((lv, price))
    return out, up


# ---------- formatting ----------

def fmt_price(p):
    if p is None or not math.isfinite(p):
        return "-"
    a = abs(p)
    if a >= 10000:
        return f"{p:,.0f}"
    if a >= 100:
        return f"{p:,.1f}"
    if a >= 1:
        return f"{p:,.2f}"
    if a >= 0.01:
        return f"{p:.4f}"
    return f"{p:.8f}".rstrip("0")


def fmt_vol(v):
    for unit, n in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if v >= n:
            return f"{v / n:.1f}{unit}"
    return f"{v:.0f}"


def summary(df, coin, quote, interval):
    """One-line caption: price, change over the chart, trend and RSI in words."""
    last, first = df["close"].iloc[-1], df["open"].iloc[0]
    chg = (last / first - 1) * 100
    rsi = df["rsi"].iloc[-1]
    e20, e50 = df["ema20"].iloc[-1], df["ema50"].iloc[-1]
    if last > e20 > e50:
        trend = "uptrend (above EMA 20 & 50)"
    elif last < e20 < e50:
        trend = "downtrend (below EMA 20 & 50)"
    else:
        trend = "choppy (between the EMAs)"
    mood = "overbought 🔥" if rsi >= 70 else "oversold 🧊" if rsi <= 30 else "neutral"
    unit = "$" if quote in ("usdt", "usdc", "usd") else ""
    tail = "" if unit else " " + quote.upper()
    arrow = "▲" if chg >= 0 else "▼"
    return (f"{coin.upper()}/{quote.upper()} {interval} · {unit}{fmt_price(last)}{tail} "
            f"{arrow} {chg:+.2f}% over {len(df)} bars · {trend} · RSI {rsi:.0f} {mood}")


# ---------- drawing ----------

def _style(ax):
    ax.set_facecolor(PANEL)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.tick_params(colors=MUTED, labelsize=10, length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")


def _tag(ax, y, text, color, fg=BG):
    """Label stuck to the right edge of the axes at price y."""
    ax.annotate(text, xy=(1, y), xycoords=("axes fraction", "data"), xytext=(6, 0),
                textcoords="offset points", va="center", ha="left", fontsize=10.5,
                fontweight="bold", color=fg, annotation_clip=False,
                bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.2", fc=color, ec="none"))


def _candles(ax, df, x):
    up = (df["close"] >= df["open"]).values
    colors = np.where(up, UP, DOWN)
    width = 0.66
    ax.vlines(x, df["low"], df["high"], colors=colors, linewidth=1.1, zorder=3)
    body_lo = np.minimum(df["open"], df["close"])
    body_h = np.maximum((df["close"] - df["open"]).abs(), (df["high"].max() - df["low"].min()) * 0.0015)
    ax.bar(x, body_h, width, bottom=body_lo, color=colors, edgecolor=colors, linewidth=0.6, zorder=4)
    return colors


def _time_ticks(ax, df, x):
    n = len(df)
    step = max(1, n // 6)
    idx = list(range(0, n, step))
    span = df.index[-1] - df.index[0]
    fmt = "%H:%M" if span <= pd.Timedelta(days=1) else "%d %b %H:%M" if span <= pd.Timedelta(days=7) else "%d %b" \
        if span <= pd.Timedelta(days=400) else "%b %Y"
    ax.set_xticks([x[i] for i in idx])
    ax.set_xticklabels([df.index[i].strftime(fmt) for i in idx])


def render(df, coin, quote="usdt", interval="1h", fibs=False, extend=False, brand="Elon Bot"):
    """Full chart. `df` has OHLCV and already goes through indicators()."""
    df = df.dropna(subset=["close"])
    x = np.arange(len(df))
    last, first = df["close"].iloc[-1], df["open"].iloc[0]
    chg = (last / first - 1) * 100
    accent = UP if chg >= 0 else DOWN

    fig = plt.figure(figsize=(10, 12.5), dpi=110, facecolor=BG)
    gs = gridspec.GridSpec(4, 1, height_ratios=[0.9, 6, 1.4, 1.7], hspace=0.06,
                           left=0.04, right=0.86, top=0.985, bottom=0.04)
    head = fig.add_subplot(gs[0])
    ax = fig.add_subplot(gs[1])
    axv = fig.add_subplot(gs[2], sharex=ax)
    axr = fig.add_subplot(gs[3], sharex=ax)

    # header
    head.axis("off")
    head.set_facecolor(BG)
    head.text(0.0, 0.72, f"{coin.upper()} / {quote.upper()}", color=TEXT, fontsize=30,
              fontweight="bold", transform=head.transAxes, va="center")
    head.text(0.0, 0.18, f"{interval} · {len(df)} bars   H {fmt_price(df['high'].max())}   "
              f"L {fmt_price(df['low'].min())}", color=MUTED, fontsize=13,
              transform=head.transAxes, va="center")
    head.text(0.60, 0.18, "━ EMA 20", color=EMA20, fontsize=13, fontweight="bold",
              transform=head.transAxes, va="center")
    head.text(0.76, 0.18, "━ EMA 50", color=EMA50, fontsize=13, fontweight="bold",
              transform=head.transAxes, va="center")
    head.text(1.16, 0.72, fmt_price(last), color=TEXT, fontsize=30, fontweight="bold",
              transform=head.transAxes, ha="right", va="center")
    pill = f"{'▲' if chg >= 0 else '▼'} {chg:+.2f}%"
    head.text(1.16, 0.16, pill, color=BG, fontsize=14, fontweight="bold", transform=head.transAxes,
              ha="right", va="center",
              bbox=dict(boxstyle="round,pad=0.35,rounding_size=0.4", fc=accent, ec="none"))

    # price panel
    _style(ax)
    ax.fill_between(x, df["bb_lo"], df["bb_up"], color=BAND, alpha=0.07, linewidth=0, zorder=1)
    ax.plot(x, df["bb_up"], color=BAND, alpha=0.25, linewidth=0.8, zorder=1)
    ax.plot(x, df["bb_lo"], color=BAND, alpha=0.25, linewidth=0.8, zorder=1)
    ax.plot(x, df["ema50"], color=EMA50, linewidth=1.6, zorder=2, label="EMA 50")
    ax.plot(x, df["ema20"], color=EMA20, linewidth=1.6, zorder=2, label="EMA 20")
    colors = _candles(ax, df, x)

    lo, hi = df["low"].min(), df["high"].max()
    if fibs:
        levels, up = fib_levels(df, extend=extend)
        prices = [p for _, p in levels]
        lo, hi = min(lo, *prices), max(hi, *prices)
        gz = [p for lv, p in levels if lv in (0.5, 0.618)]
        ax.axhspan(min(gz), max(gz), color=GOLD, alpha=0.10, zorder=0)
        for lv, p in levels:
            ext = lv > 1
            ax.axhline(p, color=GOLD if lv in (0.5, 0.618) else MUTED, linewidth=1.0,
                       linestyle=(0, (4, 3)) if ext else "-", alpha=0.7 if not ext else 0.55, zorder=1)
            ax.text(x[0] + 0.5, p, f" {lv:g}  {fmt_price(p)} ", color=GOLD if lv in (0.5, 0.618) else TEXT,
                    fontsize=9.5, va="bottom", ha="left", alpha=0.9, zorder=5,
                    bbox=dict(boxstyle="round,pad=0.15", fc=BG, ec="none", alpha=0.7))
    pad = (hi - lo) * 0.06
    ax.set_ylim(lo - pad, hi + pad)
    ax.set_xlim(-1, len(df) + 1)

    ax.axhline(last, color=accent, linewidth=1.0, linestyle=(0, (2, 2)), zorder=5)
    _tag(ax, last, fmt_price(last), accent)
    ax.tick_params(labelbottom=False)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: fmt_price(v)))
    ax.text(0.5, 0.5, brand, transform=ax.transAxes, fontsize=46, color=TEXT, alpha=0.035,
            ha="center", va="center", fontweight="bold", zorder=0)

    # volume
    _style(axv)
    axv.bar(x, df["volume"], 0.66, color=colors, alpha=0.55, linewidth=0)
    axv.plot(x, df["vol_ma"], color=MUTED, linewidth=1.2)
    axv.set_ylim(0, df["volume"].max() * 1.15)
    axv.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: fmt_vol(v)))
    axv.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(2))
    axv.text(0.005, 0.86, "Volume", transform=axv.transAxes, color=MUTED, fontsize=10.5)
    axv.tick_params(labelbottom=False)

    # RSI
    _style(axr)
    rsi = df["rsi"]
    axr.axhspan(70, 100, color=DOWN, alpha=0.08)
    axr.axhspan(0, 30, color=UP, alpha=0.08)
    for lvl in (30, 70):
        axr.axhline(lvl, color=MUTED, linewidth=0.8, linestyle=(0, (3, 3)))
    axr.plot(x, rsi, color="#C084FC", linewidth=1.6)
    axr.fill_between(x, rsi, 70, where=rsi >= 70, color=DOWN, alpha=0.35, interpolate=True)
    axr.fill_between(x, rsi, 30, where=rsi <= 30, color=UP, alpha=0.35, interpolate=True)
    axr.set_ylim(0, 100)
    axr.set_yticks([30, 70])
    r_last = rsi.iloc[-1]
    _tag(axr, r_last, f"{r_last:.0f}", DOWN if r_last >= 70 else UP if r_last <= 30 else "#C084FC")
    axr.text(0.005, 0.84, "RSI 14", transform=axr.transAxes, color=MUTED, fontsize=10.5)
    _time_ticks(axr, df, x)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()


def render_spark(df, coin, quote="usdt", label="24h", brand="Elon Bot"):
    """Compact card: area chart of closes with price and change. For /line."""
    c = df["close"]
    x = np.arange(len(c))
    last, first = c.iloc[-1], df["open"].iloc[0]
    chg = (last / first - 1) * 100
    accent = UP if chg >= 0 else DOWN
    fig = plt.figure(figsize=(10, 4.6), dpi=110, facecolor=BG)
    ax = fig.add_axes([0.03, 0.06, 0.94, 0.56])
    ax.axis("off")
    ax.set_facecolor(BG)
    lo, hi = c.min(), c.max()
    pad = (hi - lo) * 0.08 or last * 0.001
    ax.set_ylim(lo - pad, hi + pad)
    ax.set_xlim(0, len(c) - 1)
    ax.plot(x, c, color=accent, linewidth=2.6, solid_capstyle="round")
    # fading fill: several stacked fills with increasing transparency
    base = lo - pad
    for i, a in enumerate(np.linspace(0.22, 0.02, 8)):
        top = base + (c - base) * (1 - i / 8)
        ax.fill_between(x, base, top, color=accent, alpha=a / 3, linewidth=0)
    ax.scatter([x[-1]], [last], s=80, color=accent, zorder=5)
    ax.scatter([x[-1]], [last], s=380, color=accent, alpha=0.18, zorder=4)
    i_hi, i_lo = int(np.argmax(c.values)), int(np.argmin(c.values))
    def edge(i):
        return "left" if i < len(c) * 0.12 else "right" if i > len(c) * 0.88 else "center"
    ax.annotate(f"H {fmt_price(hi)}", (x[i_hi], hi), xytext=(0, 9), textcoords="offset points",
                ha=edge(i_hi), color=MUTED, fontsize=11, annotation_clip=False)
    ax.annotate(f"L {fmt_price(lo)}", (x[i_lo], lo), xytext=(0, -17), textcoords="offset points",
                ha=edge(i_lo), color=MUTED, fontsize=11, annotation_clip=False)
    fig.text(0.035, 0.86, f"{coin.upper()} / {quote.upper()}", color=TEXT, fontsize=26, fontweight="bold",
             va="center")
    fig.text(0.035, 0.73, f"{label} · {brand}", color=MUTED, fontsize=13, va="center")
    fig.text(0.965, 0.86, fmt_price(last), color=TEXT, fontsize=30, fontweight="bold", ha="right",
             va="center")
    fig.text(0.965, 0.72, f"{'▲' if chg >= 0 else '▼'} {chg:+.2f}%", color=BG, fontsize=14,
             fontweight="bold", ha="right", va="center",
             bbox=dict(boxstyle="round,pad=0.35,rounding_size=0.4", fc=accent, ec="none"))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()


def chart_png(args, fibs=False, extend=False, default_interval="1h", default_bars=120):
    """Parse command args, fetch, render. Returns (png, caption). Blocking: run in an executor."""
    coin, quote, interval, bars = parse_args(args, default_interval, default_bars)
    df = indicators(fetch(coin, quote, interval, bars)).tail(bars)
    return render(df, coin, quote, interval, fibs=fibs, extend=extend), summary(df, coin, quote, interval)


def spark_png(args):
    coin, quote, _, _ = parse_args(args or ["btc"], "5m", 288)
    df = fetch(coin, quote, "5m", 288).tail(288)
    chg = (df["close"].iloc[-1] / df["open"].iloc[0] - 1) * 100
    caption = f"{coin.upper()}/{quote.upper()} 24h · {fmt_price(df['close'].iloc[-1])} ({chg:+.2f}%)"
    return render_spark(df, coin, quote), caption
