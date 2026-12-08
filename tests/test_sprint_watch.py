"""Sprint closure watch, data-quality scorecard and the run heartbeat. A fake Jira and fake posting are used: nothing touches the network."""
import copy
import io
import json
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import requests

from agent import audit, checks, cli, heartbeat, runner, teams_sender as ts
from agent.jira import Issue, Sprint
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 8)                      # a Tuesday
NOW = datetime(2026, 12, 8, 12, 0)


def sprint(sid, name, start, end, state="closed", complete=None):
    return Sprint(sid, name, state, "goal", datetime.fromisoformat(start), datetime.fromisoformat(end), datetime.fromisoformat(complete) if complete else None)


def issue(key, typ="Story", points=3, assignee="A", description="x" * 40, fix=("1.0",), comps=("web",), epic="E-1", subs=("SDT", "TCC", "TCE"), ac=""):
    return Issue(key=key, summary="s", type=typ, status="To Do", status_category="new", points=points, assignee=assignee, description=description,
                 ac_text=ac, updated=NOW, status_changed=NOW, flagged=False, labels=[], epic=epic, fix_versions=list(fix), components=list(comps),
                 subtask_types=list(subs))


class SprintClosureTest(unittest.TestCase):
    def test_an_active_sprint_past_its_end_is_a_failure(self):
        active = sprint(1, "S1", "2026-11-12", "2026-11-24", "active")
        f = checks.check_sprints(active, [], RULES, TODAY)
        self.assertEqual([x.rule for x in f if x.rule == "sprint_overdue"], ["sprint_overdue"])
        over = next(x for x in f if x.rule == "sprint_overdue")
        self.assertEqual((over.severity, over.issue_key), ("fail", "sprint:1"))
        self.assertIn("14 days later (limit 1)", over.evidence)

    def test_the_limit_is_in_days_after_the_end(self):
        active = sprint(1, "S1", "2026-11-24", "2026-12-07", "active")           # ended yesterday: within the one-day limit
        self.assertEqual([x for x in checks.check_sprints(active, [], RULES, TODAY) if x.rule == "sprint_overdue"], [])
        active = sprint(1, "S1", "2026-11-23", "2026-12-06", "active")           # two days over
        self.assertTrue([x for x in checks.check_sprints(active, [], RULES, TODAY) if x.rule == "sprint_overdue"])

    def test_sprint_length_uses_the_tolerance(self):
        ok = sprint(1, "ok", "2026-10-01", "2026-10-13", complete="2026-10-13")      # 12 days against 14, tolerance 2
        bad = sprint(2, "short", "2026-09-11", "2026-09-16", complete="2026-09-16")  # 5 days
        rules = [x.rule for x in checks.check_sprints(None, [ok, bad], RULES, TODAY)]
        self.assertEqual(rules.count("sprint_length"), 1)
        self.assertIn("ran 5 days against the agreed 14", next(x for x in checks.check_sprints(None, [bad], RULES, TODAY) if x.rule == "sprint_length").evidence)

    def test_completed_late_and_early_use_the_one_day_tolerance(self):
        late = sprint(1, "late", "2026-10-01", "2026-10-13", complete="2026-10-30")
        early = sprint(2, "early", "2026-10-01", "2026-10-13", complete="2026-10-08")
        fine = sprint(3, "fine", "2026-10-01", "2026-10-13", complete="2026-10-14")   # one day after: allowed
        f = checks.check_sprints(None, [late, early, fine], RULES, TODAY)
        self.assertEqual(sorted((x.rule, x.issue_key) for x in f if x.rule.startswith("sprint_closed")),
                         [("sprint_closed_early", "sprint:2"), ("sprint_closed_late", "sprint:1")])

    def test_a_waiver_marks_the_finding(self):
        rules = copy.deepcopy(RULES)
        rules["waivers"] = [{"rule": "sprint_overdue", "issue": "sprint:1", "reason": "release freeze", "until": "2026-12-31"}]
        f = checks.check_sprints(sprint(1, "S1", "2026-11-12", "2026-11-24", "active"), [], rules, TODAY)
        self.assertEqual(next(x for x in f if x.rule == "sprint_overdue").waived, "release freeze")

    def test_no_dates_no_findings(self):
        self.assertEqual(checks.check_sprints(None, [], RULES, TODAY), [])
        self.assertEqual(checks.check_sprints(Sprint(1, "S", "active", "", None, None), [], RULES, TODAY), [])


class DataQualityTest(unittest.TestCase):
    def test_counts_per_field_for_the_items_the_rules_apply_to(self):
        issues = [issue("A-1"), issue("A-2", assignee=None, fix=(), points=None), issue("A-3", comps=(), description=""),
                  issue("A-4", typ="Defect"), issue("A-5", typ="SDT"), issue("A-6", typ="Epic")]          # only A-1 to A-3 are checked
        rows = {name: (have, total) for name, have, total in checks.data_quality(issues, RULES)}
        self.assertEqual(rows["Description"], (2, 3))
        self.assertEqual(rows["Story points"], (2, 3))
        self.assertEqual(rows["Assignee"], (2, 3))
        self.assertEqual(rows["Fix version"], (2, 3))
        self.assertEqual(rows["Component"], (2, 3))
        self.assertEqual(rows["Sub-tasks (SDT, TCC, TCE)"], (3, 3))

    def test_acceptance_criteria_are_counted_from_the_field_or_the_description(self):
        two = "Given a" + chr(10) + "Given b"
        rows = {n: (h, t) for n, h, t in checks.data_quality([issue("A-1", ac=two), issue("A-2")], RULES)}
        self.assertEqual(rows["Acceptance criteria (at least 2)"], (1, 2))

    def test_only_fields_the_team_switched_on_are_listed(self):
        rules = copy.deepcopy(RULES)
        rules["story"]["definition_of_ready"] = ["estimate_present"]
        self.assertEqual([r[0] for r in checks.data_quality([issue("A-1")], rules)], ["Story points"])

    def test_no_items_gives_zero_of_zero(self):
        self.assertTrue(all(t == 0 for _, _, t in checks.data_quality([], RULES)))


class FakeJira:
    def sprints(self, board, state):
        if state == "active":
            return [sprint(7, "Sprint 7", "2026-11-12", "2026-11-24", "active")]
        return [sprint(5, "Sprint 5", "2026-10-15", "2026-10-27", complete="2026-10-30"), sprint(6, "Sprint 6", "2026-10-29", "2026-11-10", complete="2026-11-30")]

    def sprint_issues(self, sprint_id, cfg):
        return [issue("AB-1", fix=()), issue("AB-2", assignee=None)]

    def versions(self, project):
        return []


def ctx():
    return runner.Context(FakeJira(), RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: [])


class RunnerItemsTest(unittest.TestCase):
    def test_closure_items_are_keyed_per_sprint_and_rule_and_use_plain_labels(self):
        items = runner.build_items("sprint_closure_watch", ctx())
        keys = {i["key"] for i in items}
        self.assertIn("sprint:7:sprint_overdue", keys)
        self.assertIn("sprint:5:sprint_closed_late", keys)
        self.assertIn("sprint:6:sprint_closed_late", keys)
        row = next(i for i in items if i["key"] == "sprint:7:sprint_overdue")
        self.assertEqual(row["row"][0], "Sprint still active after its end date")
        self.assertNotIn("sprint_overdue\"", json.dumps([i["row"] for i in items]))

    def test_closure_posts_daily_and_escalates_once_after_three_days(self):
        key = "sprint:7:sprint_overdue"
        stages, parallel = ts.stages_for("sprint_closure_watch", RULES["schedule"]["jobs"]["sprint_closure_watch"])
        self.assertEqual(stages[0]["channel"], "daily")
        self.assertEqual((parallel["channel"], parallel["after_days"]), ("escalation", 3))
        self.assertTrue(key)

    def test_data_quality_item_is_sorted_lowest_first_with_shares(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            item = runner.build_items("data_quality", ctx())[0]
        self.assertEqual(item["columns"], ["Field", "Filled", "Share", "Missing in"])
        shares = [int(r[2].rstrip("%")) for r in item["rows_table"]]
        self.assertEqual(shares, sorted(shares))
        self.assertIn(["Fix version", "1 of 2", "50%", "AB-1"], item["rows_table"])
        self.assertTrue(item["key"].startswith("2026-W"))

    def test_both_jobs_are_supported_and_post_to_the_right_channels(self):
        self.assertIn("sprint_closure_watch", runner.SUPPORTED)
        self.assertIn("data_quality", runner.SUPPORTED)
        posts = ts.plan_posts(runner.build_items("data_quality", ctx()), RULES, {}, date(2026, 12, 8))
        self.assertEqual([p.channel for p in posts], ["weekly"])


class HeartbeatTest(unittest.TestCase):
    WORKING = ["Mon", "Tue", "Wed", "Thu", "Fri"]

    def test_status(self):
        self.assertEqual(heartbeat.check({"runs": []}, date(2026, 12, 12), self.WORKING)[0], "rest")       # Saturday
        self.assertEqual(heartbeat.check({"runs": []}, TODAY, self.WORKING)[0], "missing")
        state = {"runs": []}
        heartbeat.record(state, TODAY, ["daily_scrum_updates"], [])
        self.assertEqual(heartbeat.check(state, TODAY, self.WORKING)[0], "ok")
        self.assertEqual(heartbeat.check(state, date(2026, 12, 9), self.WORKING), ("missing", "no run is recorded for today; last recorded run: 2026-12-08"))

    def test_only_names_and_days_are_kept_and_old_runs_are_dropped(self):
        state = {"runs": []}
        for i in range(80):
            heartbeat.record(state, date.fromordinal(date(2026, 1, 1).toordinal() + i), ["a"], [])
        self.assertEqual(len(state["runs"]), heartbeat.KEEP)
        self.assertEqual(set(state["runs"][0]), {"date", "jobs", "failed"})

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "hb.json"
            self.assertEqual(heartbeat.load(p), {"runs": []})
            heartbeat.save({"runs": [{"date": "2026-12-08", "jobs": [], "failed": []}]}, p)
            self.assertEqual(heartbeat.last_run(heartbeat.load(p))["date"], "2026-12-08")


class HeartbeatCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.hb = t / "hb.json"
        self.stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(heartbeat, "STATE_FILE", self.hb),
                      mock.patch.object(ts, "STATE_FILE", t / "s.json"), mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test"))]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def beat(self, day="2026-12-08", apply=False, env=None, post=None):
        boom = mock.Mock(side_effect=AssertionError("network call"))
        buf, code = io.StringIO(), 0
        with mock.patch.dict("os.environ", env or {}, clear=True), mock.patch.object(requests, "post", post or boom), redirect_stdout(buf):
            try:
                cli.run_heartbeat(types.SimpleNamespace(team="tm", date=day, apply=apply))
            except SystemExit as e:
                code = e.code
        return buf.getvalue(), code, boom

    def test_a_missing_run_plans_an_alert_and_posts_nothing_in_a_dry_run(self):
        out, code, boom = self.beat()
        self.assertIn("[missing]", out)
        self.assertIn("[planned] alert to the escalation channel", out)
        boom.assert_not_called()

    def test_apply_posts_the_alert_to_escalation_and_it_names_no_error_text(self):
        post = mock.Mock(return_value=types.SimpleNamespace(raise_for_status=lambda: None))
        out, code, _ = self.beat(apply=True, env={"TEAMS_WEBHOOK_ESCALATION": "https://hook.example.test/x?sig=S"}, post=post)
        self.assertEqual(code, 0)
        self.assertEqual(post.call_count, 1)
        body = json.dumps(post.call_args.kwargs["json"])
        self.assertIn("no run today", body.lower())
        self.assertNotIn("sig=S", body)

    def test_a_recorded_run_and_a_weekend_stay_quiet(self):
        heartbeat.save({"runs": [{"date": "2026-12-08", "jobs": [], "failed": []}]}, self.hb)
        out, code, boom = self.beat()
        self.assertIn("[ok]", out)
        out, code, boom = self.beat(day="2026-12-12")
        self.assertIn("[rest]", out)
        boom.assert_not_called()

    def test_apply_without_the_escalation_webhook_is_reported(self):
        out, code, _ = self.beat(apply=True)
        self.assertEqual(code, 1)
        self.assertIn("TEAMS_WEBHOOK_ESCALATION is not set", out)


class RunRecordsHeartbeatTest(unittest.TestCase):
    def test_a_real_run_is_recorded_but_a_preview_or_dry_run_is_not(self):
        tmp = tempfile.TemporaryDirectory()
        t = Path(tmp.name)
        hb = t / "hb.json"
        stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(heartbeat, "STATE_FILE", hb),
                 mock.patch.object(ts, "STATE_FILE", t / "s.json"), mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test")),
                 mock.patch.object(cli, "JiraClient", return_value=FakeJira()), mock.patch.object(runner, "load_doc_pages", return_value=[])]
        for m in stack:
            m.start()
        try:
            def go(**kw):
                args = types.SimpleNamespace(team="tm", board=1, project="AB", jobs="data_quality", date="2026-12-08", preview=kw.get("preview", False), apply=kw.get("apply", False))
                post = mock.Mock(return_value=types.SimpleNamespace(raise_for_status=lambda: None))
                with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_WEEKLY": "https://hook.example.test/w"}, clear=True), mock.patch.object(requests, "post", post), \
                        redirect_stdout(io.StringIO()):
                    cli.run_runner(args)
            go()
            go(preview=True, apply=True)
            self.assertFalse(hb.exists())
            go(apply=True)
            self.assertEqual(json.loads(hb.read_text())["runs"][0]["jobs"], ["data_quality"])
        finally:
            for m in stack:
                m.stop()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
