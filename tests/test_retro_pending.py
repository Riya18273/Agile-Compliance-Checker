"""'Retro is pending' after a completed sprint, and dismissing a reminder. Nothing touches the network and nothing real is written."""
import copy
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from agent import cli, dismiss, runner, teams_sender
from agent.jira import Sprint
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
RULES = copy.deepcopy(RULES)
RULES["mom_tracker"]["root_id"] = "100"
TODAY = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 12, 0)
SPRINT = Sprint(5, "S5", "closed", "", datetime(2026, 11, 25), datetime(2026, 12, 9), datetime(2026, 12, 9, 16))


class FakeJira:
    def __init__(self, closed):
        self.closed = list(closed)

    def sprints(self, board, state):
        return list(self.closed) if state == "closed" else []


def retro_page(title, held, pid="1"):
    return {"id": pid, "title": title, "category": "Retro", "html": f'<h2>Date</h2><p><time datetime="{held}" /></p>', "when": None}


def ctx(pages, closed=(SPRINT,), today=TODAY, preview=False, dismissed=None, r=None):
    c = runner.Context(FakeJira(closed), r or RULES, 1, "AB", today, NOW)
    c.mom_source = lambda: pages
    c.dismissed = dismissed if dismissed is not None else {"items": {}}
    c.team = "m5r"
    c.preview = preview
    return c


class RetroTest(unittest.TestCase):
    def test_a_completed_sprint_with_no_retro_page_gets_a_reminder_with_the_facts_and_the_dismiss_command(self):
        items = runner.build_items("retro_pending", ctx([retro_page("Retro old", "2026-10-01")]))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual((it["key"], it["title"]), ("5", "Retro is pending: S5"))
        self.assertEqual(it["row"], ["S5 (id 5)", "2026-12-09", "!!2026-12-17", "!!Retro is pending"])         # the id is the dismiss key; '!!' marks the highlighted cells
        self.assertEqual(it["text"], "")                                                                             # the card is the table only
        c = ctx([retro_page("Retro old", "2026-10-01")])
        runner.build_items("retro_pending", c)
        self.assertIn("dated 2026-12-06 to 2026-12-17", c.notes[0])                                                  # three days before the sprint end, to the deadline of 8 days
        self.assertIn("Retro old", c.notes[0])
        self.assertIn("python -m agent.cli dismiss --team m5r --key retro_pending:5", c.notes[0])

    def test_a_retro_page_in_the_window_clears_it_and_one_outside_does_not(self):
        self.assertEqual(runner.build_items("retro_pending", ctx([retro_page("Retro S5", "2026-12-08")])), [])        # before the end, inside the 3 days
        self.assertEqual(runner.build_items("retro_pending", ctx([retro_page("Retro S5", "2026-12-15")])), [])        # after the completion
        self.assertEqual(len(runner.build_items("retro_pending", ctx([retro_page("Retro S4", "2026-12-04")]))), 1)    # belongs to the sprint before
        self.assertEqual(len(runner.build_items("retro_pending", ctx([]))), 1)
        c = ctx([])
        runner.build_items("retro_pending", c)
        self.assertIn("No retro page was found", c.notes[0])

    def test_the_folders_landing_page_with_an_add_button_is_not_a_retro(self):
        landing = {"id": "9", "title": "Retrospectives", "category": "Retro", "when": date(2026, 12, 9),
                   "html": '<p><ac:macro ac:name="create-from-template"><ac:parameter ac:name="buttonLabel">Add Retrospective</ac:parameter></ac:macro></p>'}
        self.assertEqual(len(runner.build_items("retro_pending", ctx([landing]))), 1)

    def test_only_within_the_deadline_after_completion(self):
        self.assertEqual(len(runner.build_items("retro_pending", ctx([], today=date(2026, 12, 17)))), 1)                # day 8
        self.assertEqual(runner.build_items("retro_pending", ctx([], today=date(2026, 12, 18))), [])                    # day 9: past the window
        self.assertEqual(runner.build_items("retro_pending", ctx([], closed=())), [])                                   # no completed sprint
        self.assertEqual(len(runner.build_items("retro_pending", ctx([], today=date(2026, 12, 30), preview=True))), 1)  # a preview takes the latest

    def test_a_dismissed_reminder_is_not_built_but_a_preview_still_shows_it(self):
        gone = {"items": {"retro_pending:5": {"date": "2026-12-10", "reason": "retro was held offline"}}}
        self.assertEqual(runner.build_items("retro_pending", ctx([], dismissed=gone)), [])
        self.assertEqual(len(runner.build_items("retro_pending", ctx([], dismissed=gone, preview=True))), 1)
        self.assertEqual(len(runner.build_items("retro_pending", ctx([], dismissed={"items": {"retro_pending:4": {}}}))), 1)    # another sprint's dismissal

    def test_an_unreadable_minutes_page_is_a_problem_and_no_reminder_is_sent(self):
        c = ctx([])

        def boom():
            raise RuntimeError("fail https://secret.example.test/x?token=SECRET")
        c.mom_source = boom
        self.assertEqual(runner.build_items("retro_pending", c), [])
        self.assertTrue(c.problems and "Retro pending" in c.problems[0])
        self.assertNotIn("SECRET", c.problems[0])
        r = copy.deepcopy(RULES)
        r["mom_tracker"]["root_id"] = None
        c = ctx([], r=r)
        self.assertEqual(runner.build_items("retro_pending", c), [])
        self.assertIn("root_id is not set", c.problems[0])

    def test_it_is_off_without_evidence_required_and_is_wired_in_daily(self):
        r = copy.deepcopy(RULES)
        r["retro"]["evidence_required"] = False
        self.assertEqual(runner.build_items("retro_pending", ctx([], r=r)), [])
        self.assertIn("retro_pending", runner.SUPPORTED)
        self.assertEqual(teams_sender.JOB_NAMES["retro_pending"], "Retro Pending")
        stages, _ = teams_sender.stages_for("retro_pending", RULES["schedule"]["jobs"]["retro_pending"])
        self.assertEqual([(s["channel"], s["every_days"], s["max_posts"]) for s in stages], [("daily", 1, None)])


class DismissTest(unittest.TestCase):
    def test_add_check_remove_and_the_command_text(self):
        state = {"items": {}}
        self.assertFalse(dismiss.is_dismissed(state, "retro_pending:5"))
        dismiss.add(state, "retro_pending:5", date(2026, 12, 10), "x" * 500)
        self.assertTrue(dismiss.is_dismissed(state, "retro_pending:5"))
        self.assertEqual(len(state["items"]["retro_pending:5"]["reason"]), 200)
        self.assertTrue(dismiss.remove(state, "retro_pending:5"))
        self.assertFalse(dismiss.remove(state, "retro_pending:5"))
        self.assertEqual(dismiss.command("m5r", "retro_pending:5"), 'python -m agent.cli dismiss --team m5r --key retro_pending:5 --reason "<why>"')

    def test_the_record_survives_a_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "runs" / "dismissed.json"
            self.assertEqual(dismiss.load(path), {"items": {}})
            state = dismiss.load(path)
            dismiss.add(state, "retro_pending:5", date(2026, 12, 10), "held offline")
            dismiss.save(state, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["items"]["retro_pending:5"]["reason"], "held offline")
            self.assertTrue(dismiss.is_dismissed(dismiss.load(path), "retro_pending:5"))

    def test_the_command_dismisses_lists_and_restores_without_posting_anything(self):
        import argparse
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "dismissed.json"
            real = dismiss.STATE_FILE
            args = lambda **k: argparse.Namespace(team="m5r", key=k.get("key"), reason=k.get("reason"), undo=k.get("undo", False), list=k.get("list", False))   # noqa: E731
            with mock.patch.object(dismiss, "STATE_FILE", path), mock.patch.object(cli, "_save", return_value=("r", "a")), mock.patch.object(teams_sender, "send_posts") as sent:
                cli.run_dismiss(args(key="retro_pending:5", reason="held offline"))
                self.assertTrue(dismiss.is_dismissed(dismiss.load(), "retro_pending:5"))
                cli.run_dismiss(args(list=True))
                cli.run_dismiss(args(key="retro_pending:5", undo=True))
                self.assertFalse(dismiss.is_dismissed(dismiss.load(), "retro_pending:5"))
                with self.assertRaises(SystemExit):
                    cli.run_dismiss(args())                                           # no key and no --list
                sent.assert_not_called()
            self.assertEqual(dismiss.STATE_FILE, real)


if __name__ == "__main__":
    unittest.main()


class HighlightTest(unittest.TestCase):
    def test_a_cell_starting_with_the_marker_is_highlighted_and_the_marker_is_not_shown(self):
        from agent import teams_card
        plain, hot = teams_card._cell("ok"), teams_card._cell("!!Retro is pending")
        self.assertNotIn("color", plain["items"][0])
        self.assertEqual((hot["items"][0]["text"], hot["items"][0]["color"], hot["items"][0]["weight"]), ("Retro is pending", "Attention", "Bolder"))
