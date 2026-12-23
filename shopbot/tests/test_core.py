import asyncio
import unittest

from shopbot import core


class FakeHA:
    """In-memory stand-in for HomeAssistantTodo."""

    def __init__(self, *summaries):
        self.list = []
        self.n = 0
        for s in summaries:
            self._new(s)

    def _new(self, summary):
        self.n += 1
        self.list.append({"summary": summary, "uid": f"u{self.n}", "status": "needs_action"})

    async def items(self):
        return [dict(i) for i in self.list if i["status"] == "needs_action"]

    async def add(self, summary):
        self._new(summary)

    async def complete(self, uid):
        for i in self.list:
            if i["uid"] == uid:
                i["status"] = "completed"

    def open(self):
        return [i["summary"] for i in self.list if i["status"] == "needs_action"]

    def done(self):
        return [i["summary"] for i in self.list if i["status"] == "completed"]


def run(coro):
    return asyncio.run(coro)


class Parse(unittest.TestCase):
    def test_keeps_case_dedupes_any_case(self):
        self.assertEqual(core.parse_items(" Milk,  eggs\nSemi-Skimmed   Milk; ,EGGS"),
                         ["Milk", "eggs", "Semi-Skimmed Milk"])

    def test_odd_characters(self):
        self.assertEqual(core.parse_items("M&S sandwich, kids' yoghurt, crème fraîche, avery j8560"),
                         ["M&S sandwich", "kids' yoghurt", "crème fraîche", "avery j8560"])


class Commands(unittest.TestCase):
    def test_add_skips_whats_there_ignoring_case(self):
        ha = FakeHA("Milk")
        self.assertEqual(run(core.add_items(ha, "milk, Eggs, bread")), (["Eggs", "bread"], ["milk"]))
        self.assertEqual(ha.open(), ["Milk", "Eggs", "bread"])

    def test_import_the_backup(self):
        ha = FakeHA()
        backup = "veggie curry paste\ndried mango\nnuts\ncostco prawns\ncostco c batteries\n"
        added, already = run(core.add_items(ha, backup))
        self.assertEqual(len(added), 5)
        self.assertEqual(run(core.add_items(ha, backup)), ([], ["veggie curry paste", "dried mango",
                                                              "nuts", "costco prawns", "costco c batteries"]))

    def test_remove_marks_completed(self):
        ha = FakeHA("costco prawns", "costco smoked salmon", "beano", "nuts")
        removed, missing = run(core.remove_items(ha, "3, salmon, nuts"))
        self.assertEqual((removed, missing), (["beano", "costco smoked salmon", "nuts"], []))
        self.assertEqual(ha.open(), ["costco prawns"])
        self.assertEqual(ha.done(), ["costco smoked salmon", "beano", "nuts"])

    def test_ambiguous_partial_and_unknown(self):
        ha = FakeHA("costco prawns", "costco smoked salmon")
        self.assertEqual(run(core.remove_items(ha, "costco, 7, cheese")), ([], ["costco", "7", "cheese"]))
        self.assertEqual(len(ha.open()), 2)

    def test_exact_name_beats_partial(self):
        ha = FakeHA("nuts", "nuts for baking")
        self.assertEqual(run(core.remove_items(ha, "nuts")), (["nuts"], []))

    def test_same_item_twice(self):
        ha = FakeHA("a", "b")
        self.assertEqual(run(core.remove_items(ha, "1, a")), (["a"], ["a"]))

    def test_tick_and_finish(self):
        ha = FakeHA("milk", "eggs")
        found, left = run(core.tick(ha, "Milk"))
        self.assertTrue(found)
        self.assertEqual([i["summary"] for i in left], ["eggs"])
        self.assertEqual(run(core.tick(ha, "milk"))[0], False)
        self.assertEqual(run(core.tick(ha, "eggs"))[1], [])

    def test_clear(self):
        ha = FakeHA("a", "b")
        self.assertEqual(run(core.clear(ha)), ["a", "b"])
        self.assertEqual(ha.open(), [])
        self.assertEqual(run(core.clear(ha)), [])

    def test_format(self):
        out = core.format_list([{"summary": "m&s <deli>", "uid": "1"}, {"summary": "eggs", "uid": "2"}])
        self.assertIn(" 1. m&amp;s &lt;deli&gt;", out)
        self.assertIn("Nothing to pick up", core.format_list([]))


if __name__ == "__main__":
    unittest.main()


class RepeatTest(unittest.TestCase):
    def test_split(self):
        self.assertEqual(core.split_repeat("bins out every tuesday"), ("bins out", "every tuesday"))
        self.assertEqual(core.split_repeat("water plants weekly"), ("water plants", "weekly"))
        self.assertEqual(core.split_repeat("fix the gate"), ("fix the gate", None))

    def test_next_due(self):
        import datetime
        wed = datetime.date(2026, 12, 23)
        self.assertEqual(core.next_due("every tuesday", wed), datetime.date(2026, 12, 29))
        self.assertEqual(core.next_due("monthly", wed), datetime.date(2027, 1, 23))
        self.assertEqual(core.next_due("fortnightly", wed), datetime.date(2027, 1, 6))
        self.assertEqual(core.next_due("every mon, thu", wed), datetime.date(2026, 12, 24))
