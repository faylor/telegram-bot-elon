import json
import unittest

from bot import derivcore as d
from bot import gamecore as g
from bot.keys import FEE, SCORE_KEY
from tests.fakeredis import FakeRedis

CHAT, AL = "-100777", "111"
DAY = d.DAY


def balance(r):
    return json.loads(r.get(SCORE_KEY.format(chat_id=CHAT, user_id=AL)))["usdt"]


def trades(r):
    return json.loads(r.get(SCORE_KEY.format(chat_id=CHAT, user_id=AL)))["trades"]


class Pricing(unittest.TestCase):
    def test_put_call_parity(self):
        s, k, days, vol = 100.0, 95.0, 7, 0.8
        call = d.bs_price("call", s, k, days, vol)
        put = d.bs_price("put", s, k, days, vol)
        self.assertAlmostEqual(call - put, s - k, places=6)

    def test_further_out_is_cheaper_and_longer_is_dearer(self):
        self.assertGreater(d.bs_price("put", 100, 95, 3, 0.8), d.bs_price("put", 100, 85, 3, 0.8))
        self.assertGreater(d.bs_price("put", 100, 95, 7, 0.8), d.bs_price("put", 100, 95, 1, 0.8))

    def test_vol_clamped(self):
        self.assertEqual(d.annual_vol([100] * 30), d.MIN_VOL)
        self.assertEqual(d.annual_vol([100, 300, 100, 300, 100]), d.MAX_VOL)
        self.assertEqual(d.annual_vol([1]), 0.8)

    def test_parse(self):
        self.assertAlmostEqual(d.parse_strike(None, 100, "put"), 95)
        self.assertAlmostEqual(d.parse_strike("-10%", 100, "put"), 90)
        self.assertAlmostEqual(d.parse_strike("+10%", 100, "call"), 110)
        self.assertAlmostEqual(d.parse_strike("10%", 100, "call"), 110)
        self.assertEqual(d.parse_strike("65,000", 70000, "put"), 65000)
        self.assertEqual(d.parse_days("7d"), 7)
        self.assertEqual(d.parse_days(""), 3)
        with self.assertRaises(ValueError):
            d.parse_days("30d")


class Options(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        g.get_user_bag_score(self.r, CHAT, AL)  # $1000

    def test_buy_put_pays_premium_and_edge_to_parking(self):
        c = d.open_option(self.r, CHAT, AL, "put", "btc", 100.0, 95.0, 3, 100, 0.8, now=0)
        self.assertNotIn("error", c)
        self.assertEqual(balance(self.r), 900)
        self.assertEqual(trades(self.r), 1)
        self.assertAlmostEqual(g.get_parking(self.r, CHAT), 100 * (1 - 1 / d.HOUSE_EDGE))
        self.assertAlmostEqual(c["qty"] * c["premium"], 100)

    def test_put_in_the_money_pays_out_at_expiry(self):
        c = d.open_option(self.r, CHAT, AL, "put", "btc", 100.0, 95.0, 3, 100, 0.8, now=0)
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 80.0, now=2 * DAY), [])  # not yet
        events = d.process(self.r, CHAT, AL, lambda coin: 80.0, now=3 * DAY)
        self.assertEqual(events[0]["type"], "option_expired")
        self.assertAlmostEqual(events[0]["payout"], 15 * c["qty"])
        self.assertAlmostEqual(balance(self.r), 900 + 15 * c["qty"])
        self.assertEqual(trades(self.r), 1)  # settlement is free
        self.assertFalse(d.has_anything(self.r, CHAT, AL))

    def test_call_out_of_the_money_expires_worthless(self):
        d.open_option(self.r, CHAT, AL, "call", "eth", 100.0, 110.0, 1, 50, 0.8, now=0)
        events = d.process(self.r, CHAT, AL, lambda coin: 105.0, now=DAY)
        self.assertEqual(events[0]["payout"], 0)
        self.assertAlmostEqual(events[0]["pnl"], -50)
        self.assertEqual(balance(self.r), 950)

    def test_no_price_waits(self):
        d.open_option(self.r, CHAT, AL, "put", "btc", 100.0, 95.0, 1, 50, 0.8, now=0)
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 0, now=DAY), [])
        self.assertTrue(d.has_anything(self.r, CHAT, AL))

    def test_cant_overspend(self):
        self.assertEqual(d.open_option(self.r, CHAT, AL, "put", "btc", 100.0, 95.0, 3, 5000, 0.8, 0),
                         {"error": "balance"})
        self.assertFalse(d.has_anything(self.r, CHAT, AL))


class Shorts(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        g.get_user_bag_score(self.r, CHAT, AL)

    def test_short_profit_on_drop(self):
        s = d.open_short(self.r, CHAT, AL, "sol", 100.0, 500, now=0)
        self.assertAlmostEqual(balance(self.r), 500 - 500 * FEE)
        events = d.cover(self.r, CHAT, AL, lambda coin: 80.0, "sol")
        gross = 500 + (100 - 80) * s["coins"]          # +$100
        self.assertAlmostEqual(events[0]["returned"], gross * (1 - FEE))
        self.assertAlmostEqual(balance(self.r), 500 - 500 * FEE + gross * (1 - FEE))
        self.assertEqual(trades(self.r), 2)
        self.assertFalse(d.has_anything(self.r, CHAT, AL))

    def test_short_loss_on_rise_and_cover_by_id(self):
        s = d.open_short(self.r, CHAT, AL, "sol", 100.0, 500, now=0)
        events = d.cover(self.r, CHAT, AL, lambda coin: 150.0, str(s["id"]))
        self.assertAlmostEqual(events[0]["returned"], 250 * (1 - FEE))

    def test_liquidation(self):
        s = d.open_short(self.r, CHAT, AL, "doge", 1.0, 100, now=0)
        self.assertAlmostEqual(s["liquidation"], 1.9)
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 1.8, now=1), [])
        events = d.process(self.r, CHAT, AL, lambda coin: 1.95, now=2)
        self.assertEqual(events[0]["type"], "short_liquidated")
        self.assertAlmostEqual(events[0]["returned"], 5 * (1 - FEE))   # 100 - 95 loss
        self.assertFalse(d.has_anything(self.r, CHAT, AL))

    def test_wipeout_never_negative(self):
        d.open_short(self.r, CHAT, AL, "doge", 1.0, 100, now=0)
        events = d.cover(self.r, CHAT, AL, lambda coin: 5.0, "doge")
        self.assertEqual(events[0]["returned"], 0)

    def test_cover_nothing(self):
        self.assertEqual(d.cover(self.r, CHAT, AL, lambda coin: 1.0, "btc"), [])


class Orders(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        g.get_user_bag_score(self.r, CHAT, AL)

    def test_limit_buy_reserves_then_fills(self):
        o = d.place_order(self.r, CHAT, AL, "limitbuy", "btc", 90.0, amount=300, now=0)
        self.assertEqual(balance(self.r), 700)
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 95.0, now=1), [])
        events = d.process(self.r, CHAT, AL, lambda coin: 89.0, now=2)
        self.assertEqual(events[0]["type"], "order_filled")
        self.assertEqual(balance(self.r), 700)
        self.assertAlmostEqual(g.get_position(self.r, CHAT, "btc", AL)["coins"], 300 / 89)
        self.assertEqual(trades(self.r), 1)  # counted at fill, not when placed
        self.assertNotIn(o["id"], [x["id"] for x in d.load(self.r, CHAT, AL)["orders"]])

    def test_cancel_refunds(self):
        o = d.place_order(self.r, CHAT, AL, "limitbuy", "btc", 90.0, amount=300, now=0)
        self.assertEqual(d.cancel(self.r, CHAT, AL, o["id"])["id"], o["id"])
        self.assertEqual(balance(self.r), 1000)
        self.assertIsNone(d.cancel(self.r, CHAT, AL, o["id"]))

    def test_stop_sells_all(self):
        g.buy(self.r, CHAT, AL, "eth", 500, 100.0)
        d.place_order(self.r, CHAT, AL, "stop", "eth", 90.0, now=0)
        events = d.process(self.r, CHAT, AL, lambda coin: 88.0, now=1)
        self.assertEqual(events[0]["kind"], "stop")
        self.assertIsNone(g.get_position(self.r, CHAT, "eth", AL))
        self.assertAlmostEqual(balance(self.r), 500 + 5 * 88 * (1 - FEE))
        self.assertAlmostEqual(g.get_parking(self.r, CHAT), 5 * 88 * FEE)

    def test_limit_sell_half(self):
        g.buy(self.r, CHAT, AL, "eth", 500, 100.0)
        d.place_order(self.r, CHAT, AL, "limitsell", "eth", 120.0, fraction=0.5, now=0)
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 119.0, now=1), [])
        d.process(self.r, CHAT, AL, lambda coin: 121.0, now=2)
        self.assertAlmostEqual(g.get_position(self.r, CHAT, "eth", AL)["coins"], 2.5)

    def test_sell_order_needs_holding_and_drops_if_sold_meanwhile(self):
        self.assertEqual(d.place_order(self.r, CHAT, AL, "stop", "eth", 90.0, now=0),
                         {"error": "not_held"})
        g.buy(self.r, CHAT, AL, "eth", 500, 100.0)
        d.place_order(self.r, CHAT, AL, "stop", "eth", 90.0, now=0)
        g.sell(self.r, CHAT, AL, "eth", 5, 100.0, buy_price=100.0)
        events = d.process(self.r, CHAT, AL, lambda coin: 80.0, now=1)
        self.assertEqual(events[0]["type"], "order_dropped")

    def test_limit_buy_more_than_balance(self):
        self.assertEqual(d.place_order(self.r, CHAT, AL, "limitbuy", "btc", 90.0, amount=2000),
                         {"error": "balance"})


class Value(unittest.TestCase):
    def test_ladder_value(self):
        r = FakeRedis()
        g.get_user_bag_score(r, CHAT, AL)
        c = d.open_option(r, CHAT, AL, "put", "btc", 100.0, 95.0, 3, 100, 0.8, now=0)
        d.open_short(r, CHAT, AL, "sol", 10.0, 200, now=0)
        d.place_order(r, CHAT, AL, "limitbuy", "eth", 50.0, amount=100, now=0)
        prices = {"btc": 90.0, "sol": 8.0, "eth": 60.0}
        v = d.value(r, CHAT, AL, prices.get)
        self.assertAlmostEqual(v, 5 * c["qty"] + (200 + 2 * 20) + 100)


if __name__ == "__main__":
    unittest.main()


class ParseOptionArgs(unittest.TestCase):
    def p(self, text, spot=2.0, kind="put"):
        return d.parse_option_args(text.split(), spot, kind)

    def test_mikes_command(self):
        a = self.p("-3% 1000")
        self.assertAlmostEqual(a["strike"], 1.94)
        self.assertEqual((a["days"], a["amount"]), (3, "1000"))

    def test_any_order_and_dollar(self):
        a = self.p("$250 7d -10%")
        self.assertEqual((a["pct"], a["days"], a["amount"]), (10.0, 7, "250"))
        self.assertEqual(self.p("1000 -3%")["amount"], "1000")

    def test_bare_price_is_strike_when_near(self):
        a = self.p("1.8 200")
        self.assertEqual((a["strike"], a["amount"]), (1.8, "200"))
        self.assertEqual(self.p("200", spot=95000)["amount"], "200")
        self.assertEqual(self.p("90000 200", spot=95000)["strike"], 90000)

    def test_percent_of_cash_after_strike(self):
        a = self.p("-5% 25%")
        self.assertEqual((a["pct"], a["amount"]), (5.0, "25%"))

    def test_call_and_defaults(self):
        a = self.p("", kind="call")
        self.assertAlmostEqual(a["strike"], 2.1)
        self.assertEqual((a["days"], a["amount"]), (3, None))
        self.assertAlmostEqual(self.p("+10%", kind="call")["strike"], 2.2)

    def test_bad(self):
        with self.assertRaises(ValueError):
            self.p("30d")
        with self.assertRaises(ValueError):
            self.p("100 200 300")


class OptionValue(unittest.TestCase):
    def test_open_put_counts_its_time_value(self):
        r = FakeRedis()
        g.get_user_bag_score(r, CHAT, AL)
        c = d.open_option(r, CHAT, AL, "put", "btc", 100.0, 95.0, 3, 100, 0.8, now=0)
        spot = lambda coin: 100.0
        # out of the money: payout-if-expired-now is 0, but it's worth ~ the fair premium
        self.assertEqual(d.value(r, CHAT, AL, spot), 0)
        fair = d.value(r, CHAT, AL, spot, vol_fn=lambda coin: 0.8, now=1)
        self.assertAlmostEqual(fair, 100 / d.HOUSE_EDGE, delta=0.5)
        # at expiry it's just the payout
        self.assertEqual(d.value(r, CHAT, AL, spot, vol_fn=lambda coin: 0.8, now=3 * DAY), 0)
        self.assertAlmostEqual(d.value(r, CHAT, AL, lambda coin: 90.0, vol_fn=lambda coin: 0.8, now=3 * DAY),
                               5 * c["qty"])


class SellEarlyAndWarn(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        g.get_user_bag_score(self.r, CHAT, AL)
        self.c = d.open_option(self.r, CHAT, AL, "put", "btc", 100.0, 95.0, 3, 100, 0.8, now=0)

    def test_sell_back_at_fair_less_edge(self):
        fair = d.option_mark(self.c, 90.0, 0.8, DAY)
        e = d.sell_option(self.r, CHAT, AL, self.c["id"], 90.0, 0.8, DAY)
        self.assertAlmostEqual(e["proceeds"], fair / d.HOUSE_EDGE)
        self.assertAlmostEqual(balance(self.r), 900 + fair / d.HOUSE_EDGE)
        self.assertFalse(d.has_anything(self.r, CHAT, AL))
        self.assertIsNone(d.sell_option(self.r, CHAT, AL, self.c["id"], 90.0, 0.8, DAY))

    def test_cut_a_loser_early_keeps_something(self):
        e = d.sell_option(self.r, CHAT, AL, self.c["id"], 100.0, 0.8, DAY)   # still out of the money
        self.assertGreater(e["proceeds"], 0)
        self.assertLess(e["pnl"], 0)

    def test_warning_once_before_expiry(self):
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 99.0, now=DAY), [])
        events = d.process(self.r, CHAT, AL, lambda coin: 99.0, now=3 * DAY - 5 * 3600)
        self.assertEqual(events[0]["type"], "option_expiring")
        self.assertEqual(events[0]["payout_now"], 0)
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 99.0, now=3 * DAY - 4 * 3600), [])
        self.assertEqual(d.process(self.r, CHAT, AL, lambda coin: 99.0, now=3 * DAY)[0]["type"], "option_expired")
