"""Tests for the bags game logic. Run with: python -m pytest  (or python -m unittest)."""
import datetime
import json
import unittest

from bot import gamecore as g
from bot.keys import FEE, SCORE_KEY, SCORE_LOG_KEY, position_key, coin_from_position_key
from tests.fakeredis import FakeRedis

CHAT = "-1001234567"
ALICE = "111"
BOB = "222"


def score(r, user, chat=CHAT):
    return json.loads(r.get(SCORE_KEY.format(chat_id=chat, user_id=user)))


def set_balance(r, user, usd, trades=0, chat=CHAT):
    r.set(SCORE_KEY.format(chat_id=chat, user_id=user),
          json.dumps({"live": 0, "usdt": usd, "trades": trades}))


class Parsing(unittest.TestCase):
    def test_symbol_list(self):
        self.assertEqual(g.get_symbol_list("btc"), ["btc"])
        self.assertEqual(g.get_symbol_list("btc,eth"), ["btc", "eth"])
        self.assertEqual(g.get_symbol_list("btc eth"), ["btc", "eth"])

    def test_amount_from_choice(self):
        self.assertEqual(g.amount_from_choice("100%", 200), 200)
        self.assertEqual(g.amount_from_choice("75%", 200), 150)
        self.assertEqual(g.amount_from_choice("50%", 200), 100)
        self.assertEqual(g.amount_from_choice("25%", 200), 50)
        self.assertEqual(g.amount_from_choice(" 12.5 ", 200), 12.5)
        self.assertIsNone(g.amount_from_choice("Cancel", 200))
        with self.assertRaises(ValueError):
            g.amount_from_choice("lots", 200)

    def test_position_key_round_trip(self):
        key = position_key(CHAT, "doge", ALICE)
        self.assertEqual(key, "At_-1001234567_doge_111")
        self.assertEqual(coin_from_position_key(key, CHAT, ALICE), "doge")
        self.assertIsNone(coin_from_position_key(key, CHAT, BOB))


class Balance(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()

    def test_new_player_gets_starting_bag(self):
        self.assertEqual(g.get_user_bag_score(self.r, CHAT, ALICE), (0, 1000, 0))
        self.assertEqual(score(self.r, ALICE), {"live": 0, "usdt": 1000, "trades": 0})

    def test_spend_counts_a_trade_and_clears_log(self):
        self.r.set(SCORE_LOG_KEY.format(chat_id=CHAT, user_id=ALICE), "[]")
        self.assertEqual(g.user_spent_usd(self.r, CHAT, ALICE, 250, "btc"), (750, 1))
        self.assertIsNone(self.r.get(SCORE_LOG_KEY.format(chat_id=CHAT, user_id=ALICE)))

    def test_free_trade_does_not_count(self):
        self.assertEqual(g.user_spent_usd(self.r, CHAT, ALICE, 250, "btc", free_trades=True), (750, 0))

    def test_overspend_refused_and_balance_untouched(self):
        set_balance(self.r, ALICE, 100)
        self.assertIsNone(g.user_spent_usd(self.r, CHAT, ALICE, 100.01, "btc"))
        self.assertEqual(score(self.r, ALICE)["usdt"], 100)

    def test_spend_everything_is_allowed(self):
        set_balance(self.r, ALICE, 100)
        self.assertEqual(g.user_spent_usd(self.r, CHAT, ALICE, 100, "btc"), (0, 1))

    def test_negative_spend_credits_and_rounds(self):
        set_balance(self.r, ALICE, 0.1)
        new, _ = g.user_spent_usd(self.r, CHAT, ALICE, -0.2, "btc")
        self.assertEqual(new, 0.3)  # 0.1 + 0.2 rounded to 8dp, not 0.30000000000000004

    def test_chats_are_separate(self):
        g.user_spent_usd(self.r, CHAT, ALICE, 400, "btc")
        self.assertEqual(g.get_user_bag_score(self.r, "-999", ALICE)[1], 1000)

    def test_add_tokens_gives_trades_back(self):
        set_balance(self.r, ALICE, 100, trades=5)
        g.add_tokens_to_user(self.r, CHAT, ALICE, 2)
        self.assertEqual(score(self.r, ALICE)["trades"], 3)

    def test_add_coin_keeps_cents(self):
        set_balance(self.r, ALICE, 1234.56)
        g.add_coin_to_user(self.r, CHAT, ALICE, 10000)
        self.assertAlmostEqual(score(self.r, ALICE)["usdt"], 11234.56)

    def test_add_coin_ignores_unknown_player(self):
        g.add_coin_to_user(self.r, CHAT, ALICE, 10000)
        self.assertIsNone(self.r.get(SCORE_KEY.format(chat_id=CHAT, user_id=ALICE)))


class BuyAndSell(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        set_balance(self.r, ALICE, 1000)

    def test_buy(self):
        res = g.buy(self.r, CHAT, ALICE, "btc", 500, 50000)
        self.assertEqual(res, {"remaining_balance": 500, "trades": 1, "coins": 0.01})
        self.assertEqual(g.get_position(self.r, CHAT, "btc", ALICE), {"usdt": 50000, "coins": 0.01})

    def test_top_up_averages_buy_price(self):
        g.buy(self.r, CHAT, ALICE, "eth", 200, 2000)  # 0.1 ETH
        g.buy(self.r, CHAT, ALICE, "eth", 300, 3000)  # +0.1 ETH
        pos = g.get_position(self.r, CHAT, "eth", ALICE)
        self.assertAlmostEqual(pos["coins"], 0.2)
        self.assertAlmostEqual(pos["usdt"], 2500)  # $500 for 0.2 ETH

    def test_top_up_then_sell_reports_real_profit(self):
        g.buy(self.r, CHAT, ALICE, "eth", 200, 2000)
        g.buy(self.r, CHAT, ALICE, "eth", 300, 3000)
        pos = g.get_position(self.r, CHAT, "eth", ALICE)
        res = g.sell(self.r, CHAT, ALICE, "eth", pos["coins"], 2800, buy_price=pos["usdt"])
        self.assertAlmostEqual(res["profit_or_loss"], 0.2 * 2800 * (1 - FEE) - 500)
        self.assertGreater(res["profit_or_loss"], 0)

    def test_top_up_uneven_amounts(self):
        g.buy(self.r, CHAT, ALICE, "ada", 100, 0.5)  # 200 ADA
        g.buy(self.r, CHAT, ALICE, "ada", 300, 1.0)  # +300 ADA
        self.assertAlmostEqual(g.get_position(self.r, CHAT, "ada", ALICE)["usdt"], 400 / 500)

    def test_buy_too_much_changes_nothing(self):
        self.assertIsNone(g.buy(self.r, CHAT, ALICE, "btc", 1001, 50000))
        self.assertIsNone(g.get_position(self.r, CHAT, "btc", ALICE))
        self.assertEqual(score(self.r, ALICE)["usdt"], 1000)

    def test_sell_all_with_fee(self):
        g.buy(self.r, CHAT, ALICE, "sol", 1000, 100)  # 10 coins, balance 0
        res = g.sell(self.r, CHAT, ALICE, "sol", 10, 120, buy_price=100)
        self.assertAlmostEqual(res["sale_usd"], 1200)
        self.assertAlmostEqual(res["fee"], 1200 * FEE)
        self.assertAlmostEqual(res["proceeds"], 1200 * (1 - FEE))
        self.assertAlmostEqual(res["profit_or_loss"], 1200 * (1 - FEE) - 1000)
        self.assertAlmostEqual(res["new_balance"], round(1200 * (1 - FEE), 8))
        self.assertEqual(res["trades"], 2)
        self.assertEqual(res["remaining_coins"], 0)
        self.assertIsNone(g.get_position(self.r, CHAT, "sol", ALICE))

    def test_sell_part_keeps_buy_price(self):
        g.buy(self.r, CHAT, ALICE, "sol", 1000, 100)
        coins = g.amount_from_choice("25%", 10)
        res = g.sell(self.r, CHAT, ALICE, "sol", coins, 80, buy_price=100)
        self.assertLess(res["profit_or_loss"], 0)
        self.assertEqual(g.get_position(self.r, CHAT, "sol", ALICE), {"usdt": 100, "coins": 7.5})

    def test_cannot_sell_more_than_held(self):
        g.buy(self.r, CHAT, ALICE, "sol", 1000, 100)
        self.assertEqual(g.sell(self.r, CHAT, ALICE, "sol", 11, 100, buy_price=100),
                         {"error": "more_than_available"})
        self.assertEqual(score(self.r, ALICE)["usdt"], 0)

    def test_cannot_sell_coin_not_held(self):
        self.assertEqual(g.sell(self.r, CHAT, ALICE, "sol", 1, 100, buy_price=0),
                         {"error": "nothing_to_sell"})

    def test_stale_sale_after_holding_gone_pays_nothing(self):
        # /dump offers 10 coins, then the holding vanishes (e.g. a draw_4 panic sell)
        g.buy(self.r, CHAT, ALICE, "sol", 1000, 100)
        self.r.delete(position_key(CHAT, "sol", ALICE))
        res = g.sell(self.r, CHAT, ALICE, "sol", 5, 100, buy_price=100, available_coins=10)
        self.assertEqual(res, {"error": "position_missing"})
        self.assertEqual(score(self.r, ALICE)["usdt"], 0)

    def test_list_and_count_positions(self):
        g.buy(self.r, CHAT, ALICE, "btc", 100, 50000)
        g.buy(self.r, CHAT, ALICE, "eth", 100, 2000)
        g.buy(self.r, "-999", ALICE, "doge", 100, 0.1)
        set_balance(self.r, BOB, 1000)
        g.buy(self.r, CHAT, BOB, "ada", 100, 0.5)
        self.assertEqual(sorted(c for c, _ in g.list_positions(self.r, CHAT, ALICE)), ["btc", "eth"])
        self.assertEqual(g.count_open_positions(self.r, CHAT, ALICE), 2)


class FreeParking(unittest.TestCase):
    def test_pot(self):
        r = FakeRedis()
        self.assertEqual(g.get_parking(r, CHAT), 0)
        self.assertIsNone(g.update_parking(r, CHAT, 0))
        self.assertEqual(g.update_parking(r, CHAT, 2.5), 2.5)
        self.assertEqual(g.update_parking(r, CHAT, 1.5), 4.0)
        self.assertEqual(g.update_parking(r, CHAT, -4.0), 0.0)
        self.assertEqual(g.get_parking(r, CHAT), 0.0)


class RedShell(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        self.now = datetime.datetime(2026, 12, 20, 12, 0, 0, 123456)

    def test_lock_then_expire(self):
        expires = g.lock_account(self.r, CHAT, BOB, now=self.now)
        self.assertEqual(g.is_account_locked(self.r, CHAT, BOB, now=self.now), (True, expires))
        later = self.now + datetime.timedelta(hours=24, seconds=1)
        self.assertEqual(g.is_account_locked(self.r, CHAT, BOB, now=later), (False, None))
        self.assertEqual(g.is_account_locked(self.r, CHAT, BOB, now=self.now), (False, None))  # lock cleared

    def test_lock_at_whole_second(self):
        # str(datetime) drops ".ffffff" when microseconds are 0; that used to crash /grab
        whole = self.now.replace(microsecond=0)
        g.lock_account(self.r, CHAT, BOB, now=whole)
        self.assertTrue(g.is_account_locked(self.r, CHAT, BOB, now=whole)[0])

    def test_int_ids_match_str_ids(self):
        g.lock_account(self.r, int(CHAT), int(BOB), now=self.now)
        self.assertTrue(g.is_account_locked(self.r, CHAT, BOB, now=self.now)[0])

    def test_unlocked(self):
        self.assertEqual(g.is_account_locked(self.r, CHAT, ALICE), (False, None))


class Ghost(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()
        set_balance(self.r, ALICE, 1000, trades=3)
        set_balance(self.r, BOB, 1000, trades=7)

    def test_swap_balances_and_holdings_keeps_trades(self):
        g.buy(self.r, CHAT, ALICE, "btc", 900, 50000)
        g.buy(self.r, CHAT, BOB, "eth", 100, 2000)
        g.buy(self.r, CHAT, BOB, "btc", 100, 40000)
        self.assertEqual(g.swap_users_bags(self.r, CHAT, ALICE, BOB), 1)
        self.assertEqual((score(self.r, ALICE)["usdt"], score(self.r, ALICE)["trades"]), (800, 4))
        self.assertEqual((score(self.r, BOB)["usdt"], score(self.r, BOB)["trades"]), (100, 9))
        self.assertEqual(sorted(c for c, _ in g.list_positions(self.r, CHAT, ALICE)), ["btc", "eth"])
        self.assertEqual(g.get_position(self.r, CHAT, "btc", ALICE)["usdt"], 40000)
        self.assertEqual([c for c, _ in g.list_positions(self.r, CHAT, BOB)], ["btc"])
        self.assertEqual(g.get_position(self.r, CHAT, "btc", BOB)["usdt"], 50000)

    def test_user_id_inside_chat_id(self):
        # Old code did key.replace(user_id, ...) on the whole key, which also rewrote
        # the chat id when the user id appeared inside it.
        chat, one, two = "-1001234567", "234", "999"
        set_balance(self.r, one, 1000, chat=chat)
        set_balance(self.r, two, 1000, chat=chat)
        g.buy(self.r, chat, one, "btc", 500, 50000)
        g.swap_users_bags(self.r, chat, one, two)
        self.assertIsNotNone(g.get_position(self.r, chat, "btc", two))
        self.assertEqual([k for k in self.r.store if k.startswith("At_")], ["At_-1001234567_btc_999"])

    def test_missing_player_fails_cleanly(self):
        self.assertEqual(g.swap_users_bags(self.r, CHAT, ALICE, "404"), 0)


if __name__ == "__main__":
    unittest.main()
