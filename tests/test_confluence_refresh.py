"""The Confluence snapshot refresh: only listed pages are updated, as a new version; attachments are replaced; a failure drops the download link
instead of leaving a stale one; a dry run and a preview write nothing. A fake HTTP layer is used: nothing touches the network."""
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

from agent import audit, cli, confluence_pages as cp, confluence_writer as cw, runner, teams_sender as ts
from agent.jira import Sprint, Version
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
NOW = datetime(2026, 12, 8, 12, 0)
TODAY = NOW.date()
SECRET = "write-token-SECRET"


class Resp:
    def __init__(self, data=None, status=200):
        self.data, self.status_code = data or {}, status
        self.text = json.dumps(self.data)

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            e = requests.HTTPError("boom")
            e.response = self
            raise e


class FakeConfluence:
    """Pages by title with a version number; attachments by file name. Records every call."""
    def __init__(self, pages=None, attachments=None, fail_put=False):
        self.pages = dict(pages or {})                  # title -> (id, version)
        self.attachments = dict(attachments or {})      # file name -> attachment id
        self.calls, self.fail_put = [], fail_put

    def get(self, url, **kw):
        self.calls.append(("get", url, kw))
        if url.endswith("/child/attachment"):
            name = kw["params"]["filename"]
            return Resp({"results": [{"id": self.attachments[name]}] if name in self.attachments else []})
        title = kw["params"]["title"]
        if title in self.pages:
            pid, ver = self.pages[title]
            return Resp({"results": [{"id": pid, "version": {"number": ver}}]})
        return Resp({"results": []})

    def post(self, url, **kw):
        self.calls.append(("post", url, kw))
        return Resp({"id": "900"})

    def put(self, url, **kw):
        self.calls.append(("put", url, kw))
        return Resp(status=409) if self.fail_put else Resp({})

    def verbs(self, verb):
        return [c for c in self.calls if c[0] == verb]


def bundle(tmp, title="Overdue releases"):
    cp.build_bundle(Path(tmp), {"key": "", "name": ""}, [{"title": title, "html": "<p>x</p>", "parent": None,
                                                           "tables": [{"name": "overdue_releases", "columns": ["V"], "rows": [["1.0.0"]]}]}])
    return cw.load_bundle(Path(tmp))


def writer(http):
    return cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http)


class WriterRefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.b = bundle(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_existing_page_gets_a_new_version_and_its_files_are_replaced(self):
        http = FakeConfluence(pages={"Overdue releases": ("55", 3)}, attachments={"overdue_releases.csv": "att1", "overdue_releases.xlsx": "att2"})
        acts = writer(http).refresh(self.b, "TCOM", ["TCOM"], ["Overdue releases"])
        self.assertEqual([a.status for a in acts], ["updated"] * 3)
        put = http.verbs("put")[0]
        self.assertTrue(put[1].endswith("/rest/api/content/55"))
        self.assertEqual(put[2]["json"]["version"]["number"], 4)                    # the next version: the old one stays in the page history
        self.assertIn("Automatic refresh", put[2]["json"]["version"]["message"])
        replaced = [c[1].split("/wiki")[1] for c in http.verbs("post")]
        self.assertEqual(replaced, ["/rest/api/content/55/child/attachment/att1/data", "/rest/api/content/55/child/attachment/att2/data"])
        self.assertEqual(http.verbs("post")[0][2]["headers"], {"X-Atlassian-Token": "no-check"})

    def test_missing_page_and_files_are_created(self):
        http = FakeConfluence()
        acts = writer(http).refresh(self.b, "TCOM", ["TCOM"], ["Overdue releases"])
        self.assertEqual([a.status for a in acts], ["created"] * 3)
        self.assertEqual(http.verbs("put"), [])

    def test_a_page_that_is_not_on_the_list_is_never_touched(self):
        http = FakeConfluence(pages={"Overdue releases": ("55", 3)})
        with self.assertRaises(cw.PublishError) as ctx:
            writer(http).refresh(self.b, "TCOM", ["TCOM"], ["Some other page"])
        self.assertIn("Overdue releases", str(ctx.exception))
        self.assertEqual(http.calls, [])
        with self.assertRaises(cw.PublishError):
            writer(http).refresh(self.b, "TCOM", ["TCOM"], [])
        self.assertEqual(http.calls, [])

    def test_a_space_outside_the_allow_list_is_refused_before_any_call(self):
        http = FakeConfluence()
        with self.assertRaises(cw.PublishError):
            writer(http).refresh(self.b, "M5R", ["TCOM"], ["Overdue releases"])
        self.assertEqual(http.calls, [])

    def test_a_conflict_is_an_error_without_the_token(self):
        http = FakeConfluence(pages={"Overdue releases": ("55", 3)}, fail_put=True)
        with self.assertRaises(cw.PublishError) as ctx:
            writer(http).refresh(self.b, "TCOM", ["TCOM"], ["Overdue releases"])
        self.assertIn("409", str(ctx.exception))
        self.assertNotIn(SECRET, str(ctx.exception))


class SnapshotTest(unittest.TestCase):
    ITEMS = [{"job": "overdue_release", "key": "1.0.0", "row": ["[1.0.0](https://j.example.test/projects/AB/versions/10)", "2026-11-01", 37, "fail"]},
             {"job": "overdue_release", "key": "1.0.1", "row": ["1.0.1", "2026-11-03", 35, "fail"]}]

    def rules(self):
        r = copy.deepcopy(RULES)
        r["confluence_writes"].update({"space": "TCOM", "allowed_spaces": ["TCOM"], "refresh_pages": ["Overdue releases"]})
        return r

    def test_the_bundle_has_the_page_and_plain_csv_and_excel(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as t:
            runner.snapshot_bundle(self.rules(), self.ITEMS, "AB", NOW, t)
            html = (Path(t) / "page_01.html").read_text(encoding="utf-8")
            csv = (Path(t) / "overdue_releases.csv").read_text(encoding="utf-8-sig")
            ws = load_workbook(Path(t) / "overdue_releases.xlsx").active
            self.assertIn("Updated automatically on 08 Dec 2026 12:00", html)
            self.assertIn('<a href="https://j.example.test/projects/AB/versions/10">1.0.0</a>', html)
            self.assertIn("1.0.0,2026-11-01,37,fail,https://j.example.test/projects/AB/versions/10", csv.replace("\r", ""))
            self.assertEqual(ws["A2"].value, "1.0.0")                      # the file has the plain name, not Markdown

    def test_an_empty_list_still_refreshes_the_page_with_a_clear_message(self):
        with tempfile.TemporaryDirectory() as t:
            runner.snapshot_bundle(self.rules(), [], "AB", NOW, t)
            self.assertIn("No release is overdue.", (Path(t) / "page_01.html").read_text(encoding="utf-8"))

    def test_dry_run_and_preview_write_nothing(self):
        http = FakeConfluence()
        with tempfile.TemporaryDirectory() as t:
            lines, ok, problem = runner.refresh_overdue_snapshot(self.rules(), self.ITEMS, "AB", NOW, apply=False, preview=False, out_dir=t, writer=writer(http))
            self.assertTrue(ok)
            self.assertTrue(any("dry run" in l for l in lines))
            lines, ok, _ = runner.refresh_overdue_snapshot(self.rules(), self.ITEMS, "AB", NOW, apply=True, preview=True, out_dir=t, writer=writer(http))
            self.assertTrue(ok)
            self.assertIn("skipped in a preview", lines[0])
        self.assertEqual(http.calls, [])

    def test_apply_refreshes_and_reports_each_step(self):
        http = FakeConfluence(pages={"Overdue releases": ("55", 3)}, attachments={"overdue_releases.csv": "a1", "overdue_releases.xlsx": "a2"})
        with tempfile.TemporaryDirectory() as t:
            lines, ok, _ = runner.refresh_overdue_snapshot(self.rules(), self.ITEMS, "AB", NOW, apply=True, preview=False, out_dir=t, writer=writer(http))
        self.assertTrue(ok)
        self.assertEqual([l.split("]")[0] for l in lines], ["[updated"] * 3)

    def test_a_failure_is_not_ok_and_is_cleaned(self):
        http = FakeConfluence(pages={"Overdue releases": ("55", 3)}, fail_put=True)
        with tempfile.TemporaryDirectory() as t:
            lines, ok, problem = runner.refresh_overdue_snapshot(self.rules(), self.ITEMS, "AB", NOW, apply=True, preview=False, out_dir=t, writer=writer(http))
        self.assertFalse(ok)
        self.assertIn("download page not refreshed", problem)
        self.assertNotIn(SECRET, problem + " ".join(lines))

    def test_nothing_happens_when_refresh_is_not_switched_on(self):
        r = self.rules()
        r["schedule"]["jobs"]["overdue_release"]["download"]["refresh"] = False
        self.assertEqual(runner.refresh_overdue_snapshot(r, self.ITEMS, "AB", NOW, True, False, "unused"), ([], True, ""))

    def test_a_missing_write_token_is_a_clean_failure(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict("os.environ", {"CONFLUENCE_BASE_URL": "https://x.test/wiki", "CONFLUENCE_EMAIL": "a@example.test"}, clear=True):
            lines, ok, problem = runner.refresh_overdue_snapshot(self.rules(), self.ITEMS, "AB", NOW, apply=True, preview=False, out_dir=t)
        self.assertFalse(ok)
        self.assertIn("CONFLUENCE_WRITE_TOKEN", problem)


class FakeJira:
    def sprints(self, board, state):
        return [Sprint(7, "Sprint 7", "active", "", datetime(2026, 11, 12), datetime(2026, 11, 24))] if state == "active" else []

    def sprint_issues(self, sprint_id, cfg):
        return []

    def versions(self, project):
        return [Version("10", "1.0.0", project, False, False, date(2026, 11, 1))]


class RunnerIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.rules = copy.deepcopy(RULES)
        self.rules["confluence_writes"].update({"space": "TCOM", "allowed_spaces": ["TCOM"], "refresh_pages": ["Overdue releases"]})
        self.rules["schedule"]["jobs"]["overdue_release"]["download"]["page_url"] = "https://wiki.example.test/page"
        self.stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(ts, "STATE_FILE", t / "s.json"),
                      mock.patch.object(cli, "load_rules", return_value=(self.rules, "v1", "test")), mock.patch.object(cli, "JiraClient", return_value=FakeJira()),
                      mock.patch.object(runner, "load_doc_pages", return_value=[])]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, apply=False, preview=False, env=None):
        args = types.SimpleNamespace(team="tm", board=1, project="AB", jobs="overdue_release", date="2026-12-08", preview=preview, apply=apply)
        buf, code = io.StringIO(), 0
        boom = mock.Mock(side_effect=AssertionError("network call"))
        with mock.patch.dict("os.environ", env or {}, clear=True), mock.patch.object(requests, "post", boom), mock.patch.object(requests, "get", boom), \
                mock.patch.object(requests, "put", boom), mock.patch.object(ts, "send_posts"), redirect_stdout(buf):
            try:
                cli.run_runner(args)
            except SystemExit as e:
                code = e.code
        return buf.getvalue(), code

    def test_a_dry_run_plans_the_refresh_and_keeps_the_download_button(self):
        out, code = self.run_cmd()
        self.assertEqual(code, 0)
        self.assertIn("dry run: the page and its files are not updated", out)
        self.assertIn("[button] Download CSV or Excel", out)

    def test_a_failed_refresh_drops_the_button_and_alerts(self):
        out, code = self.run_cmd(apply=True, env={"TEAMS_WEBHOOK_RELEASE": "https://h.example.test/r", "TEAMS_WEBHOOK_ESCALATION": "https://h.example.test/e"})
        self.assertEqual(code, 0)
        self.assertIn("escalation alert", out)
        self.assertNotIn("[button] Download CSV or Excel", out)
        self.assertIn("download page not refreshed", out)


if __name__ == "__main__":
    unittest.main()


class UploadContentTypeTests(unittest.TestCase):
    """Confluence answered 415 to a replaced attachment whose upload part had no content type (seen live, 8 Dec 2026)."""

    def test_known_files_get_an_explicit_type(self):
        from agent.confluence_writer import _mime
        self.assertEqual(_mime("a/overdue.csv"), "text/csv")
        self.assertIn("spreadsheetml", _mime("overdue.XLSX"))
        self.assertEqual(_mime("x.bin"), "application/octet-stream")
