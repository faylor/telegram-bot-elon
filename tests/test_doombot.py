"""DoomBot mirrors MoonBot. Needs the bot's dependencies, so it runs in CI's import job."""
import asyncio
import unittest
from unittest import mock

try:
    import bot.bot  # noqa: F401  (load the app first, as in production)
    from bot import doombot as dm
    from bot import derivcore, gamecore
    from tests.fakeredis import FakeRedis
    WHY = ""
except (Exception, SystemExit) as e:  # pragma: no cover
    dm, WHY = None, repr(e)

CHAT = "-100999"


@unittest.skipIf(dm is None, "needs the bot's dependencies: " + WHY)
class Mirror(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        self.prices = {"sol": 100.0, "eth": 3000.0}
        patches = [mock.patch.object(dm, "r", self.r), mock.patch.object(derivcore, "json", derivcore.json),
                   mock.patch.object(dm, "_price", lambda c: self.prices.get(c, 0)),
                   mock.patch.object(dm, "_vol", lambda c: 0.8),
                   mock.patch.object(dm.bot, "send_message", mock.AsyncMock())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.said = dm.bot.send_message

    def run_(self, *a, **k):
        asyncio.run(dm.mirror(CHAT, *a, **k))

    def cash(self):
        return gamecore.get_user_bag_score(self.r, CHAT, dm.DOOM_ID)[1]

    def test_buy_then_sell_is_short_then_cover(self):
        self.run_("buy", "sol", 500, 100.0, moon_worth=2000)
        self.assertEqual(len(derivcore.load(self.r, CHAT, dm.DOOM_ID)["shorts"]), 1)
        self.assertLess(self.cash(), 1500.01)                 # 2000 start - 500 stake - fee
        self.prices["sol"] = 90.0
        self.run_("sell", "sol", price=90.0)
        self.assertEqual(derivcore.load(self.r, CHAT, dm.DOOM_ID)["shorts"], [])
        self.assertGreater(self.cash(), 2000)                 # the short made money

    def test_short_then_cover_is_buy_then_sell(self):
        self.run_("short", "eth", 300, 3000.0, moon_worth=1000)
        self.assertIsNotNone(gamecore.get_position(self.r, CHAT, "eth", dm.DOOM_ID))
        self.run_("cover", "eth", price=3300.0)
        self.assertIsNone(gamecore.get_position(self.r, CHAT, "eth", dm.DOOM_ID))

    def test_put_becomes_call(self):
        self.run_("put", "sol", 100, 100.0, days=3, strike_pct=10, moon_worth=1000)
        opts = derivcore.load(self.r, CHAT, dm.DOOM_ID)["options"]
        self.assertEqual((opts[0]["kind"], round(opts[0]["strike"])), ("call", 110))

    def test_stake_capped_by_cash_and_off_switch(self):
        self.run_("buy", "sol", 5000, 100.0, moon_worth=1000)
        short = derivcore.load(self.r, CHAT, dm.DOOM_ID)["shorts"][0]
        self.assertAlmostEqual(short["collateral"], 1000 / (1 + dm.FEE))     # all its cash, fee included
        self.assertAlmostEqual(self.cash(), 0, places=6)
        dm._save(CHAT, {"on": False})
        self.run_("short", "eth", 10, 3000.0)
        self.assertIsNone(gamecore.get_position(self.r, CHAT, "eth", dm.DOOM_ID))

    def test_bag_created_once_from_moonbot_worth(self):
        self.assertTrue(dm.ensure_bag(CHAT, 8643.2))
        self.assertFalse(dm.ensure_bag(CHAT, 1))
        self.assertAlmostEqual(self.cash(), 8643.2)

    def test_no_default_bag_without_moonbot_worth(self):
        self.run_("put", "sol", 100, 100.0)            # first move isn't a buy, no worth given
        self.assertFalse(dm.has_bag(CHAT))
        self.run_("put", "sol", 100, 100.0, moon_worth=7000)
        self.assertTrue(dm.has_bag(CHAT))
        self.assertAlmostEqual(dm.player_worth(CHAT, dm.DOOM_ID), 7000, delta=15)   # call at fair value

    def test_match_evens_the_totals_and_keeps_positions(self):
        moon = "12345"
        gamecore.get_user_bag_score(self.r, CHAT, moon)               # $1000
        gamecore.buy(self.r, CHAT, moon, "eth", 400, 3000.0)          # cash 600 + 400 in ETH
        dm.ensure_bag(CHAT, 250)
        self.run_("buy", "sol", 100, 100.0)                           # a short on SOL
        moon_total, before, after = dm.match(CHAT, moon)
        self.assertAlmostEqual(moon_total, 1000)
        self.assertLess(before, 300)
        self.assertAlmostEqual(after, 1000, places=2)
        self.assertEqual(len(derivcore.load(self.r, CHAT, dm.DOOM_ID)["shorts"]), 1)

    def test_name_lookup(self):
        member = asyncio.run(dm.bot.get_chat_member(CHAT, dm.DOOM_ID))
        self.assertEqual(member.user.first_name, "DoomBot")


if __name__ == "__main__":
    unittest.main()
