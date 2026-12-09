"""Story review at sprint start: the INVEST gaps that code can find, and the card. Nothing touches the network."""
import copy
import json
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import estimate_review, runner, teams_sender
from agent.jira import Issue, Sprint
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 12, 0)
SPRINT = Sprint(9, "S9", "active", "goal", datetime(2026, 12, 9), datetime(2026, 12, 23))
GOOD = "Given a\nGiven b"


def issue(key, pts=3, typ="Story", ac=GOOD, links=None, title=None):
    return Issue(key=key, summary=title or f"Title of {key}", type=typ, status="x", status_category="new", points=pts, assignee="A", description="x" * 40, ac_text=ac,
                 updated=NOW, status_changed=NOW, flagged=False, labels=[], epic="E-1", links=links or [])


def block(key, cat="indeterminate"):
    return {"type": "Blocks", "direction": "inward", "phrase": "is blocked by", "key": key, "status_category": cat}


def rules(**invest):
    r = copy.deepcopy(RULES)
    r["estimate_review"]["invest"].update(invest)
    return r


def gaps(issues, r=None):
    return {k: [f.rule for f in fs] for k, fs in estimate_review.gaps_by_story(estimate_review.invest_findings(issues, r or RULES, TODAY)).items()}


class GapTest(unittest.TestCase):
    def test_each_letter_on_its_own(self):
        issues = [issue("A-1"), issue("A-2", links=[block("B-1")]), issue("A-3", pts=None), issue("A-4", pts=4), issue("A-5", pts=8), issue("A-6", ac="")]
        self.assertEqual(gaps(issues), {"A-2": ["invest_independent"], "A-3": ["invest_estimable"], "A-4": ["invest_estimable"],
                                        "A-5": ["invest_small"], "A-6": ["invest_testable"]})

    def test_a_finished_blocker_is_not_a_gap_and_a_blocker_that_is_open_names_its_key(self):
        self.assertEqual(gaps([issue("A-1", links=[block("B-1", "done")])]), {})
        f = estimate_review.invest_findings([issue("A-1", links=[block("B-9")])], RULES, TODAY)[0]
        self.assertEqual((f.severity, f.evidence), ("warn", "Blocked by B-9, which is not done"))

    def test_one_story_can_have_several_gaps_in_the_order_i_e_s_t(self):
        self.assertEqual(gaps([issue("A-1", pts=13, ac="", links=[block("B-1")])])["A-1"], ["invest_independent", "invest_small", "invest_testable"])
        self.assertEqual(gaps([issue("A-1", pts=None, ac="", links=[block("B-1")])])["A-1"], ["invest_independent", "invest_estimable", "invest_testable"])

    def test_the_evidence_quotes_the_data(self):
        by = {f.rule: f.evidence for f in estimate_review.invest_findings([issue("A-1", pts=8, ac="Given a")], RULES, TODAY)}
        self.assertIn("8 points, above the split threshold of 5", by["invest_small"])
        self.assertIn("1 acceptance criteria, 2 needed", by["invest_testable"])
        self.assertIn("4 points is not on the agreed scale", estimate_review.invest_findings([issue("A-1", pts=4)], RULES, TODAY)[0].evidence)

    def test_epics_sub_tasks_and_defects_are_not_reviewed(self):
        self.assertEqual(gaps([issue("A-1", typ="Epic", pts=None), issue("A-2", typ="SDT", pts=None), issue("A-3", typ="Defect", pts=None)]), {})

    def test_letters_can_be_switched_off_and_a_waiver_applies(self):
        self.assertEqual(gaps([issue("A-1", pts=8, ac="")], rules(small=False, testable=False)), {})
        r = rules()
        r["waivers"] = [{"rule": "invest_small", "issue": "A-1", "reason": "agreed to split mid-sprint", "until": "2026-12-31"}]
        self.assertEqual(gaps([issue("A-1", pts=8)], r), {})

    def test_the_acceptance_criteria_rule_off_means_not_enforced(self):
        r = copy.deepcopy(RULES)
        r["story"]["definition_of_ready"] = ["estimate_present"]
        self.assertEqual(gaps([issue("A-1", ac="")], r), {})


class FakeJira:
    def __init__(self, issues, sprint=SPRINT):
        self.issues, self.sprint = issues, sprint

    def sprints(self, board, state):
        return [self.sprint] if state == "active" and self.sprint else []

    def sprint_issues(self, sprint_id, cfg):
        return self.issues


def ctx(issues, today=TODAY, preview=False, key=None, r=None, sprint=SPRINT):
    c = runner.Context(FakeJira(issues, sprint), r or RULES, 1, "AB", today, NOW)
    c.preview, c.only_key = preview, key
    return c


class CardTest(unittest.TestCase):
    def test_one_row_per_story_with_a_gap_with_the_gaps_highlighted_and_the_reasons(self):
        issues = [issue("A-1"), issue("A-2", pts=8, ac="", title="Export transactions"), issue("A-3", pts=None)]
        it = runner.build_items("estimate_review", ctx(issues))[0]
        self.assertEqual((it["key"], it["title"]), ("9:invest", "Story review at sprint start: S9"))
        self.assertEqual(it["columns"], ["Key", "Title", "Points now", "INVEST gaps", "Why"])
        by = {r[0].split("]")[0].lstrip("["): r for r in it["rows_table"]}
        self.assertEqual(sorted(by), ["A-2", "A-3"])                                        # A-1 has nothing to show
        self.assertEqual(by["A-2"][1:4], ["Export transactions", "8", "!!Small, Testable"])
        self.assertIn("8 points, above the split threshold of 5; 0 acceptance criteria, 2 needed", by["A-2"][4])
        self.assertEqual(by["A-3"][2], "none")
        self.assertIn("2 of 3 stories", it["text"])
        self.assertIn("Negotiable and Valuable are not checked", it["text"])
        self.assertIn("nothing changes in Jira", it["text"])

    def test_no_gaps_says_so_and_how_many_were_checked(self):
        it = runner.build_items("estimate_review", ctx([issue("A-1"), issue("A-2")]))[0]
        self.assertEqual((it["columns"], it["rows_table"]), ([], []))
        self.assertIn("2 stories checked", it["text"])
        self.assertIn("no gaps found", it["text"])

    def test_only_on_the_start_day_or_the_day_after_unless_preview_or_one_story(self):
        issues = [issue("A-1", pts=None)]
        self.assertEqual(len(runner.build_items("estimate_review", ctx(issues, today=date(2026, 12, 10)))), 1)
        self.assertEqual(runner.build_items("estimate_review", ctx(issues, today=date(2026, 12, 11))), [])
        self.assertEqual(len(runner.build_items("estimate_review", ctx(issues, today=date(2026, 12, 15), preview=True))), 1)
        self.assertEqual(len(runner.build_items("estimate_review", ctx(issues, today=date(2026, 12, 15), key="A-1"))), 1)
        self.assertEqual(runner.build_items("estimate_review", ctx(issues, sprint=None)), [])

    def test_one_story_limits_the_run_and_has_its_own_post_key(self):
        issues = [issue("A-1", pts=None), issue("A-2", pts=None)]
        it = runner.build_items("estimate_review", ctx(issues, key="A-2"))[0]
        self.assertEqual(it["key"], "9:invest:A-2")
        self.assertEqual(len(it["rows_table"]), 1)
        self.assertIn("A-2", it["rows_table"][0][0])
        c = ctx(issues, key="Z-9")
        self.assertEqual(runner.build_items("estimate_review", c), [])
        self.assertIn("Z-9 is not in the active sprint", c.problems[0])

    def test_rows_over_the_cap_are_counted(self):
        r = copy.deepcopy(RULES)
        r["estimate_review"]["max_rows"] = 2
        it = runner.build_items("estimate_review", ctx([issue(f"A-{n}", pts=None) for n in range(5)], r=r))[0]
        self.assertEqual(len(it["rows_table"]), 2)
        self.assertIn("The first 2 are listed", it["text"])

    def test_nobody_is_named_and_it_is_wired_in_with_a_one_post_ladder(self):
        it = runner.build_items("estimate_review", ctx([issue("A-1", pts=None)]))[0]
        self.assertNotIn("assignee", json.dumps(it).lower())
        self.assertIn("estimate_review", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["estimate_review"], "Story Review")
        stages, _ = teams_sender.stages_for("estimate_review", RULES["schedule"]["jobs"]["estimate_review"])
        self.assertEqual([(s["channel"], s["max_posts"]) for s in stages], [("daily", 1)])

    def test_the_card_with_no_table_builds(self):
        item = runner.build_items("estimate_review", ctx([issue("A-1")]))[0]
        posts = teams_sender.plan_posts([item], RULES, {}, TODAY, force=True)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].card["attachments"][0]["content"]["body"][0]["text"], "Story review at sprint start: S9 (preview)")


class SwitchTest(unittest.TestCase):
    def test_the_job_is_switched_off_in_the_rules_so_the_scheduled_run_skips_it(self):
        self.assertIs(RULES["schedule"]["jobs"]["estimate_review"].get("enabled"), False)
        src = (Path(__file__).resolve().parent.parent / "agent" / "cli.py").read_text(encoding="utf-8")
        self.assertIn('.get("enabled", True)', src)


if __name__ == "__main__":
    unittest.main()
