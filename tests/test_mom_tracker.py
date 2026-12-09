"""MOM action item tracker: reading the Action items section of meeting notes, owners and due dates, the weekly reminder. Nothing touches the network."""
import copy
import json
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import mom_tracker, runner, teams_sender
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
RULES = copy.deepcopy(RULES)
RULES["mom_tracker"]["root_id"] = "100"
TODAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 12, 0)
NAMES = {"u1": "1325 - Asha Rao", "u2": "Ben Cole (Unlicensed)", "u3": "Ravi Mehta", "u4": "Ravi Singh", "u5": "Cara Dyer"}


def user(i):
    return f'<ac:link><ri:user ri:account-id="u{i}" ri:local-id="x" /></ac:link>'


def task(text, status="incomplete", owner=None, due=None):
    return (f"<ac:task><ac:task-id>1</ac:task-id><ac:task-status>{status}</ac:task-status><ac:task-body><span>{text} " + (user(owner) if owner else "")
            + (f'<time datetime="{due}" />' if due else "") + "</span></ac:task-body></ac:task>")


def notes(items_html, date_="2026-12-01", participants=(1, 2, 3, 4)):
    return (f'<h2>Date</h2><p><time datetime="{date_}" /></p><h2>Participants</h2><ul>' + "".join(f"<li>{user(p)}</li>" for p in participants) + "</ul>"
            f"<h2>Action items</h2>{items_html}<h2>Decisions</h2><ul><li>Not an action item</li></ul>")


def page(html, title="2026-12-01 Grooming", cat="Refinement", pid="1", when=date(2026, 12, 1)):
    return {"id": pid, "title": title, "category": cat, "html": html, "when": when}


name_of = NAMES.get


class ParseTest(unittest.TestCase):
    def test_tasks_carry_status_owner_and_due_date_and_the_text_is_clean(self):
        html = notes("<ac:task-list>" + task("Fix the login", owner=1, due="2026-12-05") + task("Old thing", status="complete") + "</ac:task-list>")
        items = mom_tracker.parse_action_items(html)
        self.assertEqual([(i.text, i.done, i.owners, i.due, i.kind) for i in items],
                         [("Fix the login", False, ["u1"], date(2026, 12, 5), "task"), ("Old thing", True, [], None, "task")])

    def test_plain_bullets_have_no_status_and_empty_ones_are_skipped_and_the_section_ends_at_the_next_heading(self):
        items = mom_tracker.parse_action_items(notes("<ul><li><p>Share the deck " + user(2) + "</p></li><li><p /></li><li>   </li></ul>"))
        self.assertEqual([(i.text, i.done, i.owners, i.kind) for i in items], [("Share the deck", None, ["u2"], "list")])
        self.assertNotIn("Not an action item", [i.text for i in items])

    def test_no_section_or_no_html_means_no_items(self):
        self.assertEqual(mom_tracker.parse_action_items("<h2>Notes</h2><ul><li>x</li></ul>"), [])
        self.assertEqual(mom_tracker.parse_action_items(""), [])

    def test_meeting_date_comes_from_the_title_then_the_notes_then_the_last_edit(self):
        self.assertEqual(mom_tracker.meeting_date(notes("", "2026-11-01"), "2026-12-03 Grooming"), date(2026, 12, 3))
        self.assertEqual(mom_tracker.meeting_date(notes("", "2026-11-01"), "Retro"), date(2026, 11, 1))
        self.assertEqual(mom_tracker.meeting_date("<p>x</p>", "Retro", date(2026, 10, 1)), date(2026, 10, 1))

    def test_categories_match_by_the_words_in_the_folder_title(self):
        cats = RULES["mom_tracker"]["categories"]
        self.assertEqual(mom_tracker.category_of("Grooming", cats), "Refinement")
        self.assertEqual(mom_tracker.category_of("show n tell - Sprint Review", cats), "Show and Tell")
        self.assertEqual(mom_tracker.category_of("Sprint Retrospective", cats), "Retro")
        self.assertIsNone(mom_tracker.category_of("Planning", cats))


class RowsTest(unittest.TestCase):
    def rows(self, html, **kw):
        return mom_tracker.rows_for([page(notes(html))], kw.pop("today", TODAY), RULES["mom_tracker"], name_of, **kw)

    def test_owner_and_due_are_shown_when_mentioned_and_not_mentioned_otherwise(self):
        r = self.rows("<ac:task-list>" + task("A", owner=1, due="2026-12-05") + task("B") + "</ac:task-list>")
        by = {x["text"]: x for x in r}
        self.assertEqual((by["A"]["owner"], by["A"]["due"], by["A"]["overdue"]), ("Asha Rao", date(2026, 12, 5), True))       # the employee number is dropped
        self.assertEqual((by["B"]["owner"], by["B"]["due"], by["B"]["overdue"]), ("Not mentioned", None, False))
        self.assertEqual([x["text"] for x in r], ["A", "B"])                                                                    # overdue first

    def test_a_ticked_task_is_not_listed_and_a_name_that_cannot_be_read_is_not_mentioned(self):
        r = self.rows("<ac:task-list>" + task("Done", status="complete", owner=1) + task("Open", owner=9) + "</ac:task-list>")
        self.assertEqual([(x["text"], x["owner"]) for x in r], [("Open", "Not mentioned")])           # u9 has no readable name

    def test_a_person_on_the_page_named_in_the_item_is_the_owner_but_an_ambiguous_first_name_is_not(self):
        r = self.rows("<ul><li>Asha to confirm the limits</li><li>Ravi to check</li><li>Ben and asha to review</li><li>Someone should look</li></ul>")
        by = {x["text"]: x["owner"] for x in r}
        self.assertEqual(by["Asha to confirm the limits"], "Asha Rao")
        self.assertEqual(by["Ravi to check"], "Not mentioned")                       # Ravi Mehta and Ravi Singh are both on the page
        self.assertEqual(by["Ben and asha to review"], "Asha Rao, Ben Cole")        # the '(Unlicensed)' tag is dropped
        self.assertEqual(by["Someone should look"], "Not mentioned")

    def test_a_mention_wins_over_a_name_in_the_text(self):
        r = self.rows("<ul><li>Asha to confirm " + user(3) + "</li></ul>")
        self.assertEqual(r[0]["owner"], "Ravi Mehta")

    def test_meetings_older_than_the_lookback_are_left_out_unless_it_is_a_preview(self):
        old = page(notes("<ul><li>Old item</li></ul>", "2026-06-01"), title="Retro", when=date(2026, 6, 1))
        self.assertEqual(mom_tracker.rows_for([old], TODAY, RULES["mom_tracker"], name_of), [])
        self.assertEqual(len(mom_tracker.rows_for([old], TODAY, RULES["mom_tracker"], name_of, preview=True)), 1)

    def test_clean_name(self):
        self.assertEqual(mom_tracker.clean_name("1877 - Santosh Kumar (Unlicensed)"), "Santosh Kumar")
        self.assertIsNone(mom_tracker.clean_name(None))


def ctx(pages, r=None, preview=False):
    c = runner.Context(None, r or RULES, 1, "AB", TODAY, NOW)
    c.mom_source = lambda: pages
    c.user_name = name_of
    c.preview = preview
    return c


class JobTest(unittest.TestCase):
    def setUp(self):
        self.pages = [page(notes("<ac:task-list>" + task("Fix the login", owner=1, due="2026-12-05") + task("No details") + "</ac:task-list><ul><li>Plain item</li></ul>"),
                           title="2026-12-01 Grooming", pid="11"),
                      page(notes("<ul><li>Retro idea</li></ul>"), title="Retro [x]", cat="Retro", pid="12")]

    def test_one_weekly_reminder_with_a_table_per_meeting_type(self):
        items = runner.build_items("mom_action_tracker", ctx(self.pages))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["key"], "2026-W50")
        self.assertEqual(it["rows_table"], [["Refinement", 3, 1], ["Retro", 1, 0]])
        ref = it["tables"][0]
        self.assertEqual((ref["heading"], ref["columns"]), ("Refinement", ["Action", "Meeting", "Owner", "Due"]))
        self.assertEqual(ref["rows"][0][0::2], ["Fix the login", "Asha Rao"])
        self.assertEqual(ref["rows"][0][3], "2026-12-05 (overdue)")
        self.assertEqual(ref["rows"][1][2:], ["Not mentioned", "Not mentioned"])
        self.assertIn("1 overdue", it["text"])
        self.assertIn("Tick the task", it["text"])
        self.assertNotIn("[x]", json.dumps(it["tables"]))                       # a bracket in a title cannot break the link

    def test_rows_over_the_cap_are_counted_not_listed(self):
        r = copy.deepcopy(RULES)
        r["mom_tracker"]["max_rows_per_category"] = 1
        it = runner.build_items("mom_action_tracker", ctx(self.pages, r))[0]
        self.assertEqual(len(it["tables"][0]["rows"]), 2)
        self.assertEqual(it["tables"][0]["rows"][1][0], "+2 more in the notes")

    def test_nothing_to_remind_means_no_message_and_a_missing_root_or_a_read_error_is_a_problem_not_a_crash(self):
        self.assertEqual(runner.build_items("mom_action_tracker", ctx([page(notes("<ac:task-list>" + task("x", status="complete") + "</ac:task-list>"))])), [])
        r = copy.deepcopy(RULES)
        r["mom_tracker"]["root_id"] = None
        c = ctx(self.pages, r)
        self.assertEqual(runner.build_items("mom_action_tracker", c), [])
        self.assertIn("root_id is not set", c.problems[0])
        c = ctx(self.pages)

        def boom():
            raise RuntimeError("fail https://secret.example.test/x?token=SECRET")
        c.mom_source = boom
        self.assertEqual(runner.build_items("mom_action_tracker", c), [])
        self.assertNotIn("SECRET", c.problems[0])
        self.assertNotIn("secret.example", c.problems[0])

    def test_it_is_wired_in_with_a_weekly_ladder(self):
        self.assertIn("mom_action_tracker", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["mom_action_tracker"], "MOM Action Items")
        stages, _ = teams_sender.stages_for("mom_action_tracker", RULES["schedule"]["jobs"]["mom_action_tracker"])
        self.assertEqual([(s["channel"], s["every_days"]) for s in stages], [("weekly", 7)])


class LoadTest(unittest.TestCase):
    def test_pages_are_found_under_the_category_folders_and_old_dated_titles_are_not_read(self):
        from unittest import mock
        tree = [{"id": 1, "type": "folder", "title": "Grooming", "parentId": 100}, {"id": 2, "type": "folder", "title": "Planning", "parentId": 100},
                {"id": 3, "type": "page", "title": "2026-12-01 Grooming S1", "parentId": 1}, {"id": 4, "type": "page", "title": "2025-01-01 Grooming old", "parentId": 1},
                {"id": 5, "type": "page", "title": "Planning notes", "parentId": 2}]
        read = []

        def get(path, params=None, attempts=3):
            read.append(path)
            return {"body": {"storage": {"value": "<p/>"}}, "version": {"when": "2026-12-01T10:00:00.000Z"}}
        with mock.patch("agent.confluence.descendants", return_value=tree), mock.patch("agent.confluence._get", side_effect=get):
            pages = mom_tracker.load_pages(RULES["mom_tracker"], TODAY)
            self.assertEqual([(p["id"], p["category"]) for p in pages], [("3", "Refinement")])
            self.assertEqual(read, ["/rest/api/content/3"])
            self.assertEqual(len(mom_tracker.load_pages(RULES["mom_tracker"], TODAY, preview=True)), 2)      # a preview also takes the older one
        with self.assertRaises(ValueError):
            mom_tracker.load_pages({"root_id": None}, TODAY)


if __name__ == "__main__":
    unittest.main()
