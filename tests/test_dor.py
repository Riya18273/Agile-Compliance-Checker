"""Definition of Ready rules: assignee, fix version, component, time before sprint, required sub-tasks. No network."""
import copy
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import checks
from agent.cli import render
from agent.jira import Issue, Sprint, first_sprint_tagging, normalise_issue
from agent.rules import DEFAULTS, KNOWN_DOR, dor_item, load_rules, validate_rules

NOW = datetime(2026, 12, 9, 9, 0)
TODAY = date(2026, 12, 9)
GOOD = "As a customer I want to pay by card so that I can finish checkout quickly.\nGiven a\nGiven b"
SPRINT = Sprint(1, "S1", "future", "goal", datetime(2026, 12, 14), datetime(2026, 12, 28))
EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"


def issue(key="K-1", **kw) -> Issue:
    base = dict(key=key, summary="s", type="Story", status="To Do", status_category="new", points=3, assignee="Ann",
                description=GOOD, ac_text="", updated=NOW, status_changed=NOW, flagged=False, labels=[], epic="E-1",
                links=[], fix_versions=["2.1.0"], components=["wallet"], subtask_types=["SDT", "TCC", "TCE"])
    base.update(kw)
    return Issue(**base)


def rules_with(*dor):
    r = copy.deepcopy(DEFAULTS)
    r["story"]["definition_of_ready"] = list(dor)
    return r


def run(iss, *dor):
    return [f for f in checks.check_planning(SPRINT, [iss], 30.0, rules_with(*dor), TODAY)]


def rule_names(findings):
    return sorted(f.rule for f in findings)


class SubtaskTypesAreNotStoriesTest(unittest.TestCase):
    def test_sdt_tcc_tce_issues_are_not_checked_as_stories(self):
        # Found on a live sprint: a sub-task of type SDT was reported as a story with no estimate or criteria.
        subs = [issue("K-%d" % n, type=t, points=None, description="", epic=None) for n, t in enumerate(("SDT", "TCC", "TCE"), 2)]
        found = checks.check_planning(SPRINT, [issue()] + subs, 30.0, rules_with("estimate_present", "assignee_present"), TODAY)
        self.assertEqual([f for f in found if f.issue_key in ("K-2", "K-3", "K-4")], [])


class RulesFileTest(unittest.TestCase):
    def test_example_file_loads_with_all_new_items(self):
        rules, _, _ = load_rules("x", EXAMPLE)
        dor = rules["story"]["definition_of_ready"]
        for name in ("assignee_present", "fix_version_present", "component_present",
                     "no_time_logged_before_sprint_tagging", "required_subtasks"):
            self.assertTrue(dor_item(dor, name)[0], name)
        self.assertEqual(dor_item(dor, "required_subtasks")[1]["types"], ["SDT", "TCC", "TCE"])
        self.assertEqual(dor_item(dor, "acceptance_criteria_min")[1], {"value": 2})

    def test_unknown_items_are_rejected_not_ignored(self):
        with self.assertRaises(ValueError) as ctx:
            validate_rules(rules_with("persona_or_description", "assignee not empty", {"made_up": 1}))
        self.assertIn("assignee not empty", str(ctx.exception))
        self.assertIn("made_up", str(ctx.exception))

    def test_every_default_item_is_known(self):
        validate_rules(DEFAULTS)
        self.assertTrue(set(DEFAULTS["story"]["definition_of_ready"][0:1]) <= KNOWN_DOR)

    def test_lookup_is_by_name_not_position(self):
        dor = [{"component_present": {"except_types": ["Epic"]}}, {"acceptance_criteria_min": 2}]
        self.assertEqual(dor_item(dor, "acceptance_criteria_min"), (True, {"value": 2}))
        self.assertEqual(dor_item(dor, "estimate_present"), (False, {}))
        # a mapping listed first used to crash the planning check with a KeyError
        self.assertEqual(rule_names(run(issue(), *dor)), [])

    def test_absent_acceptance_criteria_rule_is_not_enforced(self):
        weak = issue(description="x" * 30, ac_text="")
        self.assertNotIn("dor_acceptance_criteria", rule_names(run(weak, "persona_or_description")))
        self.assertIn("dor_acceptance_criteria", rule_names(run(weak, {"acceptance_criteria_min": 2})))


class SimpleRulesTest(unittest.TestCase):
    def test_assignee(self):
        self.assertEqual(rule_names(run(issue(assignee=None), "assignee_present")), ["dor_assignee"])
        self.assertEqual(run(issue(), "assignee_present"), [])
        self.assertEqual(run(issue(assignee=None), "persona_or_description"), [])  # not listed: not enforced

    def test_fix_version(self):
        self.assertEqual(rule_names(run(issue(fix_versions=[]), "fix_version_present")), ["dor_fix_version"])
        self.assertEqual(run(issue(), "fix_version_present"), [])

    def test_component_applies_to_stories_tasks_bugs_but_not_epics_or_subtasks(self):
        rule = {"component_present": {"except_types": ["Epic"]}}
        self.assertEqual(rule_names(run(issue(components=[]), rule)), ["dor_component"])
        self.assertEqual(rule_names(run(issue(type="Bug", components=[]), rule)), ["dor_component"])
        self.assertEqual(run(issue(type="Epic", components=[]), rule), [])
        self.assertEqual(run(issue(type="Sub-task", components=[]), rule), [])

    def test_component_exception_list_is_configurable(self):
        rule = {"component_present": {"except_types": ["Epic", "Bug"]}}
        self.assertEqual(run(issue(type="Bug", components=[]), rule), [])

    def test_required_subtasks_all_present(self):
        self.assertEqual(run(issue(), {"required_subtasks": {"types": ["SDT", "TCC", "TCE"]}}), [])

    def test_required_subtasks_missing_are_named_with_evidence(self):
        iss = issue(subtask_types=["SDT", "SDT", "Sub-task"])
        (f,) = run(iss, {"required_subtasks": {"types": ["SDT", "TCC", "TCE"], "applies_to": ["Story"]}})
        self.assertEqual(f.rule, "dor_required_subtasks")
        self.assertIn("TCC, TCE", f.evidence)
        self.assertIn("SDT x2", f.evidence)
        self.assertIn("Sub-task x1", f.evidence)

    def test_required_subtasks_ignore_other_types_and_case(self):
        rule = {"required_subtasks": {"types": ["SDT", "TCC", "TCE"]}}
        self.assertEqual(run(issue(type="Bug", subtask_types=[]), rule), [])
        self.assertEqual(run(issue(subtask_types=["sdt", "Tcc", "TCE"]), rule), [])
        self.assertEqual(rule_names(run(issue(subtask_types=[]), rule)), ["dor_required_subtasks"])

    def test_generic_subtask_type_does_not_count(self):
        # decided 2026-12-04: only the SDT, TCC and TCE issue types satisfy the rule
        rule = {"required_subtasks": {"types": ["SDT", "TCC", "TCE"]}}
        (f,) = run(issue(subtask_types=["Sub-task"] * 4), rule)
        self.assertIn("SDT, TCC, TCE", f.evidence)
        self.assertIn("Sub-task x4", f.evidence)


class NoQaExemptionTest(unittest.TestCase):
    RULE = {"required_subtasks": {"types": ["SDT", "TCC", "TCE"], "applies_to": ["Story"],
                                  "exempt_markers": ["no-qa"], "exempt_labels": ["no-qa"]}}

    def run_story(self, **kw):
        (f,) = run(issue(subtask_types=["SDT"], **kw), self.RULE)
        return f

    def test_title_markers_seen_in_the_real_project_are_exempt(self):
        for title in ("[NO-QA] Setup configuration for Claude", "Tenant Traversal Query Optimization [No-QA]",
                      "AlchemyValidateTransactionPostResponseExecutor Code [NO-QA]", "x [no qa]", "x [NO_QA]"):
            f = self.run_story(summary=title)
            self.assertTrue(f.waived and f.waived.startswith("exempt"), title)

    def test_exempt_story_is_visible_as_waived_and_not_counted_as_a_failure(self):
        f = self.run_story(summary="[NO-QA] Setup configuration")
        self.assertIn("title", f.waived)
        text = render("t", {}, [f])
        self.assertIn("Result: PASS", text)
        self.assertIn("1 waived", text)
        self.assertIn("Missing sub-task type(s): TCC, TCE", text)  # the gap is still shown, under Waived

    def test_label_exempts_too(self):
        f = self.run_story(summary="Plain title", labels=["No-QA"])
        self.assertEqual(f.waived, "exempt: label No-QA")

    def test_similar_text_is_not_an_exemption(self):
        # only a bracketed marker counts, so ordinary sentences that contain the words are not exempt
        for title in ("[QA] Cleanup activity", "Piano QA tuning", "Annoqa thing", "QA signoff", "No QA needed soon",
                      "Ensure no QA regressions", "NO-QA without brackets", "[Backend] no-qa-ish rename"):
            f = self.run_story(summary=title)
            self.assertIsNone(f.waived, title)

    def test_exemption_does_not_hide_other_rules(self):
        iss = issue(summary="[NO-QA] x", subtask_types=["SDT"], fix_versions=[])
        names = rule_names(run(iss, self.RULE, "fix_version_present"))
        self.assertEqual(names, ["dor_fix_version", "dor_required_subtasks"])
        live = [f for f in run(iss, self.RULE, "fix_version_present") if not f.waived]
        self.assertEqual([f.rule for f in live], ["dor_fix_version"])

    def test_exemption_is_configurable_and_can_be_switched_off(self):
        strict = {"required_subtasks": {"types": ["SDT", "TCC", "TCE"], "exempt_markers": [], "exempt_labels": []}}
        (f,) = run(issue(summary="[NO-QA] x", subtask_types=["SDT"]), strict)
        self.assertIsNone(f.waived)


class TimeBeforeSprintTest(unittest.TestCase):
    RULE = {"no_time_logged_before_sprint_tagging": {"basis": "started"}}

    def wl(self, started, created=None, hours=2):
        return {"started": started, "created": created or started, "seconds": hours * 3600}

    def test_time_logged_before_tagging_fails_with_evidence(self):
        iss = issue(first_sprint_tagged_at=datetime(2026, 12, 8), worklog_total=2,
                    worklogs=[self.wl(datetime(2026, 12, 1)), self.wl(datetime(2026, 12, 9))])
        (f,) = run(iss, self.RULE)
        self.assertEqual((f.rule, f.severity), ("dor_time_before_sprint", "fail"))
        self.assertIn("1 work log(s) started before", f.evidence)
        self.assertIn("2026-12-08", f.evidence)
        self.assertIn("2.0 h", f.evidence)

    def test_time_after_tagging_is_fine(self):
        iss = issue(first_sprint_tagged_at=datetime(2026, 12, 8), worklog_total=1, worklogs=[self.wl(datetime(2026, 12, 9))])
        self.assertEqual(run(iss, self.RULE), [])

    def test_nothing_logged_is_fine_even_without_a_tagging_date(self):
        self.assertEqual(run(issue(first_sprint_tagged_at=None), self.RULE), [])

    def test_missing_tagging_date_with_time_logged_is_info_not_a_guess(self):
        iss = issue(first_sprint_tagged_at=None, time_spent_seconds=3600, worklog_total=1, worklogs=[self.wl(datetime(2026, 12, 1))])
        (f,) = run(iss, self.RULE)
        self.assertEqual(f.severity, "info")
        self.assertIn("cannot check", f.evidence)

    def test_basis_created_uses_the_entry_date(self):
        iss = issue(first_sprint_tagged_at=datetime(2026, 12, 8), worklog_total=1,
                    worklogs=[self.wl(datetime(2026, 12, 1), created=datetime(2026, 12, 9))])
        self.assertEqual(len(run(iss, self.RULE)), 1)
        self.assertEqual(run(iss, {"no_time_logged_before_sprint_tagging": {"basis": "created"}}), [])

    def test_bad_basis_is_a_configuration_error(self):
        with self.assertRaises(ValueError):
            run(issue(), {"no_time_logged_before_sprint_tagging": {"basis": "never"}})

    def test_incomplete_worklog_list_is_flagged(self):
        iss = issue(first_sprint_tagged_at=datetime(2026, 12, 8), worklog_total=45, worklogs=[self.wl(datetime(2026, 12, 9))] * 20)
        (f,) = run(iss, self.RULE)
        self.assertEqual(f.severity, "info")
        self.assertIn("20 of 45", f.evidence)


class JiraNormaliseTest(unittest.TestCase):
    def raw(self, **fields):
        base = {"summary": "s", "issuetype": {"name": "Story"}, "status": {"name": "To Do", "statusCategory": {"key": "new"}},
                "updated": "2026-12-09T09:00:00.000+0000", "customfield_10016": 3}
        base.update(fields)
        return {"key": "K-1", "fields": base, "changelog": {"histories": []}}

    def cfg(self):
        return DEFAULTS["jira"]

    def test_fields_are_read(self):
        raw = self.raw(fixVersions=[{"name": "2.1.0"}], components=[{"name": "wallet"}], timespent=7200,
                       subtasks=[{"fields": {"issuetype": {"name": "SDT"}}}, {"fields": {"issuetype": {"name": "TCC"}}}],
                       worklog={"total": 1, "worklogs": [{"started": "2026-12-01T09:00:00.000+0000",
                                                          "created": "2026-12-02T10:00:00.000+0000", "timeSpentSeconds": 7200}]})
        i = normalise_issue(raw, self.cfg())
        self.assertEqual((i.fix_versions, i.components, i.time_spent_seconds), (["2.1.0"], ["wallet"], 7200))
        self.assertEqual(i.subtask_types, ["SDT", "TCC"])
        self.assertEqual(i.worklog_total, 1)
        self.assertEqual(i.worklogs[0]["started"], datetime(2026, 12, 1, 9, 0))
        self.assertEqual(i.worklogs[0]["seconds"], 7200)

    def test_missing_fields_become_empty_not_errors(self):
        i = normalise_issue(self.raw(), self.cfg())
        self.assertEqual((i.fix_versions, i.components, i.subtask_types, i.worklogs, i.worklog_total), ([], [], [], [], 0))
        self.assertIsNone(i.first_sprint_tagged_at)

    def test_first_sprint_tagging_is_the_first_sprint_ever(self):
        raw = self.raw()
        raw["changelog"]["histories"] = [
            {"created": "2026-12-05T10:00:00.000+0000", "items": [{"field": "Sprint", "from": "", "to": "11"}]},
            {"created": "2026-11-20T10:00:00.000+0000", "items": [{"field": "status"}, {"field": "Sprint", "from": "", "to": "10"}]},
            {"created": "2026-12-06T10:00:00.000+0000", "items": [{"field": "Sprint", "from": "11", "to": "11, 12"}]},
        ]
        self.assertEqual(first_sprint_tagging(raw), datetime(2026, 11, 20, 10, 0))

    def test_removal_from_a_sprint_is_not_a_tagging(self):
        raw = self.raw()
        raw["changelog"]["histories"] = [{"created": "2026-12-05T10:00:00.000+0000", "items": [{"field": "Sprint", "from": "11", "to": ""}]}]
        self.assertIsNone(first_sprint_tagging(raw))


if __name__ == "__main__":
    unittest.main()
