"""The runner: live-Jira data (a fake client here) to message items, the preview, the job-failure alert, no names, no network in a dry run."""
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

from agent import audit, cli, runner, teams_sender as ts
from agent import release_docs as rd
from agent.jira import Issue, Sprint, Version
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
NOW = datetime(2026, 12, 8, 12, 0)
TODAY = NOW.date()
NAME = "Real Person Name"


def issue(key, cat, status, pts=3, assignee=NAME):
    return Issue(key=key, summary="s", type="Story", status=status, status_category=cat, points=pts, assignee=assignee, description="",
                 ac_text="", updated=datetime(2026, 11, 20), status_changed=datetime(2026, 11, 20), flagged=False, labels=[], epic=None)


class FakeJira:
    def __init__(self, fail_versions=False):
        self.fail_versions = fail_versions

    def versions(self, project):
        if self.fail_versions:
            raise RuntimeError("boom with https://secret.example.test/path?sig=SECRET")
        return [Version("1", "1.0.0", project, False, False, date(2026, 11, 1)), Version("2", "1.1.0", project, True, False, date(2026, 11, 2)),
                Version("3", "1.2.0", project, False, False, None)]

    def sprints(self, board, state):
        if state == "active":
            return [Sprint(7, "Sprint 7", "active", "", datetime(2026, 11, 12), datetime(2026, 11, 24))]
        return []

    def sprint_issues(self, sprint_id, cfg):
        return [issue("AB-1", "new", "To Do"), issue("AB-2", "indeterminate", "In Progress"), issue("AB-3", "indeterminate", "In Progress"),
                issue("AB-4", "indeterminate", "In Progress"), issue("AB-5", "done", "Done")]


REQUIRED = [r["name"] for r in RULES["release_documents"]["required"]]


def index(version="1.1.0", skip=()):
    """A document index with the ten required items and a child page per item for one version, except the skipped ones."""
    pages = [rd.DocPage(str(i), name, "page", None) for i, name in enumerate(REQUIRED, 1)]
    for i, name in enumerate(REQUIRED[:-1], 1):          # the last item (Knowledge Base) is not versioned
        if name not in skip:
            pages.append(rd.DocPage(str(100 + i), f"{version} - {name}", "page", str(i), 2))
    pages.append(rd.DocPage("999", "child of knowledge base", "page", str(len(REQUIRED)), 2))
    return pages


def ctx(jira=None, pages=None):
    return runner.Context(jira or FakeJira(), RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: pages if pages is not None else [])


class ItemsTest(unittest.TestCase):
    def test_overdue_items_have_days_late_and_skip_released_and_undated(self):
        items = runner.build_items("overdue_release", ctx())
        self.assertEqual([i["key"] for i in items], ["1.0.0"])
        self.assertEqual(items[0]["row"], ["1.0.0", "2026-11-01", 37, "fail"])

    def test_daily_item_counts_groups_and_names_nobody(self):
        item = runner.build_items("daily_scrum_updates", ctx())[0]
        self.assertEqual([r[:2] for r in item["rows_table"]], [["Open (not started)", 1], ["In progress", 3], ["Done", 1]])
        self.assertIn("Sprint ends 2026-11-24 (14 days ago)", item["text"])
        self.assertNotIn(NAME, json.dumps(item))                    # team level only

    def test_team_level_strips_a_name_from_the_wip_finding(self):
        self.assertEqual(runner.team_level("Real Person Name has 3 items in progress (limit 2): AB-2"), "Someone has 3 items in progress (limit 2): AB-2")

    def test_planning_rows_are_one_per_story_in_plain_words(self):
        items = runner.build_items("sprint_planning_compliance", ctx())
        keys = [i["key"] for i in items]
        self.assertEqual(keys[0], "sprint:sprint_goal")                         # the sprint-level row comes first
        self.assertEqual(sorted(keys[1:]), ["AB-1", "AB-2", "AB-3", "AB-4", "AB-5"])
        row = next(i for i in items if i["key"] == "AB-1")
        self.assertEqual(row["columns"], ["Item", "Title", "Missing"])
        self.assertIn("Acceptance criteria (at least 2)", row["row"][2])
        self.assertIn("Sub-tasks (SDT, TCC, TCE)", row["row"][2])
        blob = json.dumps(items)
        self.assertNotIn("dor_", blob)                                            # no internal rule names reach the reader
        self.assertNotIn("sprint_goal\"", blob.replace('"key": "sprint:sprint_goal"', ""))
        self.assertIn("need attention", items[0]["text"])

    def test_keys_link_to_jira_when_the_address_is_set(self):
        with mock.patch.dict("os.environ", {"JIRA_BASE_URL": "https://j.example.test"}, clear=True):
            row = next(i for i in runner.build_items("sprint_planning_compliance", ctx()) if i["key"] == "AB-1")
        self.assertEqual(row["row"][0], "[AB-1](https://j.example.test/browse/AB-1)")
        with mock.patch.dict("os.environ", {}, clear=True):
            row = next(i for i in runner.build_items("sprint_planning_compliance", ctx()) if i["key"] == "AB-1")
        self.assertEqual(row["row"][0], "AB-1")

    def test_every_rule_the_planning_check_can_raise_has_a_plain_label(self):
        for rule in ("sprint_goal", "capacity", "dor_description", "dor_acceptance_criteria", "dor_estimate", "dor_fix_version", "dor_component",
                     "dor_required_subtasks", "dor_assignee", "dor_traceability", "dor_open_question", "dor_time_before_sprint", "estimate_scale",
                     "story_too_large", "dependency_outside_sprint", "unassigned_started"):
            self.assertNotEqual(runner.label(rule), rule)
            self.assertNotIn("_", runner.label(rule))
        self.assertEqual(runner.label("some_new_rule"), "Some new rule")        # an unknown rule still reads as words

    def test_weekly_summary_counts_the_areas_and_adds_the_document_status(self):
        item = runner.build_items("weekly_summary", ctx(pages=index(skip=("Epic List", "Release Notes"))))[0]
        rows = {r[0]: r for r in item["rows_table"]}
        self.assertEqual(list(rows)[:3], ["Sprint planning", "Daily health", "Overdue releases"])
        self.assertEqual(rows["Overdue releases"][1], 1)
        self.assertEqual(rows["Documents 1.1.0"][1], 2)
        self.assertEqual(rows["Documents 1.1.0"][2], "missing: Epic List, Release Notes")
        self.assertTrue(item["key"].startswith("2026-W"))

    def test_a_complete_index_reads_as_all_present(self):
        rows = runner.build_items("weekly_summary", ctx(pages=index()))[0]["rows_table"]
        self.assertEqual(rows[-1], ["Documents 1.1.0", 0, "all 10 present"])

    def test_an_unreadable_index_is_reported_never_hidden(self):
        c = runner.Context(FakeJira(), RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: (_ for _ in ()).throw(RuntimeError("down https://x.example.test/?sig=SECRET")))
        item = runner.build_items("weekly_summary", c)[0]
        self.assertIn(["Release documents", "?", "could not be read today"], item["rows_table"])
        self.assertEqual(len(c.problems), 1)
        self.assertNotIn("SECRET", c.problems[0])

    def test_a_job_that_is_not_built_is_an_error(self):
        with self.assertRaises(ValueError):
            runner.build_items("release_plan", ctx())

    def test_no_active_sprint_gives_no_items(self):
        j = FakeJira()
        j.sprints = lambda board, state: []
        self.assertEqual(runner.build_items("daily_scrum_updates", ctx(j)), [])
        self.assertEqual(runner.build_items("sprint_planning_compliance", ctx(j)), [])


class PreviewTest(unittest.TestCase):
    def test_a_preview_ignores_the_ladder_and_the_state_and_adds_the_escalation(self):
        items = runner.build_items("overdue_release", ctx())
        state = {"overdue_release:1.0.0": {"first": "2026-12-01", "posts": [{"stage": 0, "channel": "release", "date": TODAY.isoformat()}]}}
        self.assertEqual(ts.plan_posts(items, RULES, state, TODAY), [])                      # normally nothing is due again today
        posts = ts.plan_posts(items, RULES, {}, TODAY, force=True)
        self.assertEqual(sorted(p.channel for p in posts), ["escalation", "release"])
        self.assertTrue(all("(preview" in p.title for p in posts))

    def test_column_widths_reach_the_card(self):
        post = ts.plan_posts(runner.build_items("sprint_planning_compliance", ctx()), RULES, {}, TODAY, force=True)[0]
        self.assertEqual(post.widths, [2, 4, 5])
        table = post.card["attachments"][0]["content"]["body"][-1]
        self.assertEqual([c["width"] for c in table["columns"]], [2, 4, 5])

    def test_a_single_card_item_keeps_its_own_table(self):
        post = ts.plan_posts(runner.build_items("daily_scrum_updates", ctx()), RULES, {}, TODAY, force=True)[0]
        self.assertEqual(len(post.rows), 3)
        self.assertIn("Items", ts.readable(post))


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(ts, "STATE_FILE", t / "s.json"),
                      mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test"))]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, jira, **kw):
        args = types.SimpleNamespace(team="tm", board=1, project="AB", jobs=kw.get("jobs", "daily_scrum_updates,sprint_planning_compliance,sprint_closure_watch,overdue_release,weekly_summary,data_quality"), date="2026-12-08", preview=kw.get("preview", False), apply=kw.get("apply", False))
        boom = mock.Mock(side_effect=AssertionError("network call"))
        buf, code = io.StringIO(), 0
        pages = kw.get("pages", index())
        loader = mock.Mock(side_effect=pages) if isinstance(pages, Exception) else mock.Mock(return_value=pages)
        with mock.patch.object(cli, "JiraClient", return_value=jira), mock.patch.object(requests, "post", boom), \
                mock.patch.object(runner, "load_doc_pages", loader), mock.patch.dict("os.environ", {}, clear=True), redirect_stdout(buf):
            try:
                cli.run_runner(args)
            except SystemExit as e:
                code = e.code
        return buf.getvalue(), code, boom

    def test_dry_run_shows_the_real_messages_and_posts_nothing(self):
        out, code, boom = self.run_cmd(FakeJira(), preview=True)
        self.assertEqual(code, 0)
        self.assertIn("What the messages say:", out)
        self.assertIn("1.0.0 | 2026-11-01 | 37 | fail", out)
        self.assertIn("Dry run: nothing was posted", out)
        self.assertNotIn(NAME, out)
        boom.assert_not_called()

    def test_a_failing_job_is_reported_and_alerted_and_does_not_stop_the_others(self):
        out, code, boom = self.run_cmd(FakeJira(fail_versions=True), preview=True)
        self.assertEqual(code, 1)
        self.assertIn("overdue_release failed", out)
        self.assertIn("escalation alert: 2 job(s) failed: overdue_release, weekly_summary", out)   # both read the versions
        self.assertNotIn("SECRET", out)                                # an address in an error never reaches the report
        self.assertNotIn("secret.example.test", out)
        self.assertIn("<address>", out)
        self.assertIn("Daily Scrum Updates", out)                     # the other jobs still produced their messages
        boom.assert_not_called()

    def test_the_weekly_message_shows_the_document_summary(self):
        out, code, _ = self.run_cmd(FakeJira(), jobs="weekly_summary", preview=True, pages=index(skip=("User Manual",)))
        self.assertEqual(code, 0)
        self.assertIn("Documents 1.1.0 | 1 | missing: User Manual", out)

    def test_an_unreadable_index_alerts_but_the_summary_still_goes_out(self):
        out, code, _ = self.run_cmd(FakeJira(), jobs="weekly_summary", preview=True, pages=RuntimeError("down"))
        self.assertIn("could not be read today", out)
        self.assertIn("escalation alert", out)
        self.assertIn("Weekly compliance summary", out)

    def test_skipped_jobs_are_named(self):
        out, _, _ = self.run_cmd(FakeJira(), jobs="prd_to_story,weekly_summary", preview=True)
        self.assertIn("Not built yet, skipped: prd_to_story", out)

    def test_apply_without_the_webhook_variables_posts_nothing_and_fails(self):
        out, code, boom = self.run_cmd(FakeJira(), apply=True, preview=True)
        self.assertEqual(code, 1)
        self.assertIn("is not set", out)
        boom.assert_not_called()


class SafeErrorTest(unittest.TestCase):
    def test_addresses_and_secret_values_are_removed(self):
        e = RuntimeError("failed https://x.example.test/a?sig=ABC123&api=1 then token=XYZ789 and password=hunter2")
        out = runner.safe_error(e)
        for secret in ("ABC123", "XYZ789", "hunter2", "x.example.test"):
            self.assertNotIn(secret, out)
        self.assertIn("RuntimeError", out)

    def test_long_messages_are_cut(self):
        self.assertLessEqual(len(runner.safe_error(RuntimeError("x" * 1000))), 160)


class AlertTest(unittest.TestCase):
    def test_the_alert_names_jobs_only_and_goes_to_escalation(self):
        p = ts.alert_post(RULES, ["overdue_release"], TODAY)
        self.assertEqual(p.channel, "escalation")
        self.assertIn("overdue_release", p.text)
        self.assertNotIn("http", p.text)


if __name__ == "__main__":
    unittest.main()
