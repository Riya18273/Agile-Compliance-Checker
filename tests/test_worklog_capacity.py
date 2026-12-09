"""Time logged against the team's capacity when a sprint is completed. Team totals only. Nothing touches the network."""
import copy
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import checks, runner, teams_sender
from agent.jira import Issue, Sprint
from agent.rules import UNBUILT_RULES, load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 12, 0)
SPRINT = Sprint(5, "S5", "closed", "", datetime(2026, 11, 25), datetime(2026, 12, 9), datetime(2026, 12, 9, 16))


def issue(key, hours=0.0, typ="Story", parent=None, epic=None, aggregate=None):
    return Issue(key=key, summary=key, type=typ, status="x", status_category="done", points=1, assignee="A", description="", ac_text="", updated=NOW,
                 status_changed=NOW, flagged=False, labels=[], epic=epic, time_spent_seconds=int(hours * 3600) if hours else None, parent=parent,
                 aggregate_time_spent_seconds=int(aggregate * 3600) if aggregate else None)


def rules(cap=None, **more):
    r = copy.deepcopy(RULES)
    r["planning"]["worklog_vs_capacity"].update({"capacity_hours": cap, **more})
    return r


class CheckTest(unittest.TestCase):
    def test_sub_task_time_is_rolled_up_into_its_story_and_counted_once(self):
        issues = [issue("A-1", 2), issue("A-2", 10, "SDT", parent="A-1"), issue("A-3", 6, "TCC", parent="A-1"), issue("A-4", 4, "Task")]
        self.assertEqual(checks.rolled_up_seconds(issues), {"A-1": 18 * 3600, "A-4": 4 * 3600})
        self.assertEqual(checks.time_spent_hours(issues), 22.0)

    def test_a_sub_task_whose_story_is_not_in_the_sprint_counts_on_its_own(self):
        self.assertEqual(checks.time_spent_hours([issue("A-2", 5, "SDT", parent="A-9")]), 5.0)

    def test_jiras_own_aggregate_covers_sub_tasks_that_are_not_in_the_list(self):
        self.assertEqual(checks.time_spent_hours([issue("A-1", 2, aggregate=14)]), 14.0)
        self.assertEqual(checks.time_spent_hours([issue("A-1", 2, aggregate=1), issue("A-2", 3, "SDT", parent="A-1")]), 5.0)    # never less than own plus children

    def test_time_by_epic_rolls_up_and_lists_no_epic_last(self):
        issues = [issue("A-1", 1, epic="E-1"), issue("A-2", 5, "SDT", parent="A-1"), issue("A-3", 2, epic="E-2"), issue("A-4", 9), issue("A-5", 3, "SDT", parent="A-8", epic="A-8")]
        self.assertEqual(checks.time_by_epic(issues), [("E-1", 6.0), ("E-2", 2.0), ("", 12.0)])

    def test_under_capacity_is_a_fail_over_the_margin_is_a_warn_within_is_info(self):
        issues = [issue("A-1", 80)]
        f = checks.check_worklog_capacity(SPRINT, issues, rules(100), TODAY)[0]
        self.assertEqual((f.rule, f.severity), ("worklog_under_capacity", "fail"))
        self.assertIn("20 h under the capacity of 100 h (80%)", f.evidence)
        self.assertEqual(checks.check_worklog_capacity(SPRINT, issues, rules(100, below_capacity="warn"), TODAY)[0].severity, "warn")
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", 126)], rules(100), TODAY)[0].rule, "worklog_over_capacity")
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", 124)], rules(100), TODAY)[0].rule, "worklog_within_capacity")
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", 100)], rules(100), TODAY)[0].severity, "info")

    def test_no_capacity_gives_the_total_and_no_verdict(self):
        f = checks.check_worklog_capacity(SPRINT, [issue("A-1", 8)], rules(None), TODAY)
        self.assertEqual([(x.rule, x.severity) for x in f], [("worklog_capacity_unset", "info")])
        self.assertIn("8 h were spent", f[0].evidence)

    def test_no_block_or_no_sprint_means_no_check_and_a_waiver_applies(self):
        r = copy.deepcopy(RULES)
        del r["planning"]["worklog_vs_capacity"]
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [], r, TODAY), [])
        self.assertEqual(checks.check_worklog_capacity(None, [], rules(100), TODAY), [])
        w = rules(100)
        w["waivers"] = [{"rule": "worklog_under_capacity", "issue": None, "reason": "holiday week", "until": "2026-12-31"}]
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", 1)], w, TODAY)[0].waived, "holiday week")


class FakeJira:
    def __init__(self, closed, issues):
        self.closed, self.issues = closed, issues

    def sprints(self, board, state):
        return list(self.closed) if state == "closed" else []

    def sprint_issues(self, sprint_id, cfg):
        return self.issues


def ctx(jira, r, today=TODAY, preview=False):
    c = runner.Context(jira, r, 1, "AB", today, NOW)
    c.preview = preview
    return c


class JobTest(unittest.TestCase):
    def test_one_message_per_completed_sprint_with_the_numbers_and_nobody_named(self):
        items = runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], [issue("A-1", 80)]), rules(100)))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["key"], "5:worklog")
        self.assertEqual(it["rows_table"], [["Time spent on the sprint's items", "80 h"], ["Agreed capacity", "100 h"], ["Result", "Time logged under capacity"]])
        self.assertIn("Team total only", it["text"])
        self.assertIn("counted once, under its story", it["text"])

    def test_the_message_shows_time_by_epic_with_sub_task_time_under_its_story(self):
        issues = [issue("A-1", 1, epic="E-1"), issue("A-2", 39, "SDT", parent="A-1")]
        it = runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], issues), rules(100)))[0]
        self.assertEqual(it["rows_table"][0][1], "40 h")
        self.assertEqual(it["tables"][0]["rows"][0][1], "40 h")
        self.assertEqual(it["tables"][0]["heading"], "Time spent by epic")

    def test_it_waits_for_a_completed_sprint_and_a_preview_takes_the_latest(self):
        j = FakeJira([SPRINT], [issue("A-1", 80)])
        self.assertEqual(runner.build_items("worklog_vs_capacity", ctx(j, rules(100), today=date(2026, 12, 20))), [])      # completed 11 days ago: past the window
        self.assertEqual(len(runner.build_items("worklog_vs_capacity", ctx(j, rules(100), today=date(2026, 12, 20), preview=True))), 1)
        self.assertEqual(runner.build_items("worklog_vs_capacity", ctx(FakeJira([], []), rules(100))), [])
        self.assertEqual(runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], []), copy.deepcopy({**RULES, "planning": {}}))), [])

    def test_without_a_capacity_the_message_still_shows_the_hours(self):
        it = runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], [issue("A-1", 8)]), rules(None)))[0]
        self.assertEqual(it["rows_table"][1], ["Agreed capacity", "not set"])

    def test_it_is_wired_in(self):
        self.assertIn("worklog_vs_capacity", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["worklog_vs_capacity"], "Time Logged Against Capacity")
        stages, _ = teams_sender.stages_for("worklog_vs_capacity", RULES["schedule"]["jobs"]["worklog_vs_capacity"])
        self.assertEqual([(s["channel"], s["max_posts"]) for s in stages], [("daily", 1)])
        self.assertNotIn("planning.worklog_vs_capacity", UNBUILT_RULES)


if __name__ == "__main__":
    unittest.main()


class NormaliseTest(unittest.TestCase):
    def test_a_sub_task_keeps_its_parent_and_the_aggregate_is_read(self):
        from agent.jira import normalise_issue
        cfg = {"story_points_field": "customfield_1"}
        base = {"summary": "s", "status": {"name": "x", "statusCategory": {"key": "done"}}, "updated": "2026-12-01T10:00:00.000+0000", "aggregatetimespent": 7200}
        sub = normalise_issue({"key": "A-2", "fields": {**base, "issuetype": {"name": "SDT", "subtask": True}, "parent": {"key": "A-1"}}}, cfg)
        story = normalise_issue({"key": "A-1", "fields": {**base, "issuetype": {"name": "Story", "subtask": False}, "parent": {"key": "E-1"}}}, cfg)
        self.assertEqual((sub.parent, sub.aggregate_time_spent_seconds), ("A-1", 7200))
        self.assertIsNone(story.parent)                       # a story's parent is its epic, not a parent story
        self.assertEqual(story.epic, "E-1")
