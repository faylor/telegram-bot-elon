import json
import unittest

from bot import shopcore as s
from tests.fakeredis import FakeRedis

CHAT = -100555


class Parse(unittest.TestCase):
    def test_commas_newlines_spaces_case(self):
        self.assertEqual(s.parse_items(" Milk,  eggs\nSemi-Skimmed   Milk;  ,"),
                         ["milk", "eggs", "semi-skimmed milk"])

    def test_characters_the_old_regex_dropped(self):
        self.assertEqual(s.parse_items("M&S sandwich, kids' yoghurt, crème fraîche, 🍌"),
                         ["m&s sandwich", "kids' yoghurt", "crème fraîche", "🍌"])

    def test_duplicates_and_empty(self):
        self.assertEqual(s.parse_items("eggs, EGGS"), ["eggs"])
        self.assertEqual(s.parse_items("   "), [])


class List(unittest.TestCase):
    def setUp(self):
        self.r = FakeRedis()

    def test_add_several_and_skip_duplicates(self):
        self.assertEqual(s.add_items(self.r, CHAT, "milk, eggs"), (["milk", "eggs"], []))
        self.assertEqual(s.add_items(self.r, CHAT, "eggs, bread"), (["bread"], ["eggs"]))
        self.assertEqual(s.get_list(self.r, CHAT), ["milk", "eggs", "bread"])

    def test_keeps_other_chat_settings(self):
        self.r.set(str(CHAT), json.dumps({"bets": {"x": 1}, "shop_list": ["tea"]}))
        s.add_items(self.r, CHAT, "milk")
        s.remove_items(self.r, CHAT, "tea")
        self.assertEqual(json.loads(self.r.get(str(CHAT))), {"bets": {"x": 1}, "shop_list": ["milk"]})

    def test_remove_by_name_number_and_partial(self):
        s.add_items(self.r, CHAT, "semi-skimmed milk, eggs, bread, oat cookies")
        removed, missing = s.remove_items(self.r, CHAT, "2, milk, cookie")
        self.assertEqual(removed, ["eggs", "semi-skimmed milk", "oat cookies"])
        self.assertEqual(missing, [])
        self.assertEqual(s.get_list(self.r, CHAT), ["bread"])

    def test_remove_not_found_and_ambiguous(self):
        s.add_items(self.r, CHAT, "oat milk, cow milk")
        self.assertEqual(s.remove_items(self.r, CHAT, "milk, 9, cheese"), ([], ["milk", "9", "cheese"]))
        self.assertEqual(s.get_list(self.r, CHAT), ["oat milk", "cow milk"])

    def test_numbers_refer_to_list_before_the_command(self):
        s.add_items(self.r, CHAT, "a, b, c")
        self.assertEqual(s.remove_items(self.r, CHAT, "1, 2"), (["a", "b"], []))

    def test_same_item_twice_in_one_remove(self):
        s.add_items(self.r, CHAT, "a, b")
        self.assertEqual(s.remove_items(self.r, CHAT, "1, a"), (["a"], ["a"]))

    def test_tick_and_clear(self):
        s.add_items(self.r, CHAT, "milk, eggs")
        self.assertEqual(s.tick(self.r, CHAT, "Milk"), (True, ["eggs"]))
        self.assertEqual(s.tick(self.r, CHAT, "milk"), (False, ["eggs"]))
        self.assertEqual(s.clear(self.r, CHAT), 1)
        self.assertEqual(s.get_list(self.r, CHAT), [])

    def test_old_and_broken_config(self):
        self.r.set(str(CHAT), "not json")
        self.assertEqual(s.get_list(self.r, CHAT), [])
        s.add_items(self.r, CHAT, "milk")
        self.assertEqual(s.get_list(self.r, CHAT), ["milk"])


class Format(unittest.TestCase):
    def test_numbered_and_escaped(self):
        out = s.format_list(["m&s <deli>", "eggs"])
        self.assertIn(" 1. m&amp;s &lt;deli&gt;", out)
        self.assertIn(" 2. eggs", out)

    def test_empty(self):
        self.assertIn("Nothing to pick up", s.format_list([]))


if __name__ == "__main__":
    unittest.main()
