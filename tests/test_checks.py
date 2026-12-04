import copy
import unittest
from datetime import date, datetime

from agent import checks
from agent.cli import render, route
from agent.jira import Issue, Sprint, adf_text, normalise_issue
from agent.rules import DEFAULTS, active_waiver

NOW = datetime(2026, 12, 9, 9, 0)  # Wednesday
GOOD_DESC = "As a customer I want to pay by card so that I can finish checkout quickly."
GOOD_AC = "Given a valid card\nWhen I pay\nThen I see a receipt\nGiven an expired card\nWhen I pay\nThen I see an error"


def issue(key="K-1", **kw) -> Issue:
    base = dict(key=key, summary="s", type="Story", status="In Progress", status_category="indeterminate", points=3,
                assignee="Ann", description=GOOD_DESC + "\n" + GOOD_AC, ac_text="", updated=NOW, status_changed=NOW,
                flagged=False, labels=[], epic="E-1", links=[])
    base.update(kw)
    return Issue(**base)


def sprint(goal="Ship checkout", start=datetime(2026, 12, 7), end=datetime(2026, 12, 21)):
    return Sprint(1, "Sprint 1", "active", goal, start, end)


def rules():
    return copy.deepcopy(DEFAULTS)


def names(fs, **flt):
    return sorted(f.rule for f in fs if all(getattr(f, k) == v for k, v in flt.items()))


class Planning(unittest.TestCase):
    def test_clean_sprint_has_no_findings(self):
        self.assertEqual(checks.check_planning(sprint(), [issue()], 10, rules(), NOW.date()), [])

    def test_goal_capacity_and_dor(self):
        issues = [issue("K-1", points=9, description="short"), issue("K-2", points=None, epic=None)]
        fs = checks.check_planning(sprint(goal=" "), issues, 5, rules(), NOW.date())
        r = names(fs)
        for expected in ("sprint_goal", "capacity", "story_too_large", "estimate_scale", "dor_description",
                         "dor_estimate", "dor_traceability"):
            self.assertIn(expected, r)
        self.assertIn("dor_acceptance_criteria", names(fs, issue_key="K-1"))

    def test_capacity_respects_tolerance(self):
        issues = [issue("K-1", points=5), issue("K-2", points=5)]  # 10 pts
        self.assertEqual(names(checks.check_planning(sprint(), issues, 10, rules(), NOW.date())), [])
        self.assertEqual(names(checks.check_planning(sprint(), issues, 8, rules(), NOW.date())), ["capacity"])  # 8.8

    def test_no_velocity_history_is_info_not_fail(self):
        fs = checks.check_planning(sprint(), [issue()], None, rules(), NOW.date())
        self.assertEqual([(f.rule, f.severity) for f in fs], [("capacity", "info")])

    def test_dependency_outside_sprint(self):
        link = {"type": "Blocks", "direction": "inward", "phrase": "is blocked by", "key": "X-9",
                "status_category": "indeterminate"}
        fs = checks.check_planning(sprint(), [issue(links=[link])], 10, rules(), NOW.date())
        self.assertEqual(names(fs), ["dependency_outside_sprint"])
        link["status_category"] = "done"
        self.assertEqual(checks.check_planning(sprint(), [issue(links=[link])], 10, rules(), NOW.date()), [])

    def test_epics_and_subtasks_are_not_checked(self):
        fs = checks.check_planning(sprint(), [issue("E-1", type="Epic", points=None, description="")], 10, rules(),
                                   NOW.date())
        self.assertEqual(fs, [])

    def test_waiver_marks_finding_but_expired_waiver_does_not(self):
        r = rules()
        r["waivers"] = [{"rule": "dor_estimate", "issue": "K-2", "reason": "spike", "until": "2026-12-31"}]
        fs = checks.check_planning(sprint(), [issue("K-2", points=None)], 10, r, NOW.date())
        self.assertEqual(fs[0].waived, "spike")
        r["waivers"][0]["until"] = "2026-12-01"
        self.assertIsNone(checks.check_planning(sprint(), [issue("K-2", points=None)], 10, r, NOW.date())[0].waived)

    def test_criteria_counting(self):
        self.assertEqual(checks.count_criteria(issue(description="", ac_text="one\n\ntwo\nthree")), 3)
        self.assertEqual(checks.count_criteria(issue(description=GOOD_AC)), 2)
        self.assertEqual(checks.count_criteria(issue(description="no criteria here")), 0)

    def test_velocity_average(self):
        self.assertEqual(checks.velocity_average([1, 20, 30, 40], 3), 30)
        self.assertIsNone(checks.velocity_average([], 3))


class Daily(unittest.TestCase):
    def test_working_days_skip_weekends(self):
        self.assertEqual(checks.working_days_between(datetime(2026, 12, 4, 9), datetime(2026, 12, 7, 9)), 1)  # Fri->Mon
        self.assertEqual(checks.working_days_between(datetime(2026, 12, 7), datetime(2026, 12, 9)), 2)

    def test_stale_and_unassigned(self):
        old = datetime(2026, 12, 1)
        fs = checks.check_daily(sprint(), [issue("K-1", updated=old, status_changed=old, assignee=None)], rules(), NOW)
        self.assertEqual(names([f for f in fs if f.issue_key == "K-1"]), ["in_progress_unassigned", "stale"])

    def test_blocker_not_escalated_vs_linked(self):
        old = datetime(2026, 12, 1)
        blocked = issue("K-1", flagged=True, status_changed=old, updated=NOW)
        self.assertIn("blocker_not_escalated", names(checks.check_daily(sprint(), [blocked], rules(), NOW)))
        link = {"type": "Blocks", "direction": "inward", "phrase": "is blocked by", "key": "X-1",
                "status_category": "indeterminate"}
        blocked.links = [link]
        self.assertNotIn("blocker_not_escalated", names(checks.check_daily(sprint(), [blocked], rules(), NOW)))

    def test_wip_limit_is_about_items(self):
        three = [issue(f"K-{n}") for n in range(3)]
        fs = checks.check_daily(sprint(), three, rules(), NOW)
        wip = [f for f in fs if f.rule == "wip_limit"]
        self.assertEqual(len(wip), 1)
        self.assertIn("K-0", wip[0].evidence)

    def test_done_and_todo_items_ignored(self):
        old = datetime(2026, 12, 1)
        items = [issue("K-1", status_category="done", updated=old, status_changed=old),
                 issue("K-2", status_category="new", updated=old, status_changed=old)]
        self.assertEqual(names(checks.check_daily(sprint(), items, rules(), NOW)), [])

    def test_burndown_risk(self):
        items = [issue("K-1", points=10, status_category="indeterminate")]
        late = datetime(2026, 12, 18)  # ~21% of sprint left, 100% remaining
        self.assertIn("burndown_risk", names(checks.check_daily(sprint(), items, rules(), late)))
        early = datetime(2026, 12, 7, 12)
        self.assertNotIn("burndown_risk", names(checks.check_daily(sprint(), items, rules(), early)))

    def test_failures_sorted_first(self):
        old = datetime(2026, 12, 1)
        items = [issue("K-1", updated=old, status_changed=old), issue("K-2", flagged=True, status_changed=old)]
        fs = checks.check_daily(sprint(), items, rules(), NOW)
        self.assertEqual(fs[0].severity, "fail")


class Plumbing(unittest.TestCase):
    def test_waiver_expiry_helper(self):
        r = {"waivers": [{"rule": "stale", "until": "2026-01-01"}]}
        self.assertIsNone(active_waiver(r, "stale", "K-1", date(2026, 12, 9)))

    def test_adf_flatten(self):
        doc = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Hello"}]},
                                          {"type": "paragraph", "content": [{"type": "text", "text": "World"}]}]}
        self.assertEqual(adf_text(doc).split(), ["Hello", "World"])

    def test_normalise_issue(self):
        raw = {"key": "K-5", "fields": {
            "summary": "x", "issuetype": {"name": "Story"},
            "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
            "customfield_10016": 5, "assignee": {"displayName": "Bo"}, "description": "d",
            "updated": "2026-12-08T10:00:00.000+0000", "labels": ["blocked"], "parent": {"key": "E-2"},
            "issuelinks": [{"type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
                            "inwardIssue": {"key": "X-1", "fields": {"status": {"statusCategory": {"key": "new"}}}}}]},
            "changelog": {"histories": [{"created": "2026-12-03T09:00:00.000+0000",
                                         "items": [{"field": "status"}]}]}}
        i = normalise_issue(raw, DEFAULTS["jira"])
        self.assertEqual((i.points, i.epic, i.assignee, i.status_changed.day), (5.0, "E-2", "Bo", 3))
        self.assertEqual(i.links[0]["phrase"], "is blocked by")

    def test_router(self):
        self.assertEqual(route("What is stuck in the sprint?"), "daily")
        self.assertEqual(route("is the next sprint ready for planning"), "planning")
        self.assertEqual(route("write stories from the FRS"), "frs")
        self.assertEqual(route("is the backlog ready for refinement?"), "refinement")
        self.assertEqual(route("what is the velocity trend"), "metrics")
        self.assertEqual(route("any retro actions open"), "retro")
        self.assertIsNone(route("hello"))

    def test_render_verdicts_and_waived(self):
        f1 = checks.Finding("r", "fail", "K-1", "e", "s")
        f2 = checks.Finding("r2", "warn", "K-2", "e", "s", waived="ok")
        out = render("T", {}, [f1, f2])
        self.assertIn("FAIL", out)
        self.assertIn("## Waived", out)
        self.assertIn("PASS", render("T", {}, []))


if __name__ == "__main__":
    unittest.main()
