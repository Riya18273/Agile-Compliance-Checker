"""Sprint metrics: the numbers for a closed sprint, the trend and the scorecard message. Team level only. Nothing touches the network."""
import copy
import json
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import metrics, runner, teams_sender
from agent.jira import Issue, Sprint, normalise_issue
from agent.rules import UNBUILT_RULES, load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 12, 0)
S = Sprint(5, "S5", "closed", "", datetime(2026, 11, 25), datetime(2026, 12, 9), datetime(2026, 12, 9, 16))
S4 = Sprint(4, "S4", "closed", "", datetime(2026, 11, 11), datetime(2026, 11, 25), datetime(2026, 11, 25, 16))


def issue(key, pts=3, typ="Story", cat="done", changed=datetime(2026, 12, 8), created=datetime(2026, 11, 1), first=datetime(2026, 11, 26), tagged=datetime(2026, 11, 20)):
    return Issue(key=key, summary=key, type=typ, status="x", status_category=cat, points=pts, assignee="A", description="", ac_text="", updated=NOW,
                 status_changed=changed, flagged=False, labels=[], epic="E-1", created=created, first_status_change=first, first_sprint_tagged_at=tagged)


class NumbersTest(unittest.TestCase):
    def setUp(self):
        self.issues = [issue("A-1", 5),                                                            # committed, done in time
                       issue("A-2", 3, cat="indeterminate"),                                        # committed, not done: carried
                       issue("A-3", 2, tagged=datetime(2026, 12, 2)),                               # added after the start, done
                       issue("A-4", 8, changed=datetime(2026, 12, 12)),                             # done but after the sprint was completed: carried
                       issue("A-5", None),                                                          # done, no estimate
                       issue("A-6", 1, typ="Defect"), issue("A-7", 1, typ="SDT"), issue("A-8", 9, typ="Epic")]   # not work items
        self.m = metrics.sprint_metrics(S, self.issues, RULES, TODAY)

    def test_points_and_completion(self):
        m = self.m
        self.assertEqual((m["committed_points"], m["added_points"], m["added_items"]), (16, 2, 1))
        self.assertEqual((m["completed_points"], m["completed_items"]), (7, 3))
        self.assertEqual((m["carried_points"], m["carried_items"]), (11, 2))
        self.assertEqual((m["completion_pct"], m["carry_pct"]), (39, 61))
        self.assertEqual(m["without_estimate"], 1)

    def test_defects_are_counted_not_treated_as_work_items(self):
        self.assertEqual((self.m["defects"], self.m["stories_completed"], self.m["items"]), (1, 3, 5))

    def test_lead_and_cycle_time_come_from_the_completed_items(self):
        # A-1, A-3, A-5 completed on 8 Dec: created 1 Nov (37 days), first status change 26 Nov (12 days)
        self.assertEqual((self.m["lead_median"], self.m["cycle_median"]), (37.0, 12.0))
        self.assertEqual((self.m["lead_p85"], self.m["cycle_p85"]), (37.0, 12.0))

    def test_nothing_to_measure_is_none_never_a_guess(self):
        m = metrics.sprint_metrics(S, [issue("A-2", 3, cat="indeterminate")], RULES, TODAY)
        self.assertEqual((m["lead_median"], m["cycle_median"], m["completed_points"]), (None, None, 0))
        self.assertIsNone(metrics.sprint_metrics(S, [], RULES, TODAY)["completion_pct"])

    def test_percentiles(self):
        self.assertEqual(metrics._percentile([1, 2, 3, 4, 10], 50), 3)
        self.assertEqual(metrics._percentile([1, 2, 3, 4, 10], 85), 10)
        self.assertIsNone(metrics._percentile([], 50))

    def test_ageing_needs_a_limit(self):
        old = issue("A-9", cat="indeterminate", created=datetime(2026, 6, 1))
        self.assertEqual(metrics.aging_items([old], RULES, TODAY), [])
        r = copy.deepcopy(RULES)
        r["metrics"]["aging_days"] = 90
        self.assertEqual(metrics.aging_items([old, issue("A-1", cat="done", created=datetime(2026, 6, 1))], r, TODAY), ["A-9"])


class TrendTest(unittest.TestCase):
    def test_rows_show_each_sprint_and_a_trend_and_follow_the_switches(self):
        a = metrics.sprint_metrics(S, [issue("A-1", 5)], RULES, TODAY)
        b = metrics.sprint_metrics(S, [issue("A-1", 8)], RULES, TODAY)
        rows = {r[0]: r for r in metrics.trend_rows([a, b], RULES)}
        self.assertEqual(rows["Completed points"][1:], ["5", "8", "up"])
        self.assertEqual(rows["Completion"][1:], ["100%", "100%", "same"])
        r = copy.deepcopy(RULES)
        r["metrics"].update({"lead_and_cycle_time": False, "defects_vs_stories": False, "scope_change": False})
        names = [x[0] for x in metrics.trend_rows([a], r)]
        self.assertNotIn("Lead time, median (days)", names)
        self.assertNotIn("Defects in the sprint", names)
        self.assertNotIn("Added after the start (points)", names)
        self.assertEqual(metrics.trend_rows([a], RULES)[0][-1], "")      # one sprint: no trend


class FakeJira:
    def __init__(self, sprints, by_sprint):
        self.sprints_, self.by = sprints, by_sprint

    def sprints(self, board, state):
        return list(self.sprints_) if state == "closed" else []

    def sprint_issues(self, sprint_id, cfg):
        if self.by[sprint_id] is RuntimeError:
            raise RuntimeError("boom https://secret.example.test/x?token=SECRET")
        return self.by[sprint_id]


def ctx(jira, today=TODAY, preview=False, r=None):
    c = runner.Context(jira, r or RULES, 1, "AB", today, NOW)
    c.preview = preview
    return c


class JobTest(unittest.TestCase):
    def test_one_scorecard_per_completed_sprint_with_the_earlier_sprints_beside_it(self):
        j = FakeJira([S4, S], {4: [issue("A-1", 3, changed=datetime(2026, 11, 20))], 5: [issue("A-1", 5)]})
        items = runner.build_items("sprint_metrics", ctx(j))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual((it["key"], it["title"]), ("5:metrics", "Sprint metrics: S5"))
        self.assertEqual(it["columns"], ["Metric", "25 Nov", "09 Dec", "Trend"])
        self.assertEqual({r[0]: r[1:] for r in it["rows_table"]}["Completed points"], ["3", "5", "up"])
        self.assertIn("Team level only", it["text"])
        self.assertIn("not for comparing teams", it["text"])
        self.assertEqual(it["widths"], [4, 1, 1, 1])

    def test_it_waits_for_a_completed_sprint_and_a_preview_takes_the_latest(self):
        j = FakeJira([S], {5: [issue("A-1", 5)]})
        self.assertEqual(runner.build_items("sprint_metrics", ctx(j, today=date(2026, 12, 20))), [])
        self.assertEqual(len(runner.build_items("sprint_metrics", ctx(j, today=date(2026, 12, 20), preview=True))), 1)
        self.assertEqual(runner.build_items("sprint_metrics", ctx(FakeJira([], {}))), [])

    def test_a_limit_adds_a_line_only_when_it_is_passed_and_a_data_gap_is_stated(self):
        r = copy.deepcopy(RULES)
        r["metrics"]["carry_over_max_pct"] = 20
        j = FakeJira([S], {5: [issue("A-1", 5), issue("A-2", 5, cat="indeterminate"), issue("A-3", None)]})
        text = runner.build_items("sprint_metrics", ctx(j, r=r))[0]["text"]
        self.assertIn("Carry-over is 50% against the agreed limit of 20%", text)
        self.assertIn("1 item(s) had no estimate", text)
        self.assertNotIn("Carry-over is", runner.build_items("sprint_metrics", ctx(j))[0]["text"])    # no limit set: no verdict

    def test_an_unreadable_earlier_sprint_is_a_problem_not_a_crash_and_nothing_secret_leaks(self):
        c = ctx(FakeJira([S4, S], {4: RuntimeError, 5: [issue("A-1", 5)]}))
        it = runner.build_items("sprint_metrics", c)[0]
        self.assertEqual(it["columns"], ["Metric", "09 Dec", "Trend"])
        self.assertTrue(c.problems and "sprint metrics (S4)" in c.problems[0])
        self.assertNotIn("SECRET", json.dumps(c.problems))

    def test_nobody_is_named_and_it_is_wired_in(self):
        it = runner.build_items("sprint_metrics", ctx(FakeJira([S], {5: [issue("A-1", 5)]})))[0]
        self.assertNotIn("assignee", json.dumps(it).lower())
        self.assertIn("sprint_metrics", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["sprint_metrics"], "Sprint Metrics")
        stages, _ = teams_sender.stages_for("sprint_metrics", RULES["schedule"]["jobs"]["sprint_metrics"])
        self.assertEqual([(s["channel"], s["max_posts"]) for s in stages], [("weekly", 1)])
        self.assertNotIn("metrics", UNBUILT_RULES)


class HistoryTest(unittest.TestCase):
    def test_the_first_status_change_is_read_from_the_history(self):
        base = {"summary": "s", "issuetype": {"name": "Story"}, "status": {"name": "x", "statusCategory": {"key": "done"}}, "updated": "2026-12-01T10:00:00.000+0000"}
        raw = {"key": "A-1", "fields": base, "changelog": {"histories": [
            {"created": "2026-12-03T09:00:00.000+0000", "items": [{"field": "status"}]},
            {"created": "2026-12-01T09:00:00.000+0000", "items": [{"field": "assignee"}]},
            {"created": "2026-12-02T09:00:00.000+0000", "items": [{"field": "status"}]}]}}
        self.assertEqual(normalise_issue(raw, {"story_points_field": "x"}).first_status_change, datetime(2026, 12, 2, 9))
        self.assertIsNone(normalise_issue({"key": "A-2", "fields": base}, {"story_points_field": "x"}).first_status_change)


if __name__ == "__main__":
    unittest.main()
