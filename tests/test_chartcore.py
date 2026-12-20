"""Chart tests. Need pandas + matplotlib, so they run in CI's 'import' job
(which installs the bot's dependencies) and are skipped in the bare test job."""
import unittest

try:
    from bot import chartcore as c
except ImportError:  # pragma: no cover
    c = None


def klines(n=150, start=100.0, step=0.4):
    rows, p = [], start
    for i in range(n):
        o, cl = p, p + (step if i % 3 else -step * 1.5)
        rows.append([1_766_000_000_000 + i * 3_600_000, o, max(o, cl) + 0.3, min(o, cl) - 0.3, cl, 10 + i % 7])
        p = cl
    return rows


@unittest.skipIf(c is None, "needs pandas and matplotlib")
class Charts(unittest.TestCase):
    def test_parse_args(self):
        self.assertEqual(c.parse_args(["btc"]), ("btc", "usdt", "1h", 120))
        self.assertEqual(c.parse_args(["sol", "4h", "200"]), ("sol", "usdt", "4h", 200))
        self.assertEqual(c.parse_args(["eth", "btc"]), ("eth", "btc", "1h", 120))
        self.assertEqual(c.parse_args(["ada", "15"]), ("ada", "usdt", "15m", 120))       # minutes
        self.assertEqual(c.parse_args(["btc", "60", "80"]), ("btc", "usdt", "1m", 80))   # old seconds style
        self.assertEqual(c.parse_args(["btc", "D"]), ("btc", "usdt", "1d", 120))
        with self.assertRaises(c.ChartError):
            c.parse_args([])
        with self.assertRaises(c.ChartError):
            c.parse_args(["btc", "btc"])

    def test_fmt_price(self):
        self.assertEqual(c.fmt_price(97123.4), "97,123")
        self.assertEqual(c.fmt_price(3594.12), "3,594.1")
        self.assertEqual(c.fmt_price(1.2345), "1.23")
        self.assertEqual(c.fmt_price(0.41481), "0.4148")
        self.assertEqual(c.fmt_price(0.00001234), "0.00001234")

    def test_fib_levels_follow_the_swing(self):
        df = c.frame(klines())
        levels, up = c.fib_levels(df)
        self.assertTrue(up)                                   # drifts upward
        self.assertAlmostEqual(levels[0][1], df["high"].max())
        self.assertAlmostEqual(levels[-1][1], df["low"].min())
        ext, _ = c.fib_levels(df, extend=True)
        self.assertEqual([lv for lv, _ in ext][-2:], [1.272, 1.618])

    def test_render_and_summary(self):
        df = c.indicators(c.frame(klines())).tail(120)
        for kwargs in ({}, {"fibs": True}, {"fibs": True, "extend": True}):
            png = c.render(df, "btc", "usdt", "1h", **kwargs)
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(c.render_spark(df, "eth")[:4], b"\x89PNG")
        text = c.summary(df, "btc", "usdt", "1h")
        self.assertIn("BTC/USDT 1h", text)
        self.assertIn("RSI", text)


if __name__ == "__main__":
    unittest.main()
