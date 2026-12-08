"""Overdue-release check, notifier and CLI command. No network: Jira and the webhook are mocked."""
import copy
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent import audit, checks, cli, notify
from agent.jira import JiraClient, Version
from agent.rules import DEFAULTS

TODAY = date(2026, 12, 10)


def version(name="v1", days_ago=5, released=False, archived=False, project="PAY", dated=True):
    return Version("1", name, project, released, archived, TODAY - timedelta(days=days_ago) if dated else None)


def rules(**release):
    r = copy.deepcopy(DEFAULTS)
    r["release"].update(release)
    return r


class CheckReleasesTest(unittest.TestCase):
    def test_skips_released_archived_undated_and_future(self):
        vs = [version("a", released=True), version("b", archived=True), version("c", dated=False),
              version("d", days_ago=-2), version("e", days_ago=0)]
        self.assertEqual(checks.check_releases(vs, rules(), TODAY), [])

    def test_flags_overdue_with_evidence(self):
        (f,) = checks.check_releases([version("v1.2", days_ago=5)], rules(), TODAY)
        self.assertEqual((f.rule, f.issue_key), ("release_overdue", "PAY:v1.2"))
        self.assertIn("2026-12-05", f.evidence)
        self.assertIn("5 days ago", f.evidence)

    def test_grace_days(self):
        r = rules(grace_days=2)
        self.assertEqual(checks.check_releases([version(days_ago=2)], r, TODAY), [])
        self.assertEqual(len(checks.check_releases([version(days_ago=3)], r, TODAY)), 1)

    def test_warn_then_fail_boundary(self):
        r = rules(fail_after_days=3)
        self.assertEqual(checks.check_releases([version(days_ago=2)], r, TODAY)[0].severity, "warn")
        self.assertEqual(checks.check_releases([version(days_ago=3)], r, TODAY)[0].severity, "fail")

    def test_fail_sorted_first(self):
        out = checks.check_releases([version("old", days_ago=9), version("new", days_ago=1)], rules(), TODAY)
        self.assertEqual([f.issue_key for f in out], ["PAY:old", "PAY:new"])

    def test_waiver_by_release_key(self):
        r = rules()
        r["waivers"] = [{"rule": "release_overdue", "issue": "PAY:v1", "reason": "vendor delay"}]
        a, b = checks.check_releases([version("v1"), version("v2")], r, TODAY)
        self.assertEqual((a.issue_key, a.waived), ("PAY:v1", "vendor delay"))
        self.assertIsNone(b.waived)


class NotifyTest(unittest.TestCase):
    def findings(self):
        return checks.check_releases([version("v1", days_ago=4), version("v2", days_ago=2)], rules(), TODAY)

    def test_waived_findings_are_never_due(self):
        r = rules()
        r["waivers"] = [{"rule": "release_overdue", "issue": "PAY:v1", "reason": "x"}]
        fs = checks.check_releases([version("v1"), version("v2")], r, TODAY)
        self.assertEqual([f.issue_key for f in notify.select_due(fs, {}, r, TODAY)], ["PAY:v2"])

    def test_not_renotified_within_window(self):
        r = rules(remind_every_days=3)
        state = {"PAY:v1": (TODAY - timedelta(days=2)).isoformat()}
        due = notify.select_due(self.findings(), state, r, TODAY)
        self.assertEqual([f.issue_key for f in due], ["PAY:v2"])
        state["PAY:v1"] = (TODAY - timedelta(days=3)).isoformat()
        self.assertEqual(len(notify.select_due(self.findings(), state, r, TODAY)), 2)

    def test_mark_sent_then_nothing_due_same_day(self):
        state, fs = {}, self.findings()
        notify.mark_sent(state, fs, TODAY)
        self.assertEqual(notify.select_due(fs, state, rules(), TODAY), [])

    def test_message_contents(self):
        m = notify.build_message("pay-team", "PAY", self.findings(), "Asha", TODAY)
        self.assertIn("Hi Asha", m["text"])
        self.assertIn("v1", m["text"])
        self.assertIn("rules/pay-team.yaml", m["text"])
        self.assertIn("2 overdue", m["title"])
        self.assertIn("Hi Scrum Master", notify.build_message("t", "P", self.findings(), "", TODAY)["text"])

    def test_send_requires_url(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop(notify.ENV_URL, None)
            with self.assertRaises(RuntimeError):
                notify.send({"text": "x"})

    def test_send_posts_json_and_checks_status(self):
        post = mock.Mock()
        notify.send({"text": "x"}, url="https://hook.example/abc", post=post)
        post.assert_called_once_with("https://hook.example/abc", json={"text": "x"}, timeout=15)
        post.return_value.raise_for_status.assert_called_once()

    def test_state_roundtrip_and_bad_files(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "state.json"
            self.assertEqual(notify.load_state(p), {})
            notify.save_state({"PAY:v1": "2026-12-10"}, p)
            self.assertEqual(notify.load_state(p), {"PAY:v1": "2026-12-10"})
            p.write_text("not json", encoding="utf-8")
            self.assertEqual(notify.load_state(p), {})


class JiraVersionsTest(unittest.TestCase):
    def setUp(self):
        env = {"JIRA_BASE_URL": "https://x.atlassian.net", "JIRA_EMAIL": "a@b.c", "JIRA_API_TOKEN": "t"}
        p = mock.patch.dict("os.environ", env)
        p.start()
        self.addCleanup(p.stop)

    def test_list_response(self):
        raw = [{"id": "10", "name": "v1", "released": False, "archived": False, "releaseDate": "2026-12-01"},
               {"id": 11, "name": "v2", "released": True}]
        with mock.patch.object(JiraClient, "_get", return_value=raw):
            a, b = JiraClient().versions("PAY")
        self.assertEqual((a.id, a.project, a.released, a.release_date), ("10", "PAY", False, date(2026, 12, 1)))
        self.assertEqual((b.id, b.released, b.release_date), ("11", True, None))

    def test_paged_response(self):
        with mock.patch.object(JiraClient, "_get", return_value={"values": [{"id": "1", "name": "v"}]}):
            self.assertEqual(len(JiraClient().versions("PAY")), 1)


def _example_rules():
    from agent.rules import load_rules as _load
    return _load("t", Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml")[0]


class CliReleasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(cli, "REPORTS", Path(self.tmp.name) / "reports"),
                  mock.patch.object(audit, "RUNS_DIR", Path(self.tmp.name) / "runs"),
                  mock.patch.object(notify, "load_state", return_value={}),
                  mock.patch.object(notify, "save_state"),
                  mock.patch.object(cli, "load_rules", return_value=(_example_rules(), "v1", "test")),     # a named team file, not the silent fallback
                  mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        today = datetime.now().date()
        self.versions = [Version("1", "v1", "PAY", False, False, today - timedelta(days=5))]
        self.args = SimpleNamespace(team="t", project="PAY", send=False)

    def run_cmd(self, **kw):
        a = SimpleNamespace(**{**vars(self.args), **kw})
        with mock.patch.object(cli, "JiraClient") as jc:
            jc.return_value.versions.return_value = self.versions
            cli.run_releases(a)

    def audit_record(self):
        import json
        (f,) = (Path(self.tmp.name) / "runs").glob("*_releases_t.json")
        return json.loads(f.read_text(encoding="utf-8"))

    def test_dry_run_sends_nothing_but_audits(self):
        with mock.patch.object(notify, "send") as send:
            self.run_cmd()
        send.assert_not_called()
        notify.save_state.assert_not_called()
        rec = self.audit_record()
        self.assertEqual((rec["agent"], rec["inputs"]["notified"]), ("releases", False))
        self.assertEqual(rec["inputs"]["notification_due"], ["PAY:v1"])

    def test_send_posts_and_records_state(self):
        with mock.patch.object(notify, "webhook_url", return_value="https://hook"), \
                mock.patch.object(notify, "send") as send:
            self.run_cmd(send=True)
        send.assert_called_once()
        self.assertEqual(list(notify.save_state.call_args.args[0]), ["PAY:v1"])
        self.assertTrue(self.audit_record()["inputs"]["notified"])

    def test_send_without_webhook_stops_before_calling_jira(self):
        with mock.patch.object(notify, "webhook_url", return_value=None), \
                mock.patch.object(cli, "JiraClient") as jc:
            with self.assertRaises(SystemExit):
                cli.run_releases(SimpleNamespace(team="t", project="PAY", send=True))
        jc.assert_not_called()

    def test_nothing_overdue_is_clean(self):
        self.versions = [Version("1", "v1", "PAY", True, False, datetime.now().date() - timedelta(days=9))]
        with mock.patch.object(notify, "send") as send:
            self.run_cmd(send=False)
        send.assert_not_called()
        self.assertEqual(self.audit_record()["findings"], [])

    def test_routing(self):
        self.assertEqual(cli.route("any overdue release not marked released?"), "releases")
        self.assertEqual(cli.route("is the next sprint ready for planning"), "planning")
        self.assertEqual(cli.route("did the review happen"), "retro")


if __name__ == "__main__":
    unittest.main()
