"""Button callback data must stay within Telegram's 64-byte limit and round-trip.
Needs the bot's dependencies and env, so it runs in CI's 'import' job."""
import unittest

try:
    import bot.bot  # noqa: F401  (load the app first, as in production)
    from bot import trading as t
    WHY = ""
except (Exception, SystemExit) as e:  # no aiogram / bot settings in the bare test job
    t, WHY = None, repr(e)

OWNER = "1234567890123"   # longer than real Telegram ids today


@unittest.skipIf(t is None, "needs the bot's dependencies: " + WHY)
class Callbacks(unittest.TestCase):
    def test_lengths(self):
        datas = [t._cb("put", "pepeusdc", OWNER, 12.5, 14, "1000", "b"),
                 t._scb("pepeusdc", OWNER, "1000", "b"),
                 t._rcb("limitsell", "pepeusdc", OWNER, -20, "f100", "s"),
                 f"q|{OWNER}|c|1234", f"m|{OWNER}|positions"]
        for data in datas:
            self.assertLessEqual(len(data.encode()), 64, data)

    def test_round_trip(self):
        _, k, coin, owner, pct, days, amt, act = t._cb("call", "sol", OWNER, 5, 7, "25p", "s").split("|")
        self.assertEqual((k, coin, owner, float(pct), int(days), amt, act), ("c", "sol", OWNER, 5.0, 7, "25p", "s"))
        _, code, coin, owner, pct, amt, act = t._rcb("stop", "eth", OWNER, -10, "f50", "b").split("|")
        self.assertEqual((t.ORDER_KINDS[code], float(pct), amt), ("stop", -10.0, "f50"))

    def test_amount_codes(self):
        self.assertEqual(t._amount_text("25p"), "25%")
        self.assertEqual(t._amount_label("25p"), "25% cash")
        self.assertEqual(t._amount_label("250"), "$250")

    def test_money_problem(self):
        from tests.fakeredis import FakeRedis
        t.r, t.gamecore  # module globals used below
        old = t.r
        try:
            t.r = FakeRedis()
            t.gamecore.get_user_bag_score(t.r, "-1", "9")            # $1000 starting cash
            self.assertIsNone(t._money_problem("250", 250, "-1", "9"))
            self.assertIn("only have $1000", t._money_problem("5000", 5000, "-1", "9"))
            t.gamecore.user_spent_usd(t.r, "-1", "9", 1000, "btc")   # all in coins now
            self.assertEqual(t._money_problem("25p", 0, "-1", "9"), t.NO_CASH)
            self.assertEqual(t._money_problem("100", 100, "-1", "9"), t.NO_CASH)
            self.assertTrue(t._broke("-1", "9"))
        finally:
            t.r = old

    def test_keyboards_build(self):
        kb = t._keyboard("put", "btc", OWNER, 5, 3, "0")
        self.assertEqual(len(kb.inline_keyboard), 5)
        for row in kb.inline_keyboard:
            for b in row:
                self.assertLessEqual(len(b.callback_data.encode()), 64)


@unittest.skipIf(t is None, "needs the bot's dependencies: " + WHY)
class QuickTrade(unittest.TestCase):
    def test_callbacks_fit(self):
        from bot import quicktrade as q
        for data in (q._gcb("pepeusdc", OWNER, "100p", "b"), q._dcb("pepeusdc", OWNER, 100, "b")):
            self.assertLessEqual(len(data.encode()), 64, data)

    def test_bare_filter(self):
        from bot import quicktrade as q

        class Msg:
            def __init__(self, args):
                self.args = args

            def get_args(self):
                return self.args
        self.assertTrue(q._bare(Msg("")))
        self.assertTrue(q._bare(Msg("  ")))
        self.assertFalse(q._bare(Msg("btc")))
