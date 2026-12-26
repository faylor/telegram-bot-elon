"""MoonBot Pro/Shark rules. Uses pandas (chartcore.indicators), so it is skipped in the
bare test job and runs in CI's import job."""
import unittest

try:
    from bot import robotcore as rc
    from bot import chartcore as cc
except ImportError:  # pragma: no cover
    rc = None


def frame(closes):
    rows = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        rows.append([1_766_000_000_000 + i * 3_600_000, o, max(o, c) * 1.002, min(o, c) * 0.998, c, 100])
    return cc.indicators(cc.frame(rows))


def trend(start, step, n=120, wiggle=0.0):
    out, p = [], start
    for i in range(n):
        p = p * (1 + step) * (1 + (wiggle if i % 4 == 0 else -wiggle / 3))
        out.append(p)
    return out


@unittest.skipIf(rc is None, "needs pandas")
class Rules(unittest.TestCase):
    def test_uptrend_with_pullback_is_bought(self):
        up = trend(100, 0.0015, wiggle=0.02)   # rising with regular pullbacks
        a = rc.assess(frame(up))
        self.assertTrue(a["trend_up"])
        self.assertIsNotNone(rc.entry_score(a, rc.LEVELS[2]))

    def test_downtrend_and_spike_are_not(self):
        self.assertIsNone(rc.entry_score(rc.assess(frame(trend(100, -0.003))), rc.LEVELS[2]))
        spike = trend(100, 0.001)[:-6] + [112, 118, 125, 131, 138, 146]
        a = rc.assess(frame(spike))
        self.assertIsNone(rc.entry_score(a, rc.LEVELS[2]))     # RSI too hot / too stretched

    def test_market_mode(self):
        self.assertEqual(rc.market_mode(rc.assess(frame(trend(100, -0.003)))), "bear")
        self.assertEqual(rc.market_mode(rc.assess(frame(trend(100, 0.003)))), "bull")

    def test_short_score(self):
        down = trend(100, -0.002, wiggle=0.008)
        a = rc.assess(frame(down))
        if 30 <= a["rsi"] <= 50:
            self.assertIsNotNone(rc.short_score(a))
        self.assertIsNone(rc.short_score(rc.assess(frame(trend(100, 0.003)))))


@unittest.skipIf(rc is None, "needs pandas")
class Exits(unittest.TestCase):
    cfg = None

    def setUp(self):
        self.cfg = rc.LEVELS[2]

    def test_stop(self):
        self.assertEqual(rc.exit_action(self.cfg, 100, 94.9, 100, 1, False), (1.0, "stop"))

    def test_half_then_trail(self):
        self.assertEqual(rc.exit_action(self.cfg, 100, 108.5, 108.5, 1, False), (0.5, "half"))
        self.assertIsNone(rc.exit_action(self.cfg, 100, 110, 112, 1, True))       # -1.8% from peak
        self.assertEqual(rc.exit_action(self.cfg, 100, 107.4, 112, 1, True), (1.0, "trail"))

    def test_no_trail_before_profit(self):
        self.assertIsNone(rc.exit_action(self.cfg, 100, 99, 102, 1, False))

    def test_time_out_only_when_flat(self):
        self.assertEqual(rc.exit_action(self.cfg, 100, 101, 101, 80, False), (1.0, "time"))
        self.assertIsNone(rc.exit_action(self.cfg, 100, 104, 104, 80, False))

    def test_cover(self):
        shark = rc.LEVELS[3]
        self.assertEqual(rc.cover_action(shark, {"entry": 100}, 92, False), "profit")
        self.assertEqual(rc.cover_action(shark, {"entry": 100}, 99, True), "trend")
        self.assertIsNone(rc.cover_action(shark, {"entry": 100}, 99, False))

    def test_sizing(self):
        self.assertAlmostEqual(rc.position_size(self.cfg, 10000, 0, 0), 4800)
        self.assertAlmostEqual(rc.position_size(self.cfg, 5200, 4800, 1), 4800)
        self.assertEqual(rc.position_size(self.cfg, 5200, 4800, 2), 0)
        self.assertEqual(rc.position_size(self.cfg, 3, 9997, 1), 0)              # crumbs

    def test_levels(self):
        self.assertEqual(rc.level_cfg(9)["name"], "Pro")
        self.assertEqual(rc.level_cfg("3")["name"], "Shark")


if __name__ == "__main__":
    unittest.main()
