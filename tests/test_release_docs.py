"""Release documentation compliance: title matching, present/missing/empty, timeline, state, workbook and the CLI command.
All data is made up and neutral. No network, nothing is sent."""
import copy
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest import mock

try:  # agent.confluence imports bs4, which a bare test environment may not have
    import bs4  # noqa: F401
except ImportError:
    sys.modules["bs4"] = types.SimpleNamespace(BeautifulSoup=object)

from agent import audit, checks, cli, release_docs as rd
from agent.jira import Version
from agent.rules import DEFAULTS

ROOT = "100"
TODAY = date(2026, 12, 9)


def rules(**over):
    r = copy.deepcopy(DEFAULTS)
    r["release_documents"].update({"index_space": "DOCS", "index_root_id": ROOT, "release_name_pattern": r"^\d+\.\d+\.\d+$",
                                   "recipients": {"scrum_master": "sm@example.test", "compliance_officer": "co@example.test",
                                                  "development_lead": "dl@example.test"}})
    r["release_documents"].update(over)
    return r


def ver(name="1.2.0", released_days_ago=3, released=True, archived=False):
    d = date.fromordinal(TODAY.toordinal() - released_days_ago) if released_days_ago is not None else None
    return Version("1", name, "PRJ", released, archived, d)


def tree(release="1.2.0", skip=(), short=(), empty_folders=()):
    """An index with the 10 required items under the root and one child per item for the release."""
    pages, n = [], 200
    req = [("Network Architecture", "page"), ("Functional Architecture", "page"), ("High Level Design Document", "folder"),
           ("Low Level Design Documents", "folder"), ("Epic List", "page"), ("User Story List", "page"),
           ("QA - App Security Reports", "page"), ("Release Notes", "page"), ("User Manual", "page"), ("Knowledge Base", "page")]
    for i, (name, typ) in enumerate(req):
        pages.append(rd.DocPage(str(i + 1), name, typ, ROOT))
    ids = {name: str(i + 1) for i, (name, _) in enumerate(req)}
    for name, typ in req[:-1]:
        if name in skip:
            continue
        n += 1
        if name == "QA - App Security Reports":
            title = f"Product Release {release} (App Sec - Non Compliance Report)"
        else:
            title = f"{release} - {name}"
        child_type = "folder" if typ == "folder" else "page"
        pages.append(rd.DocPage(str(n), title, child_type, ids[name], 2))
        if child_type == "folder" and name not in empty_folders:
            pages.append(rd.DocPage(str(n + 1000), f"{release} - list", "page", str(n), 3))
    pages.append(rd.DocPage("900", "AdminPanel", "folder", ids["Knowledge Base"], 2))
    return pages


LONG = lambda _id: 1000  # noqa: E731


class MatchTest(unittest.TestCase):
    def test_complete_release_has_all_ten(self):
        d = rd.check_release_docs(ver(), tree(), rules(), TODAY, LONG)
        self.assertEqual((len(d.results), len(d.missing)), (10, 0))

    def test_missing_documents_are_named_with_group(self):
        d = rd.check_release_docs(ver(), tree(skip=("Epic List", "Release Notes")), rules(), TODAY, LONG)
        self.assertEqual([r.name for r in d.missing], ["Epic List", "Release Notes"])
        self.assertEqual(d.missing[0].group, "Requirements")
        self.assertEqual(d.missing[0].status, "missing")

    def test_short_page_is_empty_not_missing(self):
        d = rd.check_release_docs(ver(), tree(), rules(), TODAY, lambda pid: 10)
        self.assertTrue(all(r.status == "empty" for r in d.missing if r.type == "page" and r.name != "Knowledge Base"))
        self.assertIn("Found but empty", d.missing[0].evidence)

    def test_folder_without_items_is_empty(self):
        d = rd.check_release_docs(ver(), tree(empty_folders=("Low Level Design Documents",)), rules(), TODAY, LONG)
        self.assertEqual([(r.name, r.status) for r in d.missing], [("Low Level Design Documents", "empty")])

    def test_unreadable_page_counts_as_present_and_says_so(self):
        d = rd.check_release_docs(ver(), tree(), rules(), TODAY)  # chars() returns None
        self.assertEqual(len(d.missing), 0)
        self.assertIn("content length not read", d.results[0].evidence)

    def test_version_prefix_does_not_match_a_longer_version(self):
        d = rd.check_release_docs(ver("1.2.0"), tree("1.2.00"), rules(), TODAY, LONG)
        self.assertEqual(len(d.missing), 9)  # only Knowledge Base, which is not versioned
        d = rd.check_release_docs(ver("1.1"), tree("1.10"), rules(), TODAY, LONG)
        self.assertEqual(len(d.missing), 9)

    def test_title_variants_match(self):
        pages = tree(skip=("User Manual",))
        pages.append(rd.DocPage("777", "1.2.0–  User   Manual", "page", "9", 2))  # en dash, extra spaces
        d = rd.check_release_docs(ver(), pages, rules(), TODAY, LONG)
        self.assertEqual(len(d.missing), 0)
        pages2 = tree(skip=("Release Notes",))
        pages2.append(rd.DocPage("778", "1.2.0- Release Notes", "page", "8", 2))  # no space before the dash
        self.assertEqual(len(rd.check_release_docs(ver(), pages2, rules(), TODAY, LONG).missing), 0)

    def test_missing_required_item_under_the_root_is_reported_for_that_item_only(self):
        pages = [p for p in tree() if p.title != "Epic List"]
        d = rd.check_release_docs(ver(), pages, rules(), TODAY, LONG)
        self.assertEqual([r.name for r in d.missing], ["Epic List"])
        self.assertIn("not found under the index root", d.missing[0].evidence)

    def test_knowledge_base_is_not_versioned(self):
        pages = [p for p in tree() if p.id != "900"]
        d = rd.check_release_docs(ver(), pages, rules(), TODAY, lambda pid: 5 if pid == "10" else 1000)
        self.assertEqual([r.name for r in d.missing], ["Knowledge Base"])

    def test_clock_starts_at_the_release_date(self):
        self.assertEqual(rd.check_release_docs(ver(released_days_ago=9), tree(), rules(), TODAY, LONG).days, 9)


class SelectionTest(unittest.TestCase):
    def test_lookback_pattern_state(self):
        vs = [ver("1.2.0", 3), ver("1.1.0", 90), ver("1.2.0-Patch1", 3), ver("1.3.0", None, released=False), ver("1.0.0", 3, archived=True),
              Version("9", "1.4.0", "PRJ", True, False, None)]
        self.assertEqual([v.name for v in rd.releases_to_check(vs, rules(), TODAY)], ["1.2.0"])

    def test_empty_pattern_means_all_versions(self):
        r = rules(release_name_pattern="")
        self.assertEqual(len(rd.releases_to_check([ver("1.2.0", 3), ver("1.2.0-Patch1", 3)], r, TODAY)), 2)

    def test_release_dated_in_the_future_is_not_checked(self):
        self.assertEqual(rd.releases_to_check([ver("1.2.0", -2)], rules(), TODAY), [])


class TimelineTest(unittest.TestCase):
    cfg = rules()["release_documents"]

    def test_decision_table(self):
        c = self.cfg
        cases = [(0, 3, None, "none"), (6, 3, None, "none"), (7, 3, None, "reminder:7"), (8, 3, None, "reminder:7"),
                 (14, 3, None, "reminder:14"), (15, 3, None, "escalate"), (60, 3, None, "escalate"), (20, 0, None, "compliant"),
                 (7, 0, None, "compliant")]
        for days, missing, entry, want in cases:
            self.assertEqual(rd.decide(days, missing, c, entry), want, (days, missing))

    def test_each_mark_goes_once(self):
        c = self.cfg
        self.assertEqual(rd.decide(7, 3, c, {"reminders": [7]}), "none")
        self.assertEqual(rd.decide(10, 3, c, {"reminders": [7]}), "none")
        self.assertEqual(rd.decide(14, 3, c, {"reminders": [7]}), "reminder:14")
        self.assertEqual(rd.decide(15, 3, c, {"reminders": [7, 14]}), "escalate")
        self.assertEqual(rd.decide(16, 3, c, {"escalated": "2026-12-01"}), "none")

    def test_late_first_run_sends_one_reminder_not_two(self):
        state = {}
        rd.mark_sent(state, "PRJ:1.2.0", "reminder:14", self.cfg, TODAY)
        self.assertEqual(state["PRJ:1.2.0"]["reminders"], [7, 14])
        self.assertEqual(rd.decide(14, 3, self.cfg, state["PRJ:1.2.0"]), "none")

    def test_escalation_is_recorded_with_the_date_and_stops_everything(self):
        state = {}
        rd.mark_sent(state, "PRJ:1.2.0", "escalate", self.cfg, TODAY)
        self.assertEqual(state["PRJ:1.2.0"]["escalated"], "2026-12-09")
        self.assertEqual(rd.decide(40, 3, self.cfg, state["PRJ:1.2.0"]), "none")

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "state.json"
            self.assertEqual(rd.load_state(p), {})
            rd.save_state({"a": {"reminders": [7], "escalated": None}}, p)
            self.assertEqual(rd.load_state(p)["a"]["reminders"], [7])


class FindingsAndOutputsTest(unittest.TestCase):
    def docs(self, days=10, skip=("Epic List",)):
        return rd.check_release_docs(ver(released_days_ago=days), tree(skip=skip), rules(), TODAY, LONG)

    def test_severity_follows_the_escalation_day(self):
        self.assertEqual(rd.findings([self.docs(10)], "PRJ", rules(), TODAY)[0].severity, "warn")
        self.assertEqual(rd.findings([self.docs(15)], "PRJ", rules(), TODAY)[0].severity, "fail")
        self.assertEqual(rd.findings([self.docs(15, skip=())], "PRJ", rules(), TODAY), [])

    def test_finding_has_evidence(self):
        f = rd.findings([self.docs(10)], "PRJ", rules(), TODAY)[0]
        self.assertEqual((f.rule, f.issue_key), ("release_documents_missing", "PRJ:1.2.0"))
        self.assertIn("Epic List (missing)", f.evidence)
        self.assertIn("released 2026-11-29", f.evidence)

    def test_waiver_marks_the_finding_waived(self):
        r = rules()
        r["waivers"] = [{"rule": "release_documents_missing", "issue": "PRJ:1.2.0", "reason": "docs due next week", "until": "2026-12-31"}]
        f = rd.findings([self.docs(10)], "PRJ", r, TODAY)[0]
        self.assertEqual(f.waived, "docs due next week")

    def test_messages_state_the_clock_start_and_name_no_people(self):
        d = self.docs(10, skip=("Epic List", "Release Notes"))
        m = rd.reminder_message("tm", "PRJ", d, "Pat", "https://x.test/index")
        self.assertIn("2026-11-29", m["text"])
        self.assertIn("Requirements:", m["text"])
        self.assertIn("- Epic List (missing)", m["text"])
        self.assertIn("https://x.test/index", m["text"])
        e = rd.escalation_message("tm", "PRJ", d, "book.xlsx")
        self.assertIn("2026-11-29", e["text"])
        self.assertIn("book.xlsx", e["text"])

    def test_workbook_has_three_sheets_with_rows(self):
        from openpyxl import load_workbook
        d = self.docs(10, skip=("Epic List",))
        with tempfile.TemporaryDirectory() as t:
            p = rd.build_workbook([d], "PRJ", "https://x.test/index", Path(t) / "b.xlsx")
            wb = load_workbook(p)
        self.assertEqual(wb.sheetnames, ["Summary", "Missing documents", "All documents"])
        self.assertEqual(wb["Summary"]["D2"].value, 9)
        self.assertEqual(wb["Missing documents"].max_row, 2)
        self.assertEqual(wb["All documents"].max_row, 11)


class FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 9, 9, 0)


RAW_OK = [{"id": p.id, "type": p.type, "title": p.title, "parentId": p.parent_id, "depth": p.depth} for p in tree()]


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.state = t / "state.json"
        self.stack = [mock.patch.object(rd, "STATE_FILE", self.state), mock.patch.object(cli, "REPORTS", t / "reports"),
                      mock.patch.object(audit, "RUNS_DIR", t / "runs")]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, versions, raw, rule_set=None, send=False, post=None):
        args = types.SimpleNamespace(team="tm", project="PRJ", send=send)
        jc = mock.Mock()
        jc.return_value.versions.return_value = versions
        buf = io.StringIO()
        patches = [mock.patch.object(cli, "load_rules", return_value=(rule_set or rules(), "v1", "test")), mock.patch.object(cli, "JiraClient", jc),
                   mock.patch("agent.confluence.descendants", return_value=raw), mock.patch("agent.confluence.page_text_length", return_value=1000),
                   mock.patch.dict("os.environ", {"RELEASE_NOTIFY_WEBHOOK_URL": "https://hook.test", "CONFLUENCE_BASE_URL": "https://x.test/wiki"})]
        if post:
            patches.append(mock.patch.object(cli.notify, "send", post))
        for p in patches:
            p.start()
        try:
            with redirect_stdout(buf), mock.patch.object(cli, "datetime", FixedNow):
                cli.run_docs(args)
        finally:
            for p in patches:
                p.stop()
        return buf.getvalue()

    def test_dry_run_shows_message_and_writes_no_state(self):
        raw = [{"id": p.id, "type": p.type, "title": p.title, "parentId": p.parent_id, "depth": p.depth} for p in tree(skip=("Epic List",))]
        out = self.run_cmd([ver("1.2.0", 8)], raw)
        self.assertIn("Dry run: reminder:7 for PRJ:1.2.0", out)
        self.assertIn("Epic List (missing)", out)
        self.assertFalse(self.state.exists())

    def test_send_posts_once_and_records_state(self):
        raw = [{"id": p.id, "type": p.type, "title": p.title, "parentId": p.parent_id, "depth": p.depth} for p in tree(skip=("Epic List",))]
        post = mock.Mock()
        self.run_cmd([ver("1.2.0", 8)], raw, send=True, post=post)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(json.loads(self.state.read_text())["PRJ:1.2.0"]["reminders"], [7])
        post2 = mock.Mock()
        out = self.run_cmd([ver("1.2.0", 8)], raw, send=True, post=post2)
        post2.assert_not_called()
        self.assertNotIn("Dry run", out)

    def test_escalation_writes_workbook_for_the_second_audience(self):
        raw = [{"id": p.id, "type": p.type, "title": p.title, "parentId": p.parent_id, "depth": p.depth} for p in tree(skip=("Epic List",))]
        out = self.run_cmd([ver("1.2.0", 16)], raw)
        self.assertIn("escalate for PRJ:1.2.0 to the Compliance Officer and Development Lead", out)
        self.assertTrue(list((Path(self.tmp.name) / "reports").glob("*.xlsx")))

    def test_complete_release_is_quiet(self):
        out = self.run_cmd([ver("1.2.0", 8)], RAW_OK)
        self.assertNotIn("Dry run", out)

    def test_no_release_in_window_checks_nothing(self):
        out = self.run_cmd([ver("1.2.0", 200)], RAW_OK)
        self.assertIn("nothing to check", out)

    def test_unconfigured_index_is_a_finding(self):
        out = self.run_cmd([ver("1.2.0", 8)], RAW_OK, rule_set=rules(index_root_id=""))
        self.assertIn("release_documents_index", out)
        self.assertNotIn("missing", out.split("Report:")[0].lower().replace("release_documents_missing", ""))

    def test_empty_index_is_a_finding_not_ten_missing_documents(self):
        out = self.run_cmd([ver("1.2.0", 8)], [])
        self.assertIn("Nothing found under the index root", out)
        self.assertNotIn("Network Architecture (missing)", out)

    def test_send_needs_the_webhook(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(SystemExit):
            cli.run_docs(types.SimpleNamespace(team="tm", project="PRJ", send=True))


class ConfluenceClientTest(unittest.TestCase):
    def test_descendants_follows_the_cursor(self):
        from agent import confluence
        pages = [{"results": [{"id": "1"}], "_links": {"next": "/wiki/api/v2/folders/9/descendants?depth=3&cursor=abc&limit=250"}},
                 {"results": [{"id": "2"}], "_links": {}}]
        with mock.patch.object(confluence, "_get", side_effect=pages) as g:
            got = confluence.descendants("9")
        self.assertEqual([r["id"] for r in got], ["1", "2"])
        self.assertEqual(g.call_args_list[0].args[0], "/api/v2/folders/9/descendants")
        self.assertEqual(g.call_args_list[1].args[1]["cursor"], "abc")

    def test_page_root_uses_the_pages_endpoint(self):
        from agent import confluence
        with mock.patch.object(confluence, "_get", return_value={"results": []}) as g:
            confluence.descendants("9", "page")
        self.assertEqual(g.call_args.args[0], "/api/v2/pages/9/descendants")


if __name__ == "__main__":
    unittest.main()
