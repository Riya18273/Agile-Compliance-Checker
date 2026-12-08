"""Jira keys in the messages: link helpers, the Jira search button, per-gap keys in the data-quality card, the daily table, version links and the weekly keys.
No network. JIRA_BASE_URL is set or cleared explicitly in each test, so nothing depends on the machine's environment."""
import json
import unittest
from datetime import date, datetime
from unittest import mock

from agent import confluence_pages as cp, runner, teams_sender as ts
from agent.jira import Issue, Sprint, Version
from agent.rules import load_rules
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 12, 0)
BASE = "https://j.example.test"
ENV = {"JIRA_BASE_URL": BASE}


def issue(key, cat="new", status="To Do", fix=(), assignee="A"):
    return Issue(key=key, summary=f"Title of {key}", type="Story", status=status, status_category=cat, points=3, assignee=assignee, description="x" * 40, ac_text="",
                 updated=datetime(2026, 11, 20), status_changed=datetime(2026, 11, 20), flagged=False, labels=[], epic="E-1", fix_versions=list(fix),
                 components=["web"], subtask_types=["SDT", "TCC", "TCE"])


class FakeJira:
    def __init__(self, n=8):
        self.n = n

    def sprints(self, board, state):
        return [Sprint(7, "Sprint 7", "active", "", datetime(2026, 11, 12), datetime(2026, 11, 24))] if state == "active" else []

    def sprint_issues(self, sprint_id, cfg):
        out = [issue(f"AB-{i}", "indeterminate", "In Progress") for i in range(1, self.n + 1)]
        out[0] = issue("AB-1", "indeterminate", "In Progress", fix=("1.0",))
        return out

    def versions(self, project):
        return [Version("10", "1.0.0", project, False, False, date(2026, 11, 1)), Version("11", "1.0.1", project, False, False, date(2026, 11, 3))]


def ctx(n=8):
    return runner.Context(FakeJira(n), RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: [])


class LinkHelperTest(unittest.TestCase):
    def test_search_url_lists_exactly_the_keys_and_is_encoded(self):
        url = cp.jira_search_url(BASE + "/", ["AB-2", "AB-1", "AB-2"])
        self.assertTrue(url.startswith(BASE + "/issues/?jql=key%20in%20%28AB-2%2C%20AB-1%29"))     # de-duplicated, order kept
        self.assertNotIn(" ", url)

    def test_search_url_refuses_unsafe_input(self):
        for base, keys in (("http://x.test", ["AB-1"]), ("", ["AB-1"]), (BASE, []), (BASE, ["bad key"]), (BASE, ["AB-1) OR (1=1"]), (BASE, [None])):
            self.assertEqual(cp.jira_search_url(base, keys), "", (base, keys))

    def test_search_url_is_capped(self):
        url = cp.jira_search_url(BASE, [f"AB-{i}" for i in range(1, 400)])
        self.assertIn("AB-150", url.replace("%2C%20", " "))
        self.assertNotIn("AB-151", url.replace("%2C%20", " "))

    def test_version_and_releases_urls(self):
        self.assertEqual(cp.jira_version_url(BASE, "AB", 10), BASE + "/projects/AB/versions/10")
        self.assertEqual(cp.jira_version_url(BASE, "ab", 10), "")
        self.assertEqual(cp.jira_version_url(BASE, "AB", "10/../x"), "")
        self.assertEqual(cp.jira_version_url("http://x.test", "AB", 10), "")
        self.assertTrue(cp.jira_releases_url(BASE, "AB").startswith(BASE + "/projects/AB?selectedItem="))
        self.assertEqual(cp.jira_releases_url("", "AB"), "")


class CardTest(unittest.TestCase):
    def test_buttons_and_extra_tables_reach_the_card_and_the_readable_text(self):
        item = {"job": "daily_scrum_updates", "key": "k", "title": "T", "columns": ["A"], "row": None, "rows_table": [["x"]], "text": "t",
                "tables": [{"heading": "Needs attention", "columns": ["Item", "Problem"], "rows": [["AB-1", "stale"]], "widths": [1, 3]}],
                "actions": [{"title": "Open the 1 items in Jira", "url": BASE + "/issues/?jql=x"}, {"title": "bad", "url": "javascript:alert(1)"}]}
        post = ts.plan_posts([item], RULES, {}, TODAY, force=True)[0]
        content = post.card["attachments"][0]["content"]
        self.assertEqual([a["title"] for a in content["actions"]], ["Open the 1 items in Jira"])          # the non-https button is dropped
        self.assertEqual([b["type"] for b in content["body"]].count("Table"), 2)
        text = ts.readable(post)
        self.assertIn("Needs attention", text)
        self.assertIn("[button] Open the 1 items in Jira", text)

    def test_identical_buttons_from_many_rows_appear_once(self):
        act = [{"title": "Open", "url": BASE + "/x"}]
        items = [{"job": "overdue_release", "key": f"v{i}", "title": "T", "columns": ["V"], "row": [f"v{i}"], "actions": act} for i in range(3)]
        post = ts.plan_posts(items, RULES, {}, TODAY, force=True)[0]
        self.assertEqual(len(post.actions), 1)


class RunnerLinksTest(unittest.TestCase):
    def test_data_quality_names_the_items_that_miss_each_field_with_links(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            item = runner.build_items("data_quality", ctx())[0]
        self.assertEqual(item["columns"], ["Field", "Filled", "Share", "Missing in"])
        row = next(r for r in item["rows_table"] if r[0] == "Fix version")
        self.assertEqual(row[1:3], ["1 of 8", "12%"])
        self.assertIn(f"[AB-2]({BASE}/browse/AB-2)", row[3])
        self.assertNotIn("[AB-1]", row[3])                                  # AB-1 has a fix version
        self.assertIn("+1 more", row[3])                                    # 7 items miss it: six shown, one more
        self.assertEqual(item["actions"][0]["title"], "Open the 8 items with gaps in Jira")
        self.assertIn("jql=key%20in", item["actions"][0]["url"])

    def test_a_field_nobody_misses_says_none(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            item = runner.build_items("data_quality", ctx())[0]
        self.assertEqual(next(r for r in item["rows_table"] if r[0] == "Story points")[3], "none")

    def test_planning_rows_carry_one_button_for_every_failing_story(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            items = runner.build_items("sprint_planning_compliance", ctx(3))
        buttons = {json.dumps(i["actions"]) for i in items}
        self.assertEqual(len(buttons), 1)
        self.assertIn("Open the 3 items failing readiness in Jira", buttons.pop())

    def test_daily_has_a_needs_attention_table_with_links_and_no_person(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            item = runner.build_items("daily_scrum_updates", ctx())[0]
        table = item["tables"][0]
        self.assertEqual((table["heading"], table["columns"]), ("Needs attention", ["Item", "Title", "Problem"]))
        self.assertTrue(table["rows"][0][0].startswith("[AB-"))
        self.assertEqual(table["rows"][0][1][:9], "Title of ")
        self.assertIn(f"[AB-1]({BASE}/browse/AB-1)", item["rows_table"][1][2])      # the In progress group lists linked keys
        self.assertIn("Someone has 8 items", item["text"])                           # the WIP finding stays text and names nobody
        self.assertNotIn("Someone has 8 items", json.dumps(table))
        self.assertTrue(item["actions"][0]["title"].startswith("Open the "))
        self.assertNotIn("A has", json.dumps(item))

    def test_overdue_versions_link_to_their_release_page_and_the_releases_button(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            items = runner.build_items("overdue_release", ctx())
        self.assertEqual(items[0]["row"][0], f"[1.0.0]({BASE}/projects/AB/versions/10)")
        self.assertEqual(items[0]["actions"][0]["title"], "Open the releases page in Jira")

    def test_weekly_shows_keys_and_buttons(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            item = runner.build_items("weekly_summary", ctx())[0]
        rows = {r[0]: r for r in item["rows_table"]}
        self.assertIn(f"[AB-1]({BASE}/browse/AB-1)", rows["Sprint planning"][2])
        self.assertIn("failed checks on", rows["Sprint planning"][2])
        self.assertIn(f"[1.0.0]({BASE}/projects/AB/versions/10)", rows["Overdue releases"][2])
        self.assertEqual([a["title"] for a in item["actions"]], ["Open the 8 items failing readiness in Jira", "Open the releases page in Jira"])

    def test_without_a_jira_address_keys_are_plain_and_there_are_no_buttons(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            items = [runner.build_items(j, ctx())[0] for j in ("data_quality", "daily_scrum_updates", "overdue_release", "weekly_summary", "sprint_planning_compliance")]
        blob = json.dumps(items)
        self.assertNotIn("](", blob)
        self.assertNotIn("http", blob)
        self.assertTrue(all(not i.get("actions") for i in items))

    def test_the_button_reads_correctly_for_one_item(self):
        with mock.patch.dict("os.environ", ENV, clear=True):
            self.assertEqual(runner.jira_action(["AB-1"], "items needing attention")[0]["title"], "Open the 1 item needing attention in Jira")
            self.assertEqual(runner.jira_action(["AB-1", "AB-2"], "items needing attention")[0]["title"], "Open the 2 items needing attention in Jira")

    def test_a_long_key_list_is_cut_to_the_limit(self):
        self.assertEqual(runner.keys_cell(["AB-1", "AB-2", "AB-3"], 2), "AB-1, AB-2 +1 more")
        self.assertEqual(runner.keys_cell(["AB-1", "AB-1"], 5), "AB-1")


if __name__ == "__main__":
    unittest.main()
