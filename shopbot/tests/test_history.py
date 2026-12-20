import json
import os
import tempfile
import unittest

from shopbot.history import DAY, History


class Clock:
    def __init__(self):
        self.t = 1_000_000_000

    def __call__(self):
        return self.t


class Tests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "sub", "history.json")
        self.clock = Clock()
        self.h = History(self.path, clock=self.clock)

    def test_counts_persist_case_insensitive(self):
        self.h.added(["Milk", "eggs"])
        self.h.bought(["milk"])
        again = History(self.path)
        self.assertEqual(again.data["items"]["milk"]["added"], 1)
        self.assertEqual(again.data["items"]["milk"]["bought"], 1)
        self.assertEqual(again.data["items"]["milk"]["name"], "Milk")

    def test_favourites_rank_bought_over_added(self):
        self.h.added(["a", "a", "a", "b"])
        self.h.bought(["b", "b"])
        self.assertEqual(self.h.favourites(), ["b", "a"])
        self.assertEqual(self.h.favourites(exclude=["B"]), ["a"])

    def test_due_again(self):
        for _ in range(3):          # milk every 5 days
            self.h.bought(["milk"])
            self.clock.t += 5 * DAY
        self.h.bought(["rice"])     # once: no rhythm yet
        self.clock.t += DAY
        self.h.bought(["rice"])
        self.assertEqual(self.h.due(), ["milk"])           # 5 days since, usual 5
        self.assertEqual(self.h.due(exclude=["milk"]), [])
        self.clock.t += 2 * DAY
        self.assertEqual(self.h.due(), ["rice", "milk"])   # rice 2x overdue, milk 1.4x

    def test_same_trip_is_not_a_rhythm(self):
        self.h.bought(["bread"])
        self.clock.t += 60
        self.h.bought(["bread"])
        self.clock.t += 30 * DAY
        self.assertEqual(self.h.due(), [])

    def test_search_prefix_then_contains(self):
        self.h.added(["mince", "milk", "milk", "semi-skimmed milk", "almond", "costco prawns"])
        self.assertEqual(self.h.search("mi"), ["milk", "mince", "semi-skimmed milk"])
        self.assertEqual(self.h.search("prawn"), ["costco prawns"])
        self.assertEqual(self.h.search("lmo"), ["almond"])
        self.assertEqual(self.h.search("")[0], "milk")

    def test_seed_once(self):
        self.assertTrue(self.h.seed(["nuts", "beano"]))
        self.assertFalse(self.h.seed(["other"]))
        self.assertEqual(sorted(self.h.data["items"]), ["beano", "nuts"])

    def test_users(self):
        self.assertFalse(self.h.knows_user(5))
        self.h.saw_user(5)
        self.assertTrue(History(self.path).knows_user(5))

    def test_broken_file_starts_fresh(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write("{nope")
        self.assertEqual(History(self.path).data, {"items": {}, "users": []})

    def test_atomic_save_leaves_no_temp_files(self):
        self.h.added(["x"])
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["history.json"])
        json.load(open(self.path))


if __name__ == "__main__":
    unittest.main()
