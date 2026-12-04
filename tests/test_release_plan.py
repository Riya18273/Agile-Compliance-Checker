"""Quarterly release planning core: dates, sprint cut, capacity, scope, sprint fill, feature coverage. No network."""
import unittest
from datetime import date

from agent import release_plan as rp
from agent.state import Story


def story(id, points=3, deps=(), rank=1, ready=True, reason=""):
    s = Story(id=id, title=id, persona="p", points=points, depends_on=list(deps), rank=rank)
    s.ready, s.ready_reason = ready, reason
    return s


class DatesTest(unittest.TestCase):
    def test_quarter_windows_and_lengths(self):
        self.assertEqual(rp.quarter_window(2027, 1), (date(2027, 1, 1), date(2027, 3, 31)))
        self.assertEqual(rp.quarter_window(2027, 4), (date(2027, 10, 1), date(2027, 12, 31)))
        for q, days in ((1, 90), (2, 91), (3, 92), (4, 92)):
            s, e = rp.quarter_window(2027, q)
            self.assertEqual((e - s).days + 1, days)
        self.assertEqual(rp.quarter_window(2028, 1)[1], date(2028, 3, 31))  # leap year: 91 days
        with self.assertRaises(ValueError):
            rp.quarter_window(2027, 5)

    def test_next_quarter(self):
        self.assertEqual(rp.next_quarter(date(2026, 12, 4)), (2027, 1))
        self.assertEqual(rp.next_quarter(date(2027, 2, 10)), (2027, 2))
        self.assertEqual(rp.next_quarter(date(2027, 9, 30)), (2027, 4))

    def test_14_day_sprints_fit_six_per_quarter_with_hardening(self):
        for q, spare in ((1, 6), (2, 7), (3, 8), (4, 8)):
            s, e = rp.quarter_window(2027, q)
            sprints, hard = rp.cut_sprints(s, e, 14)
            self.assertEqual(len(sprints), 6)
            self.assertEqual(hard["days"], spare)
            self.assertEqual(sprints[-1]["end"] + (hard["end"] - hard["start"]) + __import__("datetime").timedelta(days=1), e)

    def test_q1_2027_dates(self):
        sprints, hard = rp.cut_sprints(*rp.quarter_window(2027, 1), 14)
        self.assertEqual([(p["start"].isoformat(), p["end"].isoformat()) for p in sprints],
                         [("2027-01-01", "2027-01-14"), ("2027-01-15", "2027-01-28"), ("2027-01-29", "2027-02-11"),
                          ("2027-02-12", "2027-02-25"), ("2027-02-26", "2027-03-11"), ("2027-03-12", "2027-03-25")])
        self.assertEqual((hard["start"], hard["end"]), (date(2027, 3, 26), date(2027, 3, 31)))

    def test_no_sprint_crosses_the_quarter_and_exact_fit_has_no_hardening(self):
        sprints, hard = rp.cut_sprints(*rp.quarter_window(2027, 1), 15)  # 90 days = 6 x 15
        self.assertEqual((len(sprints), hard), (6, None))
        self.assertEqual(sprints[-1]["end"], date(2027, 3, 31))
        sprints, _ = rp.cut_sprints(date(2027, 1, 1), date(2027, 1, 20), 14)
        self.assertEqual(len(sprints), 1)
        with self.assertRaises(ValueError):
            rp.cut_sprints(date(2027, 1, 1), date(2027, 3, 31), 0)


class CapacityTest(unittest.TestCase):
    def test_buffer_and_enabler_share(self):
        c = rp.capacity(30, 6, buffer_pct=15, enabler_pct=15)
        self.assertEqual((c["per_sprint"], c["per_sprint_product"], c["enabler_per_sprint"], c["release_product"]), (25, 21, 4, 126))

    def test_without_enabler_share(self):
        c = rp.capacity(30, 6)
        self.assertEqual((c["per_sprint_product"], c["release_product"]), (25, 150))


class ScopeTest(unittest.TestCase):
    def test_rank_order_and_capacity(self):
        stories = [story("A", 5, rank=1), story("B", 5, deps=["A"], rank=2), story("C", 3, rank=3)]
        sel, exc = rp.select_scope(stories, 10)
        self.assertEqual([s.id for s in sel], ["A", "B"])
        self.assertEqual(exc[0][0], "C")
        self.assertIn("no capacity", exc[0][1])

    def test_blocker_not_in_release_moves_the_story_out_with_the_key(self):
        stories = [story("A", ready=False, reason="open question", rank=1), story("B", deps=["A"], rank=2)]
        sel, exc = rp.select_scope(stories, 50)
        self.assertEqual(sel, [])
        reasons = dict(exc)
        self.assertIn("not ready", reasons["A"])
        self.assertIn("blocked by A (not in this release)", reasons["B"])

    def test_released_blocker_counts_as_satisfied(self):
        sel, exc = rp.select_scope([story("B", deps=["X-1"], rank=1)], 50, satisfied=["X-1"])
        self.assertEqual([s.id for s in sel], ["B"])

    def test_unknown_blocker_is_named_as_unknown(self):
        _, exc = rp.select_scope([story("B", deps=["Z"], rank=1)], 50)
        self.assertIn("Z (unknown story)", exc[0][1])

    def test_unestimated_story_is_left_out(self):
        _, exc = rp.select_scope([story("B", points=None, rank=1)], 50)
        self.assertEqual(exc, [("B", "no estimate")])


class SprintFillTest(unittest.TestCase):
    def sprints(self, n):
        return [{"sprint": i + 1, "start": date(2027, 1, 1), "end": date(2027, 1, 14)} for i in range(n)]

    def test_blockers_are_never_in_a_later_sprint(self):
        stories = [story("A", 5, rank=1), story("B", 5, deps=["A"], rank=2), story("C", 5, deps=["B"], rank=3)]
        plan, over = rp.fill_sprints(stories, self.sprints(3), 10)
        self.assertEqual(over, [])
        where = {sid: p["sprint"] for p in plan for sid in p["stories"]}
        self.assertTrue(where["A"] <= where["B"] <= where["C"])
        self.assertTrue(all(p["points"] <= 10 for p in plan))

    def test_overflow_is_reported(self):
        stories = [story("A", 5, rank=1), story("B", 5, rank=2), story("C", 5, rank=3)]
        plan, over = rp.fill_sprints(stories, self.sprints(1), 10)
        self.assertEqual([i for i, _ in over], ["C"])


class CoverageTest(unittest.TestCase):
    def test_statuses(self):
        feats = {"Complete one": {"stories": ["A", "B"]}, "Partial": {"stories": ["A", "Z"]},
                 "Deferred part": {"stories": ["A"], "deferred": ["cards"]}, "Absent": {"stories": ["Z"]}}
        got = {f["feature"]: f["status"] for f in rp.feature_coverage({"A", "B"}, feats)}
        self.assertEqual(got, {"Complete one": "Complete", "Partial": "Incomplete",
                               "Deferred part": "Working increment", "Absent": "Not in this release"})


class PlanReleaseTest(unittest.TestCase):
    def test_end_to_end_small_plan(self):
        stories = [story("A", 5, rank=1), story("B", 5, deps=["A"], rank=2), story("C", 3, deps=["B"], rank=3),
                   story("D", 3, deps=["A"], rank=4, ready=False, reason="open question")]
        plan = rp.plan_release(stories, date(2026, 12, 4), velocity=30, sprint_length_days=14, enabler_pct=15)
        self.assertEqual((plan["name"], plan["start"], plan["end"]), ("R2027-Q1", date(2027, 1, 1), date(2027, 3, 31)))
        self.assertEqual((len(plan["sprints"]), plan["points"], plan["capacity"]["release_product"]), (6, 13, 126))
        self.assertEqual(plan["headroom"], 113)
        self.assertEqual([i for i, _ in plan["excluded"]], ["D"])
        self.assertTrue(all(plan["checks"].values()))

    def test_year_and_quarter_can_be_chosen(self):
        plan = rp.plan_release([], date(2026, 12, 4), 30, 14, year=2027, quarter=3)
        self.assertEqual((plan["name"], plan["hardening"]["days"]), ("R2027-Q3", 8))


if __name__ == "__main__":
    unittest.main()
