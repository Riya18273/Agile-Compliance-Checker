"""The Release Plan job: readiness from the Definition of Ready, the plan and the what-if view, the page and its files, the one notice, and the failure paths.
A fake Jira backlog and a fake Confluence are used: nothing touches the network."""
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

from agent import audit, checks, cli, confluence_pages as cp, confluence_writer as cw, plan_job, runner, teams_sender as ts
from agent.jira import Issue, Sprint, Version
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
RULES["confluence_writes"].update({"space": "TCOM", "allowed_spaces": ["TCOM"], "refresh_pages": ["Overdue releases", "Release plan *"]})
RULES["release_planning"]["enabler_capacity_pct"] = 15
TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 12, 0)
GOOD = "As a customer I want to pay by card so that I can finish checkout quickly."
AC = "Given a" + chr(10) + "Given b"


def issue(key, points=3, ready=True, links=(), cat="new"):
    return Issue(key=key, summary=f"Title of {key}", type="Story", status="To Do", status_category=cat, points=points, assignee="A" if ready else None,
                 description=GOOD if ready else "", ac_text=AC if ready else "", updated=NOW, status_changed=NOW, flagged=False, labels=[], epic="E-1",
                 links=list(links), fix_versions=["1.0"] if ready else [], components=["web"] if ready else [], subtask_types=["SDT", "TCC", "TCE"] if ready else [])


class FakeJira:
    def __init__(self, backlog=None, done_points=13):
        self.backlog = backlog if backlog is not None else [issue(f"AB-{i}", ready=(i <= 4)) for i in range(1, 11)]
        self.done_points = done_points
        self.jql = None

    def sprints(self, board, state):
        if state == "closed":
            return [Sprint(i, f"S{i}", "closed", "", datetime(2026, 9, 1), datetime(2026, 9, 14), datetime(2026, 9, 14)) for i in (1, 2, 3)]
        return []

    def sprint_issues(self, sprint_id, cfg):
        return [issue(f"DONE-{sprint_id}", points=self.done_points, cat="done")]

    def backlog_issues(self, board, cfg, jql, limit=300):
        self.jql = jql
        return self.backlog[:limit]

    def versions(self, project):
        return []


def ctx(jira=None):
    return runner.Context(jira or FakeJira(), RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: [])


class PlanTest(unittest.TestCase):
    def test_only_ready_stories_are_in_scope_and_the_rest_are_candidates(self):
        info = plan_job.build_plan(ctx())
        self.assertEqual(info["plan"]["name"], "R2027-Q1")
        self.assertEqual([s.id for s in info["plan"]["selected"]], ["AB-1", "AB-2", "AB-3", "AB-4"])
        self.assertEqual((info["stories"], info["ready"]), (10, 4))
        fits = {s.id for s in info["candidates"]}
        self.assertTrue(fits and fits <= {f"AB-{i}" for i in range(5, 11)})          # not ready now, would fit once they are
        row = next(r for r in plan_job.candidate_rows(info) if r[0] == "AB-5")
        self.assertIn("Description", row[3])
        self.assertIn("Acceptance criteria (at least 2)", row[3])
        self.assertEqual(len(row[3].split("; ")), 3)                                 # at most three reasons are shown

    def test_the_backlog_query_reads_estimated_open_stories_by_the_configured_points_field(self):
        j = FakeJira()
        plan_job.build_plan(ctx(j))
        self.assertIn("cf[10016] > 0", j.jql)
        self.assertIn("statusCategory != Done", j.jql)

    def test_capacity_follows_the_real_velocity(self):
        info = plan_job.build_plan(ctx(FakeJira(done_points=20)))
        self.assertEqual(info["plan"]["capacity"]["velocity"], 20)
        self.assertEqual(info["plan"]["capacity"]["sprints"], 6)

    def test_no_velocity_is_an_error_never_a_guess(self):
        j = FakeJira()
        j.sprints = lambda board, state: []
        with self.assertRaises(ValueError):
            plan_job.build_plan(ctx(j))

    def test_an_unfinished_blocker_orders_the_stories_and_a_done_blocker_is_ignored(self):
        backlog = [issue("AB-1"), issue("AB-2", links=[{"type": "Blocks", "direction": "inward", "phrase": "is blocked by", "key": "AB-1", "status_category": "new"}]),
                   issue("AB-3", links=[{"type": "Blocks", "direction": "inward", "phrase": "is blocked by", "key": "AB-0", "status_category": "done"}])]
        stories, _ = plan_job.backlog_stories(ctx(FakeJira(backlog)))
        self.assertEqual({s.id: s.depends_on for s in stories}, {"AB-1": [], "AB-2": ["AB-1"], "AB-3": []})

    def test_a_story_without_points_is_not_planned(self):
        info = plan_job.build_plan(ctx(FakeJira([issue("AB-1", points=None), issue("AB-2")])))
        self.assertEqual([s.id for s in info["plan"]["selected"]], ["AB-2"])

    def test_when_nothing_is_ready_the_plan_says_so(self):
        info = plan_job.build_plan(ctx(FakeJira([issue(f"AB-{i}", ready=False) for i in range(1, 4)])))
        self.assertEqual(info["plan"]["selected"], [])
        self.assertIn("No story is ready yet, so nothing is in scope.", plan_job.summary(info))
        self.assertIn("proposal", plan_job.summary(info))


class VelocityCountingTest(unittest.TestCase):
    def test_a_carried_item_is_counted_once_in_the_newest_sprint(self):
        carried = issue("C-1", points=8, cat="done")
        history = checks.velocity_history([[carried, issue("A-1", points=3, cat="done")], [carried, issue("B-1", points=5, cat="done")], [carried, issue("D-1", points=2, cat="done")]])
        self.assertEqual(history, [3, 5, 10])                    # the 8 points are credited to the newest sprint only

    def test_unfinished_items_and_missing_points_count_for_nothing(self):
        self.assertEqual(checks.velocity_history([[issue("A-1", points=5, cat="new"), issue("A-2", points=None, cat="done")]]), [0])
        self.assertEqual(checks.velocity_history([]), [])

    def test_the_context_velocity_does_not_inflate_with_carry_over(self):
        j = FakeJira()
        j.sprint_issues = lambda sprint_id, cfg: [issue("C-1", points=9, cat="done"), issue(f"D-{sprint_id}", points=3, cat="done")]
        c = ctx(j)
        self.assertEqual(c.velocity, (3 + 3 + 12) / 3)          # not (12 + 12 + 12) / 3


class PageAndNoticeTest(unittest.TestCase):
    def info(self):
        return plan_job.build_plan(ctx())

    def test_the_notice_is_one_table_of_sprints_with_the_summary_and_a_stories_button(self):
        with mock.patch.dict("os.environ", {"JIRA_BASE_URL": "https://j.example.test"}, clear=True):
            item = plan_job.notice_item(self.info())
        self.assertEqual((item["job"], item["key"]), ("release_plan", "R2027-Q1"))
        self.assertEqual(item["columns"], ["Sprint", "From", "To", "Planned", "Capacity"])
        self.assertEqual(len(item["rows_table"]), 6)
        self.assertEqual(item["rows_table"][0][3:], [item["rows_table"][0][3], 9])          # planned points, then the capacity per sprint
        self.assertEqual(item["title"], "Release plan R2027-Q1, proposal")
        self.assertIn("4 stories", item["text"])
        titles = [a["title"] for a in item["actions"]]
        self.assertEqual(titles[0], "Open the 4 stories in the plan in Jira")
        self.assertTrue(titles[1].startswith("Open the ") and titles[1].endswith("stories that would fit once ready in Jira"))

    def test_the_notice_goes_to_release_once_per_plan(self):
        item = plan_job.notice_item(self.info())
        posts = ts.plan_posts([item], RULES, {}, TODAY)
        self.assertEqual([p.channel for p in posts], ["release"])
        state = {"release_plan:R2027-Q1": {"first": "2026-12-08", "posts": [{"stage": 0, "channel": "release", "date": "2026-12-08"}]}}
        self.assertEqual(ts.plan_posts([item], RULES, state, date(2026, 12, 15)), [])

    def test_the_page_names_scope_candidates_capacity_and_that_it_is_a_proposal(self):
        with mock.patch.dict("os.environ", {"JIRA_BASE_URL": "https://j.example.test"}, clear=True):
            html = plan_job.page_html(self.info(), NOW)
        for word in ("Release plan R2027-Q1", "In scope (4 stories", "Would fit once ready", "Capacity", "Sprints", "Left out", "proposal", "Updated automatically on 08 Dec 2026 12:00",
                     '<a href="https://j.example.test/browse/AB-1">AB-1</a>'):
            self.assertIn(word, html)

    def test_page_titles_and_stories_are_escaped(self):
        backlog = [issue("AB-1")]
        backlog[0].summary = "<script>alert(1)</script>"
        with mock.patch.dict("os.environ", {}, clear=True):
            html = plan_job.page_html(plan_job.build_plan(ctx(FakeJira(backlog))), NOW)
        self.assertNotIn("<script>", html)


class FakeConfluence:
    def __init__(self, pages=None, fail=False):
        self.pages, self.fail, self.calls = dict(pages or {}), fail, []

    def get(self, url, **kw):
        self.calls.append(("get", url))
        if url.endswith("/child/attachment"):
            return types.SimpleNamespace(json=lambda: {"results": []}, raise_for_status=lambda: None)
        title = kw["params"]["title"]
        res = [{"id": self.pages[title][0], "version": {"number": self.pages[title][1]}}] if title in self.pages else []
        return types.SimpleNamespace(json=lambda: {"results": res}, raise_for_status=lambda: None)

    def _post_like(self, verb, url, **kw):
        self.calls.append((verb, url))
        if self.fail:
            e = requests.HTTPError("x")
            e.response = types.SimpleNamespace(status_code=403, text="no")
            raise e
        return types.SimpleNamespace(json=lambda: {"id": "777"}, raise_for_status=lambda: None)

    def post(self, url, **kw):
        return self._post_like("post", url, **kw)

    def put(self, url, **kw):
        return self._post_like("put", url, **kw)


def writer(http):
    return cw.ConfluenceWriter("https://wiki.example.test/wiki", "a@example.test", "tok", http)


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.info = plan_job.build_plan(ctx())
        self.env = mock.patch.dict("os.environ", {"CONFLUENCE_BASE_URL": "https://wiki.example.test/wiki"}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def publish(self, http, **kw):
        return plan_job.publish_plan_page(RULES, self.info, NOW, kw.get("apply", True), kw.get("preview", False), self.t / "bundle", writer=writer(http), state_path=self.t / "plan.json")

    def test_the_first_real_run_creates_the_page_and_its_files_and_remembers_it(self):
        http = FakeConfluence()
        lines, ok, problem, url = self.publish(http)
        self.assertTrue(ok)
        self.assertEqual(url, "https://wiki.example.test/wiki/spaces/TCOM/pages/777")
        self.assertEqual(sum(1 for l in lines if l.startswith("[created]")), 3)          # the page and two attachments
        self.assertEqual(json.loads((self.t / "plan.json").read_text())["R2027-Q1"]["page_id"], "777")

    def test_an_unchanged_plan_is_not_written_again(self):
        self.publish(FakeConfluence())
        http = FakeConfluence()
        lines, ok, _, url = self.publish(http)
        self.assertTrue(ok)
        self.assertIn("unchanged", lines[0])
        self.assertEqual(http.calls, [])
        self.assertTrue(url.endswith("/pages/777"))

    def test_a_changed_plan_updates_the_same_page_as_a_new_version(self):
        self.publish(FakeConfluence())
        self.info = plan_job.build_plan(ctx(FakeJira([issue(f"AB-{i}") for i in range(1, 4)])))
        http = FakeConfluence(pages={"Release plan R2027-Q1": ("777", 1)})
        lines, ok, _, _ = self.publish(http)
        self.assertTrue(ok)
        self.assertTrue(any(c[0] == "put" for c in http.calls))
        self.assertTrue(lines[0].startswith("[updated] page"))

    def test_a_dry_run_and_a_preview_write_nothing(self):
        http = FakeConfluence()
        lines, ok, _, _ = self.publish(http, apply=False)
        self.assertTrue(ok)
        self.assertTrue(any("dry run" in l for l in lines))
        lines, ok, _, _ = self.publish(http, apply=True, preview=True)
        self.assertIn("skipped in a preview", lines[0])
        self.assertEqual(http.calls, [])
        self.assertFalse((self.t / "plan.json").exists())

    def test_a_failure_is_reported_and_leaves_no_false_record(self):
        lines, ok, problem, _ = self.publish(FakeConfluence(fail=True))
        self.assertFalse(ok)
        self.assertIn("plan page not updated", problem)
        self.assertFalse((self.t / "plan.json").exists())

    def test_a_plan_page_title_must_be_on_the_refresh_list(self):
        rules = copy.deepcopy(RULES)
        rules["confluence_writes"]["refresh_pages"] = ["Overdue releases"]
        _, ok, problem, _ = plan_job.publish_plan_page(rules, self.info, NOW, True, False, self.t / "b", writer=writer(FakeConfluence()), state_path=self.t / "p.json")
        self.assertFalse(ok)
        self.assertIn("Not on confluence_writes.refresh_pages", problem)

    def test_the_wildcard_matches_only_the_prefix(self):
        http = FakeConfluence()
        b = {"_dir": str(self.t), "pages": [{"title": "Release planning notes", "file": "x.html", "attachments": []}]}
        (self.t / "x.html").write_text("<p>x</p>")
        with self.assertRaises(cw.PublishError):
            writer(http).refresh(b, "TCOM", ["TCOM"], ["Release plan *"])           # 'Release planning notes' does not start with 'Release plan ' (with a space)
        self.assertEqual(http.calls, [])


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(ts, "STATE_FILE", t / "s.json"),
                      mock.patch.object(plan_job, "STATE_FILE", t / "plan.json"), mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test")),
                      mock.patch.object(cli, "JiraClient", return_value=FakeJira())]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, apply=False, preview=False, env=None):
        args = types.SimpleNamespace(team="tm", board=1, project="AB", jobs="release_plan", date="2026-12-08", preview=preview, apply=apply)
        boom = mock.Mock(side_effect=AssertionError("network call"))
        buf, code = io.StringIO(), 0
        with mock.patch.dict("os.environ", env or {}, clear=True), mock.patch.object(requests, "post", boom), mock.patch.object(requests, "get", boom), \
                mock.patch.object(requests, "put", boom), mock.patch.object(ts, "send_posts"), redirect_stdout(buf):
            try:
                cli.run_runner(args)
            except SystemExit as e:
                code = e.code
        return buf.getvalue(), code

    def test_a_dry_run_shows_the_notice_and_the_planned_page_and_posts_nothing(self):
        out, code = self.run_cmd()
        self.assertEqual(code, 0)
        self.assertIn("release channel", out)
        self.assertIn("Release plan R2027-Q1, proposal", out)
        self.assertIn("[planned] page: Release plan R2027-Q1", out)
        self.assertIn("This plan is a proposal: the team decides.", out)

    def test_a_failing_page_update_alerts_and_the_notice_says_so(self):
        out, code = self.run_cmd(apply=True, env={"TEAMS_WEBHOOK_RELEASE": "https://h.example.test/r", "TEAMS_WEBHOOK_ESCALATION": "https://h.example.test/e"})
        self.assertIn("plan page not updated", out)
        self.assertIn("The plan page could not be updated today.", out)
        self.assertIn("escalation alert", out)

    def test_the_job_is_supported_and_prd_to_story_is_the_one_left(self):
        self.assertIn("release_plan", runner.SUPPORTED)
        self.assertEqual(runner.NOT_BUILT, ["prd_to_story"])


if __name__ == "__main__":
    unittest.main()
