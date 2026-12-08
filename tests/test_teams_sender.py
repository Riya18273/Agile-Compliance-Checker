"""Teams sender: the post ladder per job, working days, grouping into one table card, the dry run makes no network call, state counters,
no webhook address in any output. A fake post function is used: nothing touches the network."""
import io
import json
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import requests

from agent import audit, cli, teams_sender as ts
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
JOBS = RULES["schedule"]["jobs"]
WORKING = RULES["schedule"]["working_days"]
MON = date(2026, 12, 7)          # a Monday
URL = "https://hook.example.test/path?sig=SECRET-SIG-VALUE"


def run_days(job, start, n_days, entry_key="K"):
    """Simulate n working days of a job for one item; return [(day, channel, stage)] actually due, recording each post."""
    state, log = {}, []
    day = start
    for _ in range(n_days):
        for d in ts.due(job, JOBS[job], state.get(f"{job}:{entry_key}"), day, WORKING):
            e = state.setdefault(f"{job}:{entry_key}", {"first": day.isoformat(), "posts": []})
            e["posts"].append({"stage": d.stage, "channel": d.channel, "date": day.isoformat()})
            log.append((day, d.channel, d.stage))
        day += timedelta(days=1)
    return log


class LadderTest(unittest.TestCase):
    def test_overdue_release_five_daily_posts_then_four_escalations_every_two_days(self):
        log = run_days("overdue_release", date(2026, 12, 7), 60)
        by = [c for _, c, _ in log]
        self.assertEqual(by[:5], ["release"] * 5)
        self.assertEqual(by[5:], ["escalation"] * 4)
        self.assertEqual(len(log), 9)                                  # then it stops for good
        esc_days = [d for d, c, _ in log if c == "escalation"]
        self.assertTrue(all((b - a).days >= 2 for a, b in zip(esc_days, esc_days[1:])))

    def test_nothing_on_a_weekend(self):
        self.assertEqual(ts.due("overdue_release", JOBS["overdue_release"], None, date(2026, 12, 12), WORKING), [])   # Saturday
        self.assertEqual(ts.due("overdue_release", JOBS["overdue_release"], None, date(2026, 12, 13), WORKING), [])   # Sunday

    def test_never_twice_on_the_same_day(self):
        entry = {"first": MON.isoformat(), "posts": [{"stage": 0, "channel": "release", "date": MON.isoformat()}]}
        self.assertEqual(ts.due("overdue_release", JOBS["overdue_release"], entry, MON, WORKING), [])

    def test_release_documents_two_reminders_then_two_escalations_a_week_apart(self):
        log = run_days("release_documents", date(2026, 12, 7), 200)
        self.assertEqual([c for _, c, _ in log], ["release", "release", "escalation", "escalation"])
        self.assertTrue(all((b[0] - a[0]).days >= 7 for a, b in zip(log, log[1:]) if a[1] == b[1]))

    def test_release_plan_is_posted_once(self):
        self.assertEqual(len(run_days("release_plan", MON, 30)), 1)

    def test_planning_posts_daily_and_escalates_once_on_day_three(self):
        log = run_days("sprint_planning_compliance", MON, 20)
        daily = [x for x in log if x[1] == "daily"]
        esc = [x for x in log if x[1] == "escalation"]
        self.assertEqual(len(esc), 1)
        self.assertEqual((esc[0][0] - MON).days, 3)
        self.assertEqual(len(daily), 15)                               # every working day of 20 days (Monday to Saturday three times over), no limit

    def test_daily_updates_post_every_working_day(self):
        self.assertEqual(len(run_days("daily_scrum_updates", MON, 14)), 10)


class PlanTest(unittest.TestCase):
    def items(self, n=8):
        return [{"job": "overdue_release", "key": f"1.0.{i}", "title": "Overdue releases", "columns": ["Version", "Days late"],
                 "row": [f"1.0.{i}", 5 + i], "download_url": "https://wiki.example.test/download"} for i in range(n)]

    def test_rows_of_one_job_become_one_table_card(self):
        posts = ts.plan_posts(self.items(), RULES, {}, MON)
        self.assertEqual(len(posts), 1)
        self.assertEqual((posts[0].channel, len(posts[0].rows)), ("release", 8))
        card = posts[0].card["attachments"][0]["content"]
        self.assertEqual(posts[0].card["type"], "message")
        self.assertEqual(card["body"][1]["type"], "Table")
        self.assertEqual(card["actions"][0]["type"], "Action.OpenUrl")

    def test_non_https_download_link_is_dropped(self):
        it = self.items(1)
        it[0]["download_url"] = "javascript:alert(1)"
        card = ts.plan_posts(it, RULES, {}, MON)[0].card["attachments"][0]["content"]
        self.assertNotIn("actions", card)

    def test_a_limit_survives_between_runs(self):
        state = {}
        for _ in range(5):
            for p in ts.plan_posts(self.items(1), RULES, state, MON):
                for key, stage in p.keys:
                    state.setdefault("overdue_release:" + key, {"first": MON.isoformat(), "posts": []})["posts"].append(
                        {"stage": stage, "channel": p.channel, "date": "2026-01-01"})
        posts = ts.plan_posts(self.items(1), RULES, state, MON)
        self.assertEqual(posts[0].channel, "escalation")

    def test_unknown_job_and_channel_are_errors(self):
        with self.assertRaises(ts.SenderError):
            ts.plan_posts([{"job": "nope", "key": "k"}], RULES, {}, MON)
        rules = json.loads(json.dumps(RULES))
        del rules["notifications"]["channels"]["release"]
        with self.assertRaises(ts.SenderError):
            ts.plan_posts(self.items(1), rules, {}, MON)

    def test_a_long_table_is_cut_to_fit_and_says_so(self):
        big = [{"job": "overdue_release", "key": f"k{i}", "title": "T", "columns": ["A", "B"], "row": ["x" * 300, "y" * 300]} for i in range(200)]
        p = ts.plan_posts(big, RULES, {}, MON)[0]
        self.assertTrue(len(json.dumps(p.card)) < 28000)
        self.assertIn("more rows", json.dumps(p.card))

    def test_text_items_are_separate_cards(self):
        posts = ts.plan_posts([{"job": "daily_scrum_updates", "key": "a", "title": "Daily", "text": "one"},
                               {"job": "daily_scrum_updates", "key": "b", "title": "Daily", "text": "two"}], RULES, {}, MON)
        self.assertEqual(len(posts), 2)


class SendTest(unittest.TestCase):
    def posts(self):
        return ts.plan_posts([{"job": "overdue_release", "key": "1.0.0", "title": "Overdue", "columns": ["V"], "row": ["1.0.0"]}], RULES, {}, MON)

    def test_describe_shows_the_variable_name_never_the_address(self):
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_RELEASE": URL}, clear=True):
            text = "\n".join(ts.describe(self.posts(), RULES))
        self.assertIn("TEAMS_WEBHOOK_RELEASE: set", text)
        self.assertNotIn("SECRET-SIG-VALUE", text)
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIn("NOT SET", "\n".join(ts.describe(self.posts(), RULES)))

    def test_send_posts_updates_state(self):
        post, state = mock.Mock(return_value=types.SimpleNamespace(raise_for_status=lambda: None)), {}
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_RELEASE": URL}, clear=True):
            ts.send_posts(self.posts(), RULES, state, MON, post)
        self.assertEqual(post.call_args.args[0], URL)
        self.assertEqual(state["overdue_release:1.0.0"]["posts"], [{"stage": 0, "channel": "release", "date": "2026-12-07"}])

    def test_missing_variable_and_http_address_are_refused_before_any_call(self):
        post = mock.Mock()
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(ts.SenderError):
            ts.send_posts(self.posts(), RULES, {}, MON, post)
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_RELEASE": "http://insecure.example.test/x"}, clear=True), self.assertRaises(ts.SenderError):
            ts.send_posts(self.posts(), RULES, {}, MON, post)
        post.assert_not_called()

    def test_a_failed_post_never_leaks_the_address_and_keeps_state_unchanged(self):
        err = requests.HTTPError("failed " + URL)
        err.response = types.SimpleNamespace(status_code=429)
        bad = mock.Mock(side_effect=err)
        state = {}
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_RELEASE": URL}, clear=True), self.assertRaises(ts.SenderError) as ctx:
            ts.send_posts(self.posts(), RULES, state, MON, bad)
        self.assertNotIn("SECRET-SIG-VALUE", str(ctx.exception))
        self.assertIn("429", str(ctx.exception))
        self.assertEqual(state, {})


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.items = t / "items.json"
        self.items.write_text(json.dumps([{"job": "overdue_release", "key": "1.0.0", "title": "Overdue", "columns": ["V"], "row": ["1.0.0"]}]), encoding="utf-8")
        self.state = t / "state.json"
        self.stack = [mock.patch.object(cli, "REPORTS", t / "reports"), mock.patch.object(audit, "RUNS_DIR", t / "runs"),
                      mock.patch.object(ts, "STATE_FILE", self.state), mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test"))]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        self.tmp.cleanup()

    def run_cmd(self, date_="2026-12-07", apply=False, env=None, post=None):
        args = types.SimpleNamespace(team="tm", items=str(self.items), date=date_, apply=apply, show_card=False)
        buf, code = io.StringIO(), 0
        boom = mock.Mock(side_effect=AssertionError("network call"))
        patches = [mock.patch.dict("os.environ", env or {}, clear=True), mock.patch.object(requests, "post", post or boom), redirect_stdout(buf)]
        for p in patches[:2]:
            p.start()
        try:
            with patches[2]:
                try:
                    cli.run_teams_send(args)
                except SystemExit as e:
                    code = e.code
        finally:
            for p in patches[:2]:
                p.stop()
        return buf.getvalue(), code

    def test_dry_run_lists_the_post_and_writes_no_state(self):
        out, code = self.run_cmd()
        self.assertEqual(code, 0)
        self.assertIn("release channel", out)
        self.assertIn("post 1 of 5", out)
        self.assertIn("Dry run: nothing was posted", out)
        self.assertFalse(self.state.exists())

    def test_weekend_has_nothing_due(self):
        out, code = self.run_cmd(date_="2026-12-12")
        self.assertEqual(code, 0)
        self.assertIn("Nothing is due today", out)

    def test_apply_posts_and_saves_the_counter(self):
        post = mock.Mock(return_value=types.SimpleNamespace(raise_for_status=lambda: None))
        out, code = self.run_cmd(apply=True, env={"TEAMS_WEBHOOK_RELEASE": URL}, post=post)
        self.assertEqual(code, 0)
        post.assert_called_once()
        self.assertEqual(len(json.loads(self.state.read_text())["overdue_release:1.0.0"]["posts"]), 1)
        self.assertNotIn("SECRET-SIG-VALUE", out)
        out2, _ = self.run_cmd(date_="2026-12-07", apply=True, env={"TEAMS_WEBHOOK_RELEASE": URL}, post=post)   # same day again
        self.assertEqual(post.call_count, 1)
        self.assertIn("Nothing is due today", out2)

    def test_apply_without_the_variable_fails_and_posts_nothing(self):
        out, code = self.run_cmd(apply=True)
        self.assertEqual(code, 1)
        self.assertIn("TEAMS_WEBHOOK_RELEASE is not set", out)

    def test_bad_items_file_is_a_finding(self):
        self.items.write_text("not json", encoding="utf-8")
        out, code = self.run_cmd()
        self.assertEqual(code, 1)
        self.assertIn("teams_send", out)


class StatusAndTestTest(unittest.TestCase):
    def test_stages_for_prd_to_story_uses_the_publish_channel(self):
        self.assertEqual(ts.stages_for("prd_to_story", JOBS["prd_to_story"])[0], [{"channel": "release", "every_days": 0, "max_posts": 1}])

    def test_status_rows_cover_every_skill_and_channel_pair(self):
        state = {"overdue_release:1.0.0": {"first": "2026-12-07", "posts": [{"stage": 0, "channel": "release", "date": "2026-12-07"},
                                                                       {"stage": 1, "channel": "escalation", "date": "2026-12-14"}]},
                 "overdue_release:1.0.1": {"first": "2026-12-07", "posts": [{"stage": 0, "channel": "release", "date": "2026-12-08"}]}}
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_RELEASE": URL}, clear=True):
            rows = {(r["job"], r["channel"]): r for r in ts.status_rows(RULES, state)}
        pairs = set(rows)
        for expected in (("daily_scrum_updates", "daily"), ("overdue_release", "release"), ("overdue_release", "escalation"),
                         ("sprint_planning_compliance", "escalation"), ("release_documents", "release"), ("release_documents", "escalation"),
                         ("prd_to_story", "release"), ("release_plan", "release")):
            self.assertIn(expected, pairs)
        r = rows[("overdue_release", "release")]
        self.assertEqual((r["posts"], r["items"], r["last"], r["env_set"]), (2, 2, "2026-12-08", True))
        self.assertEqual(rows[("overdue_release", "escalation")]["posts"], 1)
        self.assertEqual(rows[("release_plan", "release")]["posts"], 0)
        self.assertFalse(rows[("daily_scrum_updates", "daily")]["env_set"])

    def test_test_cards_dry_run_makes_no_call(self):
        post = mock.Mock()
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_DAILY": URL}, clear=True):
            res = ts.send_tests(RULES, None, False, "8 Dec 2026 12:00", post)
        post.assert_not_called()
        self.assertEqual([r["channel"] for r in res], ["daily", "weekly", "release", "escalation"])
        self.assertTrue(all(r["status"] == "planned" for r in res))

    def test_apply_posts_where_set_skips_the_rest_and_one_failure_does_not_stop_the_others(self):
        err = requests.HTTPError("boom " + URL)
        err.response = types.SimpleNamespace(status_code=403)
        def fake(url, **kw):
            if "bad" in url:
                raise err
            return types.SimpleNamespace(raise_for_status=lambda: None)
        env = {"TEAMS_WEBHOOK_DAILY": "https://ok.example.test/a", "TEAMS_WEBHOOK_WEEKLY": "https://bad.example.test/b?sig=SECRET-SIG-VALUE",
               "TEAMS_WEBHOOK_RELEASE": "http://insecure.example.test/c"}
        with mock.patch.dict("os.environ", env, clear=True):
            res = {r["channel"]: r for r in ts.send_tests(RULES, None, True, "now", fake)}
        self.assertEqual(res["daily"]["status"], "sent")
        self.assertEqual((res["weekly"]["status"], res["weekly"]["detail"]), ("failed", "status 403"))
        self.assertEqual(res["release"]["status"], "skipped")
        self.assertEqual(res["escalation"]["status"], "skipped")
        self.assertNotIn("SECRET-SIG-VALUE", str(res))

    def test_unknown_channel_is_an_error_and_only_filters(self):
        with self.assertRaises(ts.SenderError):
            ts.send_tests(RULES, "nope", False, "now")
        self.assertEqual([r["channel"] for r in ts.send_tests(RULES, "release", False, "now")], ["release"])

    def test_test_card_is_a_card_message(self):
        card = ts.test_card("Release-Compliance", "now")
        self.assertEqual(card["type"], "message")
        self.assertIn("Release-Compliance", json.dumps(card))


class DuplicateWebhookTest(unittest.TestCase):
    def test_same_address_in_two_channels_is_reported_without_showing_it(self):
        env = {"TEAMS_WEBHOOK_DAILY": URL, "TEAMS_WEBHOOK_RELEASE": URL, "TEAMS_WEBHOOK_WEEKLY": "https://other.example.test/x"}
        with mock.patch.dict("os.environ", env, clear=True):
            dup = ts.duplicate_webhooks(RULES)
        self.assertEqual(dup, [("daily", "release")])
        self.assertNotIn("SECRET-SIG-VALUE", str(dup))

    def test_distinct_or_unset_addresses_are_fine(self):
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_DAILY": URL}, clear=True):
            self.assertEqual(ts.duplicate_webhooks(RULES), [])


class ReplyTest(unittest.TestCase):
    def test_a_rejected_test_post_shows_the_reply_without_the_secret(self):
        err = requests.HTTPError("x")
        err.response = types.SimpleNamespace(status_code=400, text='{"error":{"code":"InvalidRequest","message":"bad body"}} ' + URL + " sig=SECRET-SIG-VALUE")
        def fake(url, **kw):
            raise err
        with mock.patch.dict("os.environ", {"TEAMS_WEBHOOK_DAILY": URL}, clear=True):
            r = ts.send_tests(RULES, "daily", True, "now", fake)[0]
        self.assertEqual(r["status"], "failed")
        self.assertIn("InvalidRequest", r["detail"])
        self.assertIn("status 400", r["detail"])
        self.assertNotIn("SECRET-SIG-VALUE", r["detail"])
        self.assertNotIn("hook.example.test", r["detail"])


class ShapeTest(unittest.TestCase):
    def test_shape_gives_facts_and_never_the_secret(self):
        url = "https://default123.6c.environment.api.powerplatform.com:443/powerautomate/automations/direct/workflows/abc/triggers/manual/paths/invoke?api-version=1&sig=SECRET-SIG-VALUE"
        shape = ts.webhook_shape(url)
        for word in ("https", "powerplatform.com", "sig present", "api-version present", "no workflow id found"):
            self.assertIn(word, shape)
        for secret in ("SECRET-SIG-VALUE", "default123"):
            self.assertNotIn(secret, shape)

    def test_shape_shows_only_the_start_of_the_workflow_id(self):
        url = "https://x.api.powerplatform.com/powerautomate/automations/direct/workflows/aaaabbbbccccddddeeeeffff00001111/triggers/manual/paths/invoke?sig=SECRET-SIG-VALUE"
        shape = ts.webhook_shape(url)
        self.assertIn("workflow id starts aaaabbbb", shape)
        self.assertNotIn("cccc", shape)
        self.assertNotIn("SECRET-SIG-VALUE", shape)

    def test_shape_flags_common_mistakes(self):
        self.assertIn("NO sig", ts.webhook_shape("https://x.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?api-version=1"))
        self.assertIn("CONTAINS SPACE OR QUOTE", ts.webhook_shape('"https://x.logic.azure.com/a?sig=1"'))
        self.assertIn("scheme http", ts.webhook_shape("http://x.example.test/a?sig=1"))
        self.assertEqual(ts.webhook_shape(""), "not set")


class StatusCliTest(unittest.TestCase):
    def test_status_and_test_commands_print_and_make_no_network_call(self):
        tmp = tempfile.TemporaryDirectory()
        t = Path(tmp.name)
        boom = mock.Mock(side_effect=AssertionError("network call"))
        stack = [mock.patch.object(cli, "REPORTS", t / "r"), mock.patch.object(audit, "RUNS_DIR", t / "u"), mock.patch.object(ts, "STATE_FILE", t / "s.json"),
                 mock.patch.object(cli, "load_rules", return_value=(RULES, "v1", "test")), mock.patch.object(requests, "post", boom)]
        for m in stack:
            m.start()
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.run_teams_status(types.SimpleNamespace(team="tm"))
                cli.run_teams_test(types.SimpleNamespace(team="tm", channel=None, apply=False, shape=False))
            out = buf.getvalue()
        finally:
            for m in stack:
                m.stop()
            tmp.cleanup()
        self.assertIn("Overdue Release", out)
        self.assertIn("has never posted", out)
        self.assertIn("Dry run: nothing was posted", out)
        boom.assert_not_called()


if __name__ == "__main__":
    unittest.main()
