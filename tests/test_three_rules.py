"""Items added after the sprint started, carry-over, and the message when a sprint starts. Pure checks first, then through the runner with a fake Jira."""
import copy
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import checks, runner
from agent.jira import Issue, Sprint
from agent.rules import UNBUILT_RULES, load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 12, 0)
START = datetime(2026, 12, 9)


def issue(key, typ="Story", cat="new", tagged=None, with_ac=False, created=None):
    ac = "Given a\nGiven b" if with_ac else ""
    return Issue(key=key, summary=f"Title of {key}", type=typ, status="x", status_category=cat, points=3, assignee="A", description="x" * 40, ac_text=ac,
                 updated=NOW, status_changed=NOW, flagged=False, labels=[], epic="E-1", fix_versions=["1"], components=["c"],
                 subtask_types=["SDT", "TCC", "TCE"], first_sprint_tagged_at=tagged, created=created)


def sprint(sid=9, start=START):
    return Sprint(sid, f"S{sid}", "active", "goal", start, datetime(2026, 12, 23))


class ScopeAddedTest(unittest.TestCase):
    def test_a_new_story_is_flagged_and_defects_are_only_counted(self):
        issues = [issue("A-1", tagged=datetime(2026, 12, 9, 15)),        # start day: planned scope
                  issue("A-2", tagged=datetime(2026, 12, 11, 9)),        # a new story two days later: flagged
                  issue("A-3", tagged=datetime(2026, 11, 20)),           # carried over: first tagged long ago
                  issue("A-4"),                                          # no history and no creation date: cannot be known
                  issue("A-5", typ="Defect", tagged=datetime(2026, 12, 12)),   # defects are found in QA: counted
                  issue("A-7", typ="Defect", created=datetime(2026, 12, 13)),  # no sprint history: the creation date is used
                  issue("A-8", typ="SDT", created=datetime(2026, 12, 13)),     # a sub-task added later: counted
                  issue("A-6", typ="Epic", tagged=datetime(2026, 12, 12))]     # epics are ignored
        f = checks.check_scope_added(sprint(), issues, RULES, date(2026, 12, 14))
        flagged = [x for x in f if x.issue_key]
        self.assertEqual([x.issue_key for x in flagged], ["A-2"])
        self.assertEqual(flagged[0].severity, "warn")
        self.assertIn("New story A-2", flagged[0].evidence)
        self.assertIn("2 day(s) after it started", flagged[0].evidence)
        counts = [x for x in f if not x.issue_key]
        self.assertEqual(len(counts), 1)
        self.assertEqual(counts[0].rule, "added_after_start_counts")
        self.assertEqual(counts[0].severity, "info")
        self.assertIn("2 x Defect", counts[0].evidence)
        self.assertIn("1 x SDT", counts[0].evidence)

    def test_a_new_story_with_only_a_creation_date_is_flagged(self):
        f = checks.check_scope_added(sprint(), [issue("A-9", created=datetime(2026, 12, 15))], RULES, date(2026, 12, 15))
        self.assertEqual([x.issue_key for x in f], ["A-9"])

    def test_no_count_line_when_nothing_was_added(self):
        self.assertEqual(checks.check_scope_added(sprint(), [issue("A-1", tagged=datetime(2026, 11, 20))], RULES, TODAY), [])

    def test_grace_days_and_missing_rule_and_missing_sprint(self):
        rules = copy.deepcopy(RULES)
        rules["planning"]["scope_added_after_start"]["grace_days"] = 2
        self.assertEqual(checks.check_scope_added(sprint(), [issue("A-2", tagged=datetime(2026, 12, 11))], rules, TODAY), [])
        del rules["planning"]["scope_added_after_start"]
        self.assertEqual(checks.check_scope_added(sprint(), [issue("A-2", tagged=datetime(2026, 12, 20))], rules, TODAY), [])
        self.assertEqual(checks.check_scope_added(None, [issue("A-2", tagged=datetime(2026, 12, 20))], RULES, TODAY), [])

    def test_a_waiver_applies(self):
        rules = copy.deepcopy(RULES)
        rules["waivers"] = [{"rule": "scope_added_after_start", "issue": "A-2", "reason": "agreed with the PO", "until": "2026-12-31"}]
        f = checks.check_scope_added(sprint(), [issue("A-2", tagged=datetime(2026, 12, 11))], rules, TODAY)
        self.assertEqual(f[0].waived, "agreed with the PO")


class CarryOverTest(unittest.TestCase):
    def test_an_item_in_more_sprints_in_a_row_than_the_limit_is_flagged(self):
        issues = [issue("A-1", cat="indeterminate"), issue("A-2", cat="indeterminate"), issue("A-3", cat="done"), issue("A-4", cat="new")]
        newest = [issue("A-1"), issue("A-2"), issue("A-3")]               # the sprint before this one
        older = [issue("A-1"), issue("A-3")]                                # the one before that: A-2 was not in it
        f = checks.check_carry_over(sprint(), issues, [newest, older], RULES, TODAY)    # limit 2 in the example rules
        self.assertEqual([x.issue_key for x in f], ["A-1"])                 # A-1 is in 3 in a row; A-2 in 2; A-3 is done; A-4 is new
        self.assertIn("3 sprints in a row", f[0].evidence)

    def test_a_gap_breaks_the_run_and_no_limit_means_no_check(self):
        issues = [issue("A-1", cat="indeterminate")]
        self.assertEqual(checks.check_carry_over(sprint(), issues, [[issue("A-9")], [issue("A-1")]], RULES, TODAY), [])
        rules = copy.deepcopy(RULES)
        rules["sprint"]["max_carry_count"] = None
        self.assertEqual(checks.check_carry_over(sprint(), issues, [[issue("A-1")], [issue("A-1")]], rules, TODAY), [])


class FakeJira:
    def __init__(self, issues, closed=(), fail_closed=False):
        self.issues, self.closed, self.fail_closed, self.reads = issues, list(closed), fail_closed, []

    def sprints(self, board, state):
        return [sprint()] if state == "active" else list(self.closed)

    def sprint_issues(self, sprint_id, cfg):
        self.reads.append(sprint_id)
        if self.fail_closed and sprint_id != 9:
            raise RuntimeError("boom https://secret.example.test/x?token=SECRET")
        return self.issues if sprint_id == 9 else [issue("A-1", cat="indeterminate")]


def ctx(jira, today=TODAY, preview=False):
    c = runner.Context(jira, RULES, 1, "AB", today, NOW)
    c.preview = preview
    return c


class RunnerTest(unittest.TestCase):
    def test_the_daily_findings_include_scope_added_and_carry_over_and_read_each_closed_sprint_once(self):
        closed = [Sprint(7, "S7", "closed", "", datetime(2026, 11, 11), datetime(2026, 11, 25), datetime(2026, 11, 25)),
                  Sprint(8, "S8", "closed", "", datetime(2026, 11, 25), datetime(2026, 12, 9), datetime(2026, 12, 9))]
        jira = FakeJira([issue("A-1", cat="indeterminate", tagged=datetime(2026, 11, 12)), issue("A-2", tagged=datetime(2026, 12, 11))], closed)
        c = ctx(jira, today=date(2026, 12, 12))
        rules = {f.rule: f.issue_key for f in c.daily_findings()}
        self.assertEqual(rules["scope_added_after_start"], "A-2")
        self.assertEqual(rules["carried_over_too_long"], "A-1")
        c.velocity                                                      # the velocity reads the same closed sprints: no second read
        self.assertEqual(sorted(jira.reads), [7, 8, 9])

    def test_an_unreadable_closed_sprint_is_a_problem_not_a_crash_and_the_error_is_clean(self):
        closed = [Sprint(8, "S8", "closed", "", datetime(2026, 11, 25), datetime(2026, 12, 9), datetime(2026, 12, 9))]
        c = ctx(FakeJira([issue("A-1")], closed, fail_closed=True))
        self.assertEqual(c.carry_findings(), [])
        self.assertTrue(c.problems and "carry-over" in c.problems[0])
        self.assertNotIn("SECRET", c.problems[0])
        self.assertNotIn("secret.example", c.problems[0])


class StartSummaryTest(unittest.TestCase):
    def test_it_posts_on_the_start_day_with_one_row_per_check_and_once_per_sprint_key(self):
        items = runner.build_items("sprint_start_summary", ctx(FakeJira([issue("A-1"), issue("A-2")])))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["key"], "9:start")
        self.assertEqual(it["title"], "Sprint started: S9")
        self.assertTrue(any(r[0] == "Acceptance criteria (at least 2)" and r[1] == 2 for r in it["rows_table"]))
        self.assertIn("2 items in the sprint", it["text"])

    def test_it_is_quiet_after_the_window_when_everything_passes_and_when_switched_off(self):
        jira = FakeJira([issue("A-1")])
        self.assertEqual(runner.build_items("sprint_start_summary", ctx(jira, today=date(2026, 12, 12))), [])          # three days in: too late
        self.assertEqual(len(runner.build_items("sprint_start_summary", ctx(jira, today=date(2026, 12, 10)))), 1)      # a missed run is caught the next day
        self.assertEqual(len(runner.build_items("sprint_start_summary", ctx(jira, today=date(2026, 12, 12), preview=True))), 1)
        c = ctx(jira)
        c.rules = copy.deepcopy(RULES)
        c.rules["planning"]["summary_on_start"]["enabled"] = False
        self.assertEqual(runner.build_items("sprint_start_summary", c), [])

    def test_it_is_a_supported_job_with_a_name_and_a_one_post_ladder(self):
        from agent import teams_sender
        self.assertIn("sprint_start_summary", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["sprint_start_summary"], "Sprint Start Summary")
        stages, _ = teams_sender.stages_for("sprint_start_summary", RULES["schedule"]["jobs"]["sprint_start_summary"])
        self.assertEqual([(s["channel"], s["max_posts"]) for s in stages], [("daily", 1)])

    def test_the_three_blocks_are_no_longer_listed_as_unbuilt(self):
        for name in ("planning.summary_on_start", "planning.scope_added_after_start", "sprint.max_carry_count"):
            self.assertNotIn(name, UNBUILT_RULES)


if __name__ == "__main__":
    unittest.main()
