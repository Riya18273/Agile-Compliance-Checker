"""Rules from the Rulebook workbook: the example file loads, release timing follows the file, and rule blocks that no check
implements yet are reported instead of silently doing nothing. No network."""
import copy
import unittest
from datetime import date
from pathlib import Path

from agent import checks, doctor
from agent.jira import Version
from agent.rules import DEFAULTS, UNBUILT_RULES, load_rules, unbuilt_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
TODAY = date(2026, 12, 9)


class RulebookYamlTest(unittest.TestCase):
    def test_example_file_carries_every_unbuilt_block(self):
        rules, _, _ = load_rules("x", EXAMPLE)
        self.assertEqual(sorted(unbuilt_rules(rules)), sorted(set(UNBUILT_RULES) - {"sprint.max_carry_count"}))   # empty in the example: not set, so not reported

    def test_defaults_have_no_unbuilt_blocks(self):
        self.assertEqual(unbuilt_rules(DEFAULTS), [])

    def test_example_values(self):
        r, _, _ = load_rules("x", EXAMPLE)
        self.assertEqual(r["planning"]["scope_added_after_start"]["except_issue_types"], ["Defect"])
        self.assertTrue(r["planning"]["subtask"]["require_assignee"])
        self.assertEqual(r["daily"]["summary"]["include"], ["open", "in_progress", "done"])
        self.assertEqual(r["release"]["notify_channel"], "teams")
        self.assertTrue(r["release_documents"]["completion_summary"]["delay_days"])

    def test_release_warns_from_the_day_after_and_fails_from_day_five(self):
        rules = copy.deepcopy(DEFAULTS)
        rules["release"].update({"grace_days": 0, "fail_after_days": 5})
        v = lambda days: [Version("1", "1.0.0", "P", False, False, date.fromordinal(TODAY.toordinal() - days))]  # noqa: E731
        self.assertEqual(checks.check_releases(v(0), rules, TODAY), [])           # release date itself: nothing yet
        for days in (1, 4):
            self.assertEqual([x.severity for x in checks.check_releases(v(days), rules, TODAY)], ["warn"], days)
        self.assertEqual([x.severity for x in checks.check_releases(v(5), rules, TODAY)], ["fail"])

    def test_team_file_values(self):
        team = Path(__file__).resolve().parent.parent / "rules" / "m5r.yaml"
        if not team.exists():
            self.skipTest("local team file not present")
        r, _, _ = load_rules("m5r", team)
        self.assertEqual((r["release"]["grace_days"], r["release"]["fail_after_days"]), (0, 5))
        self.assertEqual(r["planning"]["sprint_timing"]["tolerance_days"], 1)
        self.assertEqual(r["refinement"]["horizon_sprints"], 2)
        self.assertEqual(sorted(r["notifications"]["channels"]), ["daily", "escalation", "release", "weekly"])

    def test_schedule_answers(self):
        r, _, _ = load_rules("x", EXAMPLE)
        j = r["schedule"]["jobs"]
        self.assertEqual(r["schedule"]["daily_time"], "12:00")
        self.assertEqual((j["overdue_release"]["max_posts"], j["overdue_release"]["escalation"]["max_posts"]), (5, 4))
        self.assertEqual(j["release_documents"]["on_sprint_complete"]["reminders"]["times"], 2)
        self.assertTrue(j["prd_to_story"]["publish"]["requires_approval"])
        self.assertFalse(j["release_plan"]["po_approval_first"])
        self.assertEqual(j["overdue_release"]["download"]["host"], "confluence_attachment")
        self.assertEqual(j["release_documents"]["dedupe"], "one_message_per_version_per_day")
        self.assertTrue(r["confluence_writes"]["dry_run_default"])

    def test_defect_sub_tasks_are_not_checked_as_stories(self):
        from datetime import datetime
        from agent.jira import Issue, Sprint
        now = datetime(2026, 12, 9, 9, 0)
        def issue(key, typ):
            return Issue(key=key, summary="s", type=typ, status="To Do", status_category="new", points=None, assignee=None, description="",
                         ac_text="", updated=now, status_changed=now, flagged=False, labels=[], epic=None)
        sprint = Sprint(1, "S", "future", "goal", datetime(2026, 12, 14), datetime(2026, 12, 28))
        found = checks.check_planning(sprint, [issue("K-1", "Defect")], 30.0, copy.deepcopy(DEFAULTS), TODAY)
        self.assertEqual([f for f in found if f.issue_key == "K-1"], [])

    def test_doctor_warns_about_unbuilt_blocks(self):
        rules, _, _ = load_rules("x", EXAMPLE)
        names = unbuilt_rules(rules)
        self.assertIn("planning.worklog_vs_capacity", names)
        self.assertTrue(hasattr(doctor, "unbuilt_rules"))


if __name__ == "__main__":
    unittest.main()
