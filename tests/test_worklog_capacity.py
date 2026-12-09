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


def issue(key, hours=(), typ="Story", total=None):
    logs = [{"started": datetime(2026, d[0], d[1]), "created": NOW, "seconds": int(d[2] * 3600)} for d in hours]
    return Issue(key=key, summary=key, type=typ, status="x", status_category="done", points=1, assignee="A", description="", ac_text="", updated=NOW,
                 status_changed=NOW, flagged=False, labels=[], epic=None, worklogs=logs, worklog_total=len(logs) if total is None else total)


def rules(cap=None, **more):
    r = copy.deepcopy(RULES)
    r["planning"]["worklog_vs_capacity"].update({"capacity_hours": cap, **more})
    return r


class CheckTest(unittest.TestCase):
    def test_only_time_inside_the_sprint_counts_and_epics_are_skipped(self):
        issues = [issue("A-1", [(11, 20, 5), (11, 26, 10), (12, 9, 2), (12, 10, 7)]),    # before the start and after the end are left out
                  issue("A-2", [(12, 1, 3)], typ="SDT"), issue("A-3", [(12, 1, 99)], typ="Epic")]
        self.assertEqual(checks.worklog_hours(SPRINT, issues), (15.0, True))

    def test_under_capacity_is_a_fail_over_the_margin_is_a_warn_within_is_info(self):
        issues = [issue("A-1", [(12, 1, 80)])]
        f = checks.check_worklog_capacity(SPRINT, issues, rules(100), TODAY)[0]
        self.assertEqual((f.rule, f.severity), ("worklog_under_capacity", "fail"))
        self.assertIn("20 h under the capacity of 100 h (80%)", f.evidence)
        self.assertEqual(checks.check_worklog_capacity(SPRINT, issues, rules(100, below_capacity="warn"), TODAY)[0].severity, "warn")
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", [(12, 1, 126)])], rules(100), TODAY)[0].rule, "worklog_over_capacity")
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", [(12, 1, 124)])], rules(100), TODAY)[0].rule, "worklog_within_capacity")
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", [(12, 1, 100)])], rules(100), TODAY)[0].severity, "info")

    def test_no_capacity_gives_the_total_and_no_verdict(self):
        f = checks.check_worklog_capacity(SPRINT, [issue("A-1", [(12, 1, 8)])], rules(None), TODAY)
        self.assertEqual([(x.rule, x.severity) for x in f], [("worklog_capacity_unset", "info")])
        self.assertIn("8 h were logged", f[0].evidence)

    def test_an_incomplete_read_never_claims_under_capacity(self):
        f = checks.check_worklog_capacity(SPRINT, [issue("A-1", [(12, 1, 10)], total=25)], rules(100), TODAY)
        self.assertEqual((f[0].rule, f[0].severity), ("worklog_incomplete", "info"))

    def test_no_block_or_no_sprint_means_no_check_and_a_waiver_applies(self):
        r = copy.deepcopy(RULES)
        del r["planning"]["worklog_vs_capacity"]
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [], r, TODAY), [])
        self.assertEqual(checks.check_worklog_capacity(None, [], rules(100), TODAY), [])
        w = rules(100)
        w["waivers"] = [{"rule": "worklog_under_capacity", "issue": None, "reason": "holiday week", "until": "2026-12-31"}]
        self.assertEqual(checks.check_worklog_capacity(SPRINT, [issue("A-1", [(12, 1, 1)])], w, TODAY)[0].waived, "holiday week")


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
        items = runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], [issue("A-1", [(12, 1, 80)])]), rules(100)))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["key"], "5:worklog")
        self.assertEqual(it["rows_table"], [["Time logged in the sprint", "80 h"], ["Agreed capacity", "100 h"], ["Result", "Time logged under capacity"]])
        self.assertIn("Team total only", it["text"])

    def test_it_waits_for_a_completed_sprint_and_a_preview_takes_the_latest(self):
        j = FakeJira([SPRINT], [issue("A-1", [(12, 1, 80)])])
        self.assertEqual(runner.build_items("worklog_vs_capacity", ctx(j, rules(100), today=date(2026, 12, 20))), [])      # completed 11 days ago: past the window
        self.assertEqual(len(runner.build_items("worklog_vs_capacity", ctx(j, rules(100), today=date(2026, 12, 20), preview=True))), 1)
        self.assertEqual(runner.build_items("worklog_vs_capacity", ctx(FakeJira([], []), rules(100))), [])
        self.assertEqual(runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], []), copy.deepcopy({**RULES, "planning": {}}))), [])

    def test_without_a_capacity_the_message_still_shows_the_hours(self):
        it = runner.build_items("worklog_vs_capacity", ctx(FakeJira([SPRINT], [issue("A-1", [(12, 1, 8)])]), rules(None)))[0]
        self.assertEqual(it["rows_table"][1], ["Agreed capacity", "not set"])

    def test_it_is_wired_in(self):
        self.assertIn("worklog_vs_capacity", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["worklog_vs_capacity"], "Time Logged Against Capacity")
        stages, _ = teams_sender.stages_for("worklog_vs_capacity", RULES["schedule"]["jobs"]["worklog_vs_capacity"])
        self.assertEqual([(s["channel"], s["max_posts"]) for s in stages], [("daily", 1)])
        self.assertNotIn("planning.worklog_vs_capacity", UNBUILT_RULES)


if __name__ == "__main__":
    unittest.main()
