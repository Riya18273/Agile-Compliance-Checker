"""Confluence page builders and the writer: escaping, bundles, dry run makes no network call, the allow list, no overwrite,
the private-space call and no credential in any message. A fake HTTP layer is used: nothing touches the network."""
import copy
import io
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import requests

from agent import audit, cli, confluence_pages as cp, confluence_writer as cw
from agent.rules import DEFAULTS

SECRET = "tok-SECRET-123"


class Resp:
    def __init__(self, data=None, status=200):
        self.data, self.status_code = data or {}, status

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            e = requests.HTTPError("boom")
            e.response = self
            raise e


class FakeHttp:
    """Records every call. `pages` holds titles that already exist, `attachments` the file names that already exist."""
    def __init__(self, pages=(), attachments=(), spaces=(), fail=False):
        self.calls, self.pages, self.attachments, self.spaces, self.fail = [], dict(pages), set(attachments), set(spaces), fail

    def get(self, url, **kw):
        self.calls.append(("get", url, kw))
        if self.fail:
            return Resp(status=500)
        if "/rest/api/space/" in url:
            return Resp(status=200 if url.rsplit("/", 1)[1] in self.spaces else 404)
        if url.endswith("/child/attachment"):
            return Resp({"results": [{"id": "a"}] if kw["params"]["filename"] in self.attachments else []})
        title = kw["params"]["title"]
        return Resp({"results": [{"id": self.pages[title]}] if title in self.pages else []})

    def post(self, url, **kw):
        self.calls.append(("post", url, kw))
        if self.fail:
            return Resp(status=403)
        return Resp({"id": "900"})

    def posts(self):
        return [c for c in self.calls if c[0] == "post"]


def make_bundle(tmp, with_tables=True):
    pages = [{"title": "Overdue releases", "html": cp.table_page("Overdue", ["Version", "Days"], [["1.0", 5]]), "parent": None,
              "tables": [{"name": "overdue", "columns": ["Version", "Days"], "rows": [["1.0", 5]]}] if with_tables else []},
             {"title": "Child page", "html": "<p>x</p>", "parent": "Overdue releases"}]
    cp.build_bundle(Path(tmp), {"key": "CTEST", "name": "Compliance test"}, pages)
    return cw.load_bundle(Path(tmp))


class BuilderTest(unittest.TestCase):
    def test_html_is_escaped(self):
        html = cp.table_html(["<b>"], [["<script>alert(1)</script>", None]])
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_story_list_is_epic_wise_with_totals(self):
        html = cp.story_list_page([{"key": "E-1", "title": "Pay", "stories": [{"key": "S-1", "title": "A", "points": 3, "status": "Open"},
                                                                             {"key": "S-2", "title": "B", "points": 5}]}])
        self.assertIn("E-1 Pay", html)
        self.assertIn("2 stories, 8 points", html)

    def test_jira_keys_become_links_only_when_safe(self):
        base = "https://x.test"
        self.assertEqual(cp.jira_url(base + "/", "ABC-12"), "https://x.test/browse/ABC-12")
        for bad_base, key in (("", "ABC-1"), ("http://x.test", "ABC-1"), ("javascript:alert(1)", "ABC-1"), (base, "ABC-1\"><script>"), (base, "abc-1"), (base, None)):
            self.assertEqual(cp.jira_url(bad_base, key), "", (bad_base, key))
        html = cp.story_list_page([{"key": "EP-1", "title": "Pay", "stories": [{"key": "ST-2", "title": "<i>A</i>", "points": 3}]}], jira_base=base)
        self.assertIn('<a href="https://x.test/browse/ST-2">ST-2</a>', html)
        self.assertIn('<a href="https://x.test/browse/EP-1">EP-1</a>', html)
        self.assertIn("&lt;i&gt;A&lt;/i&gt;", html)           # titles stay escaped
        plain = cp.story_list_page([{"key": "ST-2", "title": "A", "stories": []}])
        self.assertNotIn("<a ", plain)                          # no base, no link

    def test_release_plan_page_sections(self):
        html = cp.release_plan_page({"name": "R2027-Q1", "start": "2027-01-01", "end": "2027-03-31",
                                     "capacity": {"velocity": 13, "sprints": 6, "per_sprint_product": 9, "release_product": 54},
                                     "sprints": [{"start": "a", "end": "b", "points": 9}], "excluded": {"no capacity left": 3}})
        for word in ("R2027-Q1", "Capacity", "Sprints", "Left out", "proposal"):
            self.assertIn(word, html)

    def test_bundle_has_manifest_csv_and_excel(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as t:
            b = make_bundle(t)
            self.assertEqual(b["pages"][0]["attachments"], ["overdue.csv", "overdue.xlsx"])
            self.assertTrue((Path(t) / "overdue.csv").read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(load_workbook(Path(t) / "overdue.xlsx").active["A2"].value, "1.0")

    def test_missing_bundle_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as t:
            make_bundle(t)
            (Path(t) / "overdue.csv").unlink()
            with self.assertRaises(cw.PublishError):
                cw.load_bundle(Path(t))


class WriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bundle = make_bundle(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_is_pure_and_lists_everything(self):
        acts = cw.plan(self.bundle, "CTEST", create_space=True)
        self.assertEqual([a.kind for a in acts], ["space", "page", "attachment", "attachment", "page"])
        self.assertTrue(all(a.status == "planned" for a in acts))
        self.assertEqual([a.kind for a in cw.plan(self.bundle, "CTEST")][0], "page")

    def test_allow_list(self):
        for allowed in ([], ["OTHER"]):
            with self.assertRaises(cw.PublishError):
                cw.check_allowed("CTEST", allowed)
        cw.check_allowed("CTEST", ["CTEST"])

    def test_publish_creates_pages_then_attachments_in_order(self):
        http = FakeHttp()
        acts = cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http).publish(self.bundle, "CTEST", ["CTEST"])
        self.assertEqual([a.status for a in acts], ["created"] * 4)
        urls = [c[1] for c in http.posts()]
        self.assertEqual([u.split("/wiki")[1] for u in urls], ["/rest/api/content", "/rest/api/content/900/child/attachment",
                                                              "/rest/api/content/900/child/attachment", "/rest/api/content"])
        self.assertEqual(http.posts()[1][2]["headers"], {"X-Atlassian-Token": "no-check"})
        self.assertEqual(http.posts()[3][2]["json"]["ancestors"], [{"id": "900"}])   # the child sits under its parent

    def test_existing_page_and_attachment_are_left_alone(self):
        http = FakeHttp(pages={"Overdue releases": "55", "Child page": "56"}, attachments={"overdue.csv", "overdue.xlsx"})
        acts = cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http).publish(self.bundle, "CTEST", ["CTEST"])
        self.assertEqual([a.status for a in acts], ["exists"] * 4)
        self.assertEqual(http.posts(), [])

    def test_space_is_created_private_and_only_when_missing(self):
        http = FakeHttp()
        cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http).publish(self.bundle, "CTEST", ["CTEST"], create_space=True)
        self.assertTrue(http.posts()[0][1].endswith("/rest/api/space/_private"))
        http2 = FakeHttp(spaces={"CTEST"})
        acts = cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http2).publish(self.bundle, "CTEST", ["CTEST"], create_space=True)
        self.assertEqual(acts[0].status, "exists")
        self.assertFalse([c for c in http2.posts() if c[1].endswith("_private")])

    def test_disallowed_space_makes_no_call(self):
        http = FakeHttp()
        with self.assertRaises(cw.PublishError):
            cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http).publish(self.bundle, "M5R", ["CTEST"])
        self.assertEqual(http.calls, [])

    def test_errors_never_contain_the_token(self):
        http = FakeHttp(fail=True)
        with self.assertRaises(cw.PublishError) as ctx:
            cw.ConfluenceWriter("https://x.test/wiki", "a@example.test", SECRET, http).publish(self.bundle, "CTEST", ["CTEST"])
        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertIn("500", str(ctx.exception))

    def test_missing_write_token(self):
        with mock.patch.dict("os.environ", {"CONFLUENCE_BASE_URL": "https://x.test/wiki", "CONFLUENCE_EMAIL": "a@example.test"}, clear=True):
            with self.assertRaises(cw.PublishError) as ctx:
                cw.ConfluenceWriter.from_env()
        self.assertIn(cw.TOKEN_ENV, str(ctx.exception))


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.bundle_dir = t / "bundle"
        make_bundle(self.bundle_dir)
        self.stack = [mock.patch.object(cli, "REPORTS", t / "reports"), mock.patch.object(audit, "RUNS_DIR", t / "runs")]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, space="CTEST", allowed=("CTEST",), apply=False, create_space=False):
        rules = copy.deepcopy(DEFAULTS)
        rules["confluence_writes"] = {"space": "CTEST", "allowed_spaces": list(allowed)}
        buf, code = io.StringIO(), 0
        boom = mock.Mock(side_effect=AssertionError("network call in a dry run"))
        args = types.SimpleNamespace(team="tm", bundle=str(self.bundle_dir), space=space, create_space=create_space, apply=apply)
        with mock.patch.object(cli, "load_rules", return_value=(rules, "v1", "test")), mock.patch.object(requests, "get", boom), \
                mock.patch.object(requests, "post", boom), redirect_stdout(buf):
            try:
                cli.run_confluence_publish(args)
            except SystemExit as e:
                code = e.code
        return buf.getvalue(), code, boom

    def test_dry_run_lists_actions_and_makes_no_network_call(self):
        out, code, boom = self.run_cmd(create_space=True)
        self.assertEqual(code, 0)
        self.assertIn("Dry run: nothing was written", out)
        self.assertIn("[planned] space: CTEST", out)
        self.assertIn("[planned] attachment: overdue.xlsx", out)
        boom.assert_not_called()

    def test_space_outside_the_allow_list_is_refused_even_in_a_dry_run(self):
        out, code, _ = self.run_cmd(space="M5R")
        self.assertEqual(code, 1)
        self.assertIn("not on the write allow list", out)

    def test_empty_allow_list_is_refused(self):
        out, code, _ = self.run_cmd(allowed=())
        self.assertEqual(code, 1)
        self.assertIn("No space is allowed", out)

    def test_apply_without_a_write_token_stops_before_any_call(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            out, code, boom = self.run_cmd(apply=True)
        self.assertEqual(code, 1)
        self.assertIn(cw.TOKEN_ENV, out)
        boom.assert_not_called()

    def test_a_run_writes_an_audit_record(self):
        self.run_cmd()
        self.assertTrue(list((Path(self.tmp.name) / "runs").glob("*confluence-publish*.json")))


if __name__ == "__main__":
    unittest.main()
