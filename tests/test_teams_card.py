"""Teams card for a release plan: structure, numbers, size and the approval variant. No network, nothing is sent."""
import json
import unittest
from datetime import date

from agent import release_plan as rp
from agent import teams_card as tc
from agent.state import Story


def story(id, points, deps=(), rank=1):
    s = Story(id=id, title=id, persona="p", points=points, depends_on=list(deps), rank=rank)
    s.ready = True
    return s


FEATURES = {"Alpha": {"stories": ["A", "B"], "deferred": [], "works": "Alpha works"},
            "Beta": {"stories": ["C"], "deferred": ["cards"], "works": "Beta works"}}


def make_plan():
    stories = [story("A", 5, rank=1), story("B", 5, ["A"], 2), story("C", 3, ["B"], 3)]
    return rp.plan_release(stories, date(2026, 12, 4), 30, 14, 15, 15, features=FEATURES)


class CardTest(unittest.TestCase):
    def setUp(self):
        self.plan = make_plan()
        self.card = tc.release_card(self.plan, FEATURES, "Release plan test", ["Approve it", "Give the velocity"])
        self.tables = [b for b in self.card["body"] if b["type"] == "Table"]

    def texts(self, table):
        return [[c["items"][0]["text"] for c in r["cells"]] for r in table["rows"]]

    def test_structure_is_a_version_1_5_card_with_three_tables(self):
        self.assertEqual((self.card["type"], self.card["version"]), ("AdaptiveCard", "1.5"))
        self.assertEqual(len(self.tables), 3)
        for t in self.tables:
            self.assertTrue(t["firstRowAsHeaders"])
            width = len(t["columns"])
            self.assertTrue(all(len(r["cells"]) == width for r in t["rows"]))

    def test_release_summary_has_dates_points_and_capacity(self):
        rows = dict(map(tuple, self.texts(self.tables[0])[1:]))
        self.assertEqual(rows["Release"], "R2027-Q1")
        self.assertEqual((rows["Start date"], rows["End date"]), ("1 Jan 2027", "31 Mar 2027"))
        self.assertEqual(rows["Estimated story points"], "13 (suggested)")
        self.assertIn("126 points", rows["Capacity"])
        self.assertIn("15% for operational work", rows["Capacity"])
        self.assertEqual(rows["Headroom"], "113 points")
        self.assertEqual(rows["Hardening window"], "26 Mar to 31 Mar (6 days)")

    def test_scope_table_has_points_status_and_deferred_text(self):
        rows = self.texts(self.tables[1])
        self.assertEqual(rows[1][:4], ["Alpha", "2 of 2", "10", "Complete"])
        self.assertEqual(rows[2][:4], ["Beta", "1 of 1", "3", "Working increment"])
        self.assertIn("deferred: cards", rows[2][4])

    def test_status_colours(self):
        cells = self.tables[1]["rows"]
        self.assertEqual(cells[1]["cells"][3]["items"][0]["color"], "Good")
        self.assertEqual(cells[2]["cells"][3]["items"][0]["color"], "Warning")

    def test_sprint_table_lists_every_sprint_including_free_ones(self):
        rows = self.texts(self.tables[2])
        self.assertEqual(len(rows), 1 + 6)
        self.assertEqual(rows[1][:2], ["1", "1 Jan to 14 Jan"])
        self.assertEqual(rows[-1][3], "free")

    def test_decisions_are_numbered_and_no_buttons_by_default(self):
        texts = [b["text"] for b in self.card["body"] if b["type"] == "TextBlock"]
        self.assertIn("1. Approve it", texts)
        self.assertIn("2. Give the velocity", texts)
        self.assertNotIn("actions", self.card)  # a plain webhook cannot read a reply, so no buttons that do nothing

    def test_approval_variant_has_submit_buttons_with_the_release(self):
        card = tc.release_card(self.plan, FEATURES, "t", [], approval_buttons=True)
        self.assertEqual([a["type"] for a in card["actions"]], ["Action.Submit", "Action.Submit"])
        self.assertEqual(card["actions"][0]["data"], {"decision": "approve", "release": "R2027-Q1", "points": 13})
        self.assertEqual(card["actions"][1]["data"]["decision"], "changes")

    def test_message_envelope_and_size(self):
        msg = tc.message(self.card)
        self.assertEqual(msg["type"], "message")
        self.assertEqual(msg["attachments"][0]["contentType"], "application/vnd.microsoft.card.adaptive")
        self.assertIs(msg["attachments"][0]["content"], self.card)
        self.assertTrue(tc.size_ok(msg))
        self.assertFalse(tc.size_ok(msg, limit=100))
        json.dumps(msg)  # serialisable


if __name__ == "__main__":
    unittest.main()
