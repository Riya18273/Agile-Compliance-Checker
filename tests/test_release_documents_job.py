"""The Release Documents job: a ladder starts for a released version that lacks documents when a sprint has been completed; two weekly reminders
to Release, then two weekly escalations. Fake Jira and a fake document index: nothing touches the network."""
import copy
import io
import json
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import requests

from agent import audit, cli, release_docs as rd, runner, teams_sender as ts
from agent.jira import Sprint, Version
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
RULES["release_documents"].update({"release_name_pattern": r"^\d+\.\d+\.\d+$", "index_space": "DOCS", "index_root_id": "100"})
TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 12, 0)
REQUIRED = [r["name"] for r in RULES["release_documents"]["required"]]
CONFLUENCE = {"CONFLUENCE_BASE_URL": "https://wiki.example.test/wiki"}


def pages(missing_by_version):
    """A document index with the ten required items under the root '100' and a child per item for each version except the listed ones."""
    out = [rd.DocPage(str(i), name, "page", "100") for i, name in enumerate(REQUIRED, 1)]
    n = 1000
    for version, skip in missing_by_version.items():
        for i, name in enumerate(REQUIRED[:-1], 1):
            if name not in skip:
                n += 1
                out.append(rd.DocPage(str(n), f"{version} - {name}", "page", str(i), 2))
    out.append(rd.DocPage("999", "child of knowledge base", "page", str(len(REQUIRED)), 2))
    return out


INDEX = pages({"1.0.0": [], "1.1.0": ["Epic List", "User Story List"], "1.2.0": ["QA - App Security Reports"], "0.9.0": ["Release Notes"]})


class FakeJira:
    def __init__(self, completed_days_ago=3):
        self.completed = completed_days_ago

    def versions(self, project):
        return [Version("1", "0.9.0", project, True, False, date(2026, 1, 10)), Version("2", "1.0.0", project, True, False, date(2026, 5, 1)),
                Version("3", "1.1.0", project, True, False, date(2026, 8, 1)), Version("4", "1.2.0", project, True, False, date(2026, 11, 1)),
                Version("5", "1.2.0-Patch1", project, True, False, date(2026, 11, 20)), Version("6", "1.3.0", project, False, False, None)]

    def sprints(self, board, state):
        if state != "closed" or self.completed is None:
            return []
        end = datetime.combine(TODAY - timedelta(days=self.completed), datetime.min.time())
        return [Sprint(1, "Old sprint", "closed", "", end - timedelta(days=40), end - timedelta(days=28), end - timedelta(days=28)),
                Sprint(2, "Sprint 9", "closed", "", end - timedelta(days=12), end, end)]

    def sprint_issues(self, sprint_id, cfg):
        return []


def ctx(jira=None, doc_index=None, state=None, preview=False):
    c = runner.Context(jira or FakeJira(), RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: INDEX if doc_index is None else doc_index)
    c.state = state or {}
    c.preview = preview
    return c


def build(**kw):
    return runner.build_items("release_documents", ctx(**kw))


class TriggerTest(unittest.TestCase):
    def test_a_recent_sprint_completion_starts_the_ladder_for_versions_that_lack_documents(self):
        items = build()
        self.assertEqual(sorted(i["key"] for i in items), ["1.1.0", "1.2.0"])        # the latest three base versions: 1.0.0 is complete, 0.9.0 is too old
        row = next(i for i in items if i["key"] == "1.1.0")
        self.assertEqual(row["columns"], ["Release", "Released", "Missing", "Which documents", "On the watch list"])
        self.assertEqual(row["row"], ["1.1.0", "2026-08-01", "2 of 10", "Epic List, User Story List", "none"])
        self.assertIn("Sprint 'Sprint 9' was completed on 2026-12-05", row["text"])
        self.assertEqual(row["job"], "release_documents")

    def test_patch_versions_and_unreleased_versions_are_not_checked(self):
        self.assertNotIn("1.2.0-Patch1", [i["key"] for i in build()])
        self.assertNotIn("1.3.0", [i["key"] for i in build()])

    def test_no_recent_completion_and_no_started_ladder_means_nothing(self):
        self.assertEqual(build(jira=FakeJira(completed_days_ago=30)), [])
        self.assertEqual(build(jira=FakeJira(completed_days_ago=None)), [])

    def test_a_started_ladder_continues_without_a_new_sprint(self):
        state = {"release_documents:1.1.0": {"first": "2026-11-20", "posts": [{"stage": 0, "channel": "release", "date": "2026-11-20"}]}}
        self.assertEqual([i["key"] for i in build(jira=FakeJira(completed_days_ago=30), state=state)], ["1.1.0"])

    def test_a_preview_shows_every_version_that_lacks_documents(self):
        self.assertEqual(sorted(i["key"] for i in build(jira=FakeJira(completed_days_ago=None), preview=True)), ["1.1.0", "1.2.0"])

    def test_the_window_comes_from_the_rules(self):
        r = copy.deepcopy(RULES)
        r["schedule"]["jobs"]["release_documents"]["on_sprint_complete"]["trigger_window_days"] = 2
        c = runner.Context(FakeJira(completed_days_ago=3), r, 1, "AB", TODAY, NOW, doc_pages=lambda: INDEX)
        self.assertEqual(runner.build_items("release_documents", c), [])

    def test_the_number_of_releases_comes_from_the_rules(self):
        r = copy.deepcopy(RULES)
        r["schedule"]["jobs"]["release_documents"]["on_sprint_complete"]["latest_releases"] = 1
        c = runner.Context(FakeJira(), r, 1, "AB", TODAY, NOW, doc_pages=lambda: INDEX)
        self.assertEqual([i["key"] for i in runner.build_items("release_documents", c)], ["1.2.0"])

    def test_an_unreadable_index_gives_no_items_but_is_recorded_and_cleaned(self):
        def down():
            raise RuntimeError("down https://x.example.test/?sig=SECRET")
        c = runner.Context(FakeJira(), RULES, 1, "AB", TODAY, NOW, doc_pages=down)
        self.assertEqual(runner.build_items("release_documents", c), [])
        self.assertEqual(len(c.problems), 1)
        self.assertNotIn("SECRET", c.problems[0])

    def test_complete_versions_produce_nothing(self):
        self.assertEqual(build(doc_index=pages({"1.0.0": [], "1.1.0": [], "1.2.0": [], "0.9.0": []})), [])


class ButtonTest(unittest.TestCase):
    def test_the_document_index_button_needs_a_confluence_address(self):
        with mock.patch.dict("os.environ", CONFLUENCE, clear=True):
            item = build()[0]
            self.assertEqual(item["actions"], [{"title": "Open the document index", "url": "https://wiki.example.test/wiki/spaces/DOCS/folder/100"}])
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(build()[0]["actions"], [])
            self.assertEqual(runner.index_url(RULES), "")

    def test_the_card_is_one_table_for_all_versions_on_the_release_channel(self):
        posts = ts.plan_posts(build(), RULES, {}, TODAY)
        self.assertEqual([p.channel for p in posts], ["release"])
        self.assertEqual(len(posts[0].rows), 2)
        self.assertIn("post 1 of 2 to release", posts[0].reasons[0])


class LadderTest(unittest.TestCase):
    def test_two_weekly_reminders_then_two_weekly_escalations_then_silence(self):
        state, log, day = {}, [], TODAY
        for _ in range(70):
            c = runner.Context(FakeJira(completed_days_ago=3), RULES, 1, "AB", day, NOW, doc_pages=lambda: INDEX)      # the sprint was completed once, on a fixed date
            c.state = state
            items = [i for i in runner.build_items("release_documents", c) if i["key"] == "1.1.0"]
            for p in ts.plan_posts(items, RULES, state, day):
                for key, stage in p.keys:
                    state.setdefault("release_documents:" + key, {"first": day.isoformat(), "posts": []})["posts"].append(
                        {"stage": stage, "channel": p.channel, "date": day.isoformat()})
                log.append((day, p.channel))
            day += timedelta(days=1)
        self.assertEqual([ch for _, ch in log], ["release", "release", "escalation", "escalation"])         # then it stops for good
        self.assertTrue(all((b[0] - a[0]).days >= 7 for a, b in zip(log, log[1:])))
        self.assertTrue(all(d.weekday() < 5 for d, _ in log))                                                    # never on a weekend
        self.assertGreater((log[-1][0] - TODAY).days, 14)           # the later posts happen after the sprint window closed: the started ladder carries on


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.state = t / "s.json"
        self.stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(ts, "STATE_FILE", self.state),
                      mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test")), mock.patch.object(cli, "JiraClient", return_value=FakeJira()),
                      mock.patch.object(runner, "load_doc_pages", return_value=INDEX)]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, **kw):
        args = types.SimpleNamespace(team="tm", board=1, project="AB", jobs="release_documents", date="2026-12-08", preview=kw.get("preview", False), apply=False)
        boom = mock.Mock(side_effect=AssertionError("network call"))
        buf = io.StringIO()
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch.object(requests, "post", boom), redirect_stdout(buf):
            cli.run_runner(args)
        return buf.getvalue()

    def test_the_job_is_built_and_shows_its_message(self):
        out = self.run_cmd()
        self.assertNotIn("Not built yet, skipped: release_documents", out)
        self.assertIn("release_documents 'Release documents'", out)
        self.assertIn("1.1.0 | 2026-08-01 | 2 of 10 | Epic List, User Story List", out)
        self.assertIn("Dry run: nothing was posted", out)

    def test_a_started_ladder_is_read_from_the_counters_file(self):
        self.state.write_text(json.dumps({"release_documents:1.1.0": {"first": "2026-11-01", "posts": []}}), encoding="utf-8")
        with mock.patch.object(cli, "JiraClient", return_value=FakeJira(completed_days_ago=60)):
            out = self.run_cmd()
        self.assertIn("1.1.0 | 2026-08-01 | 2 of 10", out)
        self.assertNotIn("1.2.0 | 2026-11-01", out)         # only the started ladder: no sprint completed recently

    def test_it_is_a_supported_job_and_no_longer_listed_as_not_built(self):
        self.assertIn("release_documents", runner.SUPPORTED)
        self.assertNotIn("release_documents", runner.NOT_BUILT)


if __name__ == "__main__":
    unittest.main()
