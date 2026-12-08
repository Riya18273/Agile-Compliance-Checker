"""Sub-task rules, open defects at sprint end, duplicate titles, patch dated before its base release, the release-documents watch list and the daily summary groups.
Pure checks first, then through the runner with a fake Jira. Nothing touches the network."""
import copy
import json
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from agent import checks, runner
from agent.jira import Issue, Sprint, Version
from agent.rules import UNBUILT_RULES, load_rules, unbuilt_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 12, 0)


def issue(key, typ="Story", cat="new", assignee="A", title=None, spent=None):
    return Issue(key=key, summary=title or f"Title of {key}", type=typ, status="x", status_category=cat, points=3, assignee=assignee, description="x" * 40,
                 ac_text="", updated=NOW, status_changed=NOW, flagged=False, labels=[], epic="E-1", fix_versions=["1"], components=["c"],
                 subtask_types=["SDT", "TCC", "TCE"], time_spent_seconds=spent)


def sprint(end="2026-12-09"):
    return Sprint(1, "S1", "active", "", datetime(2026, 11, 25), datetime.fromisoformat(end))


class SubtaskTest(unittest.TestCase):
    def test_sub_tasks_of_every_kind_need_an_assignee_stories_are_not_this_rule(self):
        issues = [issue("A-1", "SDT", assignee=None), issue("A-2", "TCC", assignee=None), issue("A-3", "TCE", assignee=None), issue("A-4", "Sub-task", assignee=None),
                  issue("A-5", "Defect", assignee=None), issue("A-6", "SDT"), issue("A-7", "Story", assignee=None)]
        f = [x for x in checks.check_subtasks(issues, RULES, TODAY) if x.rule == "subtask_unassigned"]
        self.assertEqual(sorted(x.issue_key for x in f), ["A-1", "A-2", "A-3", "A-4", "A-5"])
        self.assertTrue(all(x.severity == "warn" for x in f))
        self.assertIn("Sub-task A-1 has no assignee", f[0].evidence)

    def test_a_finished_sub_task_needs_time_logged(self):
        issues = [issue("A-1", "SDT", cat="done"), issue("A-2", "SDT", cat="done", spent=3600), issue("A-3", "SDT", cat="indeterminate"), issue("A-4", "Story", cat="done")]
        f = [x for x in checks.check_subtasks(issues, RULES, TODAY) if x.rule == "subtask_done_without_time"]
        self.assertEqual([x.issue_key for x in f], ["A-1"])

    def test_each_part_can_be_switched_off_and_the_block_can_be_absent(self):
        rules = copy.deepcopy(RULES)
        rules["planning"]["subtask"] = {"require_assignee": False, "warn_done_without_worklog": True}
        issues = [issue("A-1", "SDT", assignee=None, cat="done")]
        self.assertEqual([x.rule for x in checks.check_subtasks(issues, rules, TODAY)], ["subtask_done_without_time"])
        del rules["planning"]["subtask"]
        self.assertEqual(checks.check_subtasks(issues, rules, TODAY), [])

    def test_a_waiver_applies(self):
        rules = copy.deepcopy(RULES)
        rules["waivers"] = [{"rule": "subtask_unassigned", "issue": "A-1", "reason": "being assigned", "until": "2026-12-31"}]
        f = checks.check_subtasks([issue("A-1", "SDT", assignee=None)], rules, TODAY)
        self.assertEqual(f[0].waived, "being assigned")


class OpenDefectTest(unittest.TestCase):
    def test_open_defects_warn_in_the_last_days_and_after_the_end(self):
        issues = [issue("D-1", "Defect"), issue("D-2", "Defect", cat="done"), issue("S-1", "Story"), issue("D-3", "Defect", cat="indeterminate")]
        f = checks.check_open_defects(sprint("2026-12-09"), issues, RULES, TODAY)           # ends tomorrow
        self.assertEqual([x.issue_key for x in f], ["D-1", "D-3"])
        self.assertIn("the sprint ends on 2026-12-09", f[0].evidence)
        late = checks.check_open_defects(sprint("2026-12-01"), issues, RULES, TODAY)
        self.assertIn("ended on 2026-12-01", late[0].evidence)

    def test_nothing_early_in_the_sprint(self):
        self.assertEqual(checks.check_open_defects(sprint("2026-12-20"), [issue("D-1", "Defect")], RULES, TODAY), [])
        self.assertEqual(checks.check_open_defects(sprint("2026-12-11"), [issue("D-1", "Defect")], RULES, TODAY), [])       # three days left, the window is two

    def test_the_window_the_severity_and_the_types_come_from_the_rules(self):
        rules = copy.deepcopy(RULES)
        rules["planning"]["open_defects_at_sprint_end"].update({"days_before_end": 5, "severity": "fail", "issue_types": ["Bug"]})
        f = checks.check_open_defects(sprint("2026-12-12"), [issue("B-1", "Bug"), issue("D-1", "Defect")], rules, TODAY)
        self.assertEqual([(x.issue_key, x.severity) for x in f], [("B-1", "fail")])

    def test_no_block_no_sprint_no_end_means_no_findings(self):
        rules = copy.deepcopy(RULES)
        self.assertEqual(checks.check_open_defects(None, [issue("D-1", "Defect")], rules, TODAY), [])
        self.assertEqual(checks.check_open_defects(Sprint(1, "S", "active", "", None, None), [issue("D-1", "Defect")], rules, TODAY), [])
        del rules["planning"]["open_defects_at_sprint_end"]
        self.assertEqual(checks.check_open_defects(sprint(), [issue("D-1", "Defect")], rules, TODAY), [])


class DuplicateTitleTest(unittest.TestCase):
    def test_titles_match_ignoring_case_spacing_and_punctuation(self):
        issues = [issue("A-1", title="US 22.0 [Front End] - Web - My Target Detail screen"), issue("A-2", title="us 22.0 front end web my   target detail SCREEN!"),
                  issue("A-3", title="Something else entirely")]
        f = checks.check_duplicate_titles(issues, RULES, TODAY)
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0].rule, f[0].severity, f[0].issue_key), ("duplicate_title", "warn", "A-1"))
        self.assertIn("A-1, A-2 share the title", f[0].evidence)

    def test_three_way_groups_epics_sub_tasks_and_short_titles_are_handled(self):
        issues = [issue("A-1", title="Same title here"), issue("A-2", title="Same title here"), issue("A-3", title="Same title here"),
                  issue("E-1", "Epic", title="Same title here"), issue("S-1", "SDT", title="Same title here"),
                  issue("T-1", title="TBD"), issue("T-2", title="tbd")]
        f = checks.check_duplicate_titles(issues, RULES, TODAY)
        self.assertEqual(len(f), 1)
        self.assertIn("A-1, A-2, A-3", f[0].evidence)
        self.assertNotIn("E-1", f[0].evidence)

    def test_off_by_default_in_the_rules_and_the_same_issue_twice_is_not_a_duplicate(self):
        rules = copy.deepcopy(RULES)
        issues = [issue("A-1", title="Same title here"), issue("A-1", title="Same title here")]
        self.assertEqual(checks.check_duplicate_titles(issues, rules, TODAY), [])
        rules["sprint"]["duplicate_titles"] = False
        self.assertEqual(checks.check_duplicate_titles([issue("A-1", title="Same title here"), issue("A-2", title="Same title here")], rules, TODAY), [])


def v(name, d, released=False, archived=False, project="P"):
    return Version("1", name, project, released, archived, date.fromisoformat(d) if d else None)


class PatchBaseTest(unittest.TestCase):
    def test_a_patch_dated_before_its_base_release_is_flagged(self):
        f = checks.check_version_dates([v("5.1.11", "2026-05-12", True), v("5.1.11-Patch1", "2026-04-15")], RULES, TODAY)
        self.assertEqual([(x.rule, x.severity, x.issue_key) for x in f], [("patch_before_base", "warn", "P:5.1.11-Patch1")])
        self.assertIn("27 days before its base release 5.1.11 (2026-05-12)", f[0].evidence)

    def test_naming_variants_are_recognised(self):
        base = v("5.1.7", "2026-06-01")
        for name in ("5.1.7-Patch-12", "5.1.7 - Patch14", "5.1.7 Patch", "5.1.7-Patch3", "5.1.7_patch2"):
            self.assertEqual(len(checks.check_version_dates([base, v(name, "2026-05-01")], RULES, TODAY)), 1, name)

    def test_nothing_is_flagged_when_the_dates_are_fine_or_missing(self):
        base = v("5.1.7", "2026-06-01")
        self.assertEqual(checks.check_version_dates([base, v("5.1.7-Patch1", "2026-06-01")], RULES, TODAY), [])      # same day is fine
        self.assertEqual(checks.check_version_dates([base, v("5.1.7-Patch1", "2026-07-01")], RULES, TODAY), [])
        self.assertEqual(checks.check_version_dates([base, v("5.1.7-Patch1", None)], RULES, TODAY), [])
        self.assertEqual(checks.check_version_dates([v("5.1.7", None), v("5.1.7-Patch1", "2026-05-01")], RULES, TODAY), [])

    def test_a_longer_version_number_is_not_mistaken_for_the_base(self):
        # 5.1.1-Patch1 belongs to 5.1.1, not to 5.1.10
        self.assertEqual(checks.check_version_dates([v("5.1.10", "2026-06-01"), v("5.1.1-Patch1", "2026-05-01")], RULES, TODAY), [])

    def test_archived_versions_and_other_names_are_ignored_and_the_rule_can_be_off(self):
        self.assertEqual(checks.check_version_dates([v("5.1.7", "2026-06-01"), v("5.1.7-Patch1", "2026-05-01", archived=True)], RULES, TODAY), [])
        self.assertEqual(checks.check_version_dates([v("5.1.7", "2026-06-01"), v("5.1.7-hotfix", "2026-05-01")], RULES, TODAY), [])
        rules = copy.deepcopy(RULES)
        rules["sprint"]["patch_before_base"] = False
        self.assertEqual(checks.check_version_dates([v("5.1.7", "2026-06-01"), v("5.1.7-Patch1", "2026-05-01")], rules, TODAY), [])


class FakeJira:
    def __init__(self, sprint_issues=None, backlog=None, versions=None):
        self._issues = sprint_issues if sprint_issues is not None else [issue("AB-1", "Story", cat="indeterminate"), issue("AB-2", "SDT", assignee=None), issue("AB-3", "Defect")]
        self.backlog = backlog if backlog is not None else [issue("AB-10", title="Same title here"), issue("AB-11", title="same TITLE here")]
        self._versions = versions if versions is not None else [v("5.1.11", "2026-05-12", True, project="AB"), v("5.1.11-Patch1", "2026-04-15", project="AB")]
        self.jql = None

    def sprints(self, board, state):
        return [sprint("2026-12-09")] if state == "active" else []

    def sprint_issues(self, sprint_id, cfg):
        return self._issues

    def backlog_issues(self, board, cfg, jql, limit=300):
        self.jql = jql
        return self.backlog[:limit]

    def versions(self, project):
        return self._versions


def ctx(jira=None, rules=None):
    return runner.Context(jira or FakeJira(), rules or RULES, 1, "AB", TODAY, NOW, doc_pages=lambda: [])


class RunnerTest(unittest.TestCase):
    def test_sub_task_and_defect_findings_join_the_daily_needs_attention_table(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            item = runner.build_items("daily_scrum_updates", ctx())[0]
        rows = {r[0]: r for r in item["tables"][0]["rows"]}
        self.assertIn("AB-2", rows)                                          # the unassigned sub-task
        self.assertIn("has no assignee", rows["AB-2"][2])
        self.assertIn("AB-3", rows)                                          # the open defect near the sprint end
        self.assertIn("still open and the sprint ends on 2026-12-09", rows["AB-3"][2])
        self.assertEqual(rows["AB-2"][1], "Title of AB-2")

    def test_the_daily_groups_follow_the_summary_setting(self):
        rules = copy.deepcopy(RULES)
        rules["daily"]["summary"]["include"] = ["open", "done"]
        item = runner.build_items("daily_scrum_updates", ctx(rules=rules))[0]
        self.assertEqual([r[0] for r in item["rows_table"]], ["Open (not started)", "Done"])
        item = runner.build_items("daily_scrum_updates", ctx())[0]
        self.assertEqual(len(item["rows_table"]), 3)

    def test_the_hygiene_job_lists_duplicates_and_patch_dates_as_one_weekly_table(self):
        with mock.patch.dict("os.environ", {"JIRA_BASE_URL": "https://j.example.test"}, clear=True):
            items = runner.build_items("hygiene_watch", ctx())
        self.assertEqual([i["row"][0] for i in items], ["Patch dated before its base release", "Duplicate title"])      # the few release findings come first
        patch, dup = items
        self.assertEqual(dup["columns"], ["Check", "Items", "What we found"])
        self.assertIn("[AB-10](https://j.example.test/browse/AB-10)", dup["row"][1])
        self.assertIn("[AB-11](https://j.example.test/browse/AB-11)", dup["row"][1])
        self.assertIn("5.1.11-Patch1", patch["row"][1])
        self.assertEqual(dup["key"], "AB-10:duplicate_title")                 # a stable key: the weekly ladder counts per finding
        titles = [a["title"] for a in dup["actions"]]
        self.assertEqual(titles, ["Open the 2 items with duplicate titles in Jira", "Open the releases page in Jira"])

    def test_the_hygiene_job_compares_the_sprint_and_the_open_backlog_and_posts_weekly_to_the_weekly_channel(self):
        j = FakeJira(sprint_issues=[issue("AB-1", title="Same title here")], backlog=[issue("AB-9", title="Same title here")], versions=[])
        items = runner.build_items("hygiene_watch", ctx(j))
        self.assertEqual(len(items), 1)
        self.assertIn("AB-1, AB-9", items[0]["row"][2])
        self.assertIn("statusCategory != Done", j.jql)
        from agent import teams_sender as ts
        posts = ts.plan_posts(items, RULES, {}, TODAY)
        self.assertEqual([p.channel for p in posts], ["weekly"])
        again = {"hygiene_watch:AB-1:duplicate_title": {"first": "2026-12-08", "posts": [{"stage": 0, "channel": "weekly", "date": "2026-12-08"}]}}
        self.assertEqual(ts.plan_posts(items, RULES, again, date(2026, 12, 10)), [])            # not again within the week
        self.assertEqual(len(ts.plan_posts(items, RULES, again, date(2026, 12, 15))), 1)        # and again after seven days if unresolved

    def test_a_long_list_is_cut_to_the_limit_with_a_note_and_a_button_for_everything(self):
        backlog = [issue(f"AB-{100 + i}", title=f"Duplicated story number {i // 2}") for i in range(40)]            # 20 duplicate groups
        with mock.patch.dict("os.environ", {"JIRA_BASE_URL": "https://j.example.test"}, clear=True):
            items = runner.build_items("hygiene_watch", ctx(FakeJira(sprint_issues=[], backlog=backlog)))
        self.assertEqual(len(items), 10)
        self.assertEqual(items[0]["row"][0], "Patch dated before its base release")          # the release finding stays at the top
        self.assertIn("21 things to tidy up; the first 10 are listed", items[0]["text"])
        self.assertEqual(items[0]["actions"][0]["title"], "Open the 40 items with duplicate titles in Jira")

    def test_the_limit_comes_from_the_rules(self):
        rules = copy.deepcopy(RULES)
        rules["schedule"]["jobs"]["hygiene_watch"]["max_rows"] = 2
        backlog = [issue(f"AB-{100 + i}", title=f"Duplicated story number {i // 2}") for i in range(10)]
        self.assertEqual(len(runner.build_items("hygiene_watch", ctx(FakeJira(sprint_issues=[], backlog=backlog), rules))), 2)

    def test_a_clean_backlog_and_versions_post_nothing(self):
        self.assertEqual(runner.build_items("hygiene_watch", ctx(FakeJira(backlog=[], versions=[v("1.0.0", "2026-05-01", True, project="AB")]))), [])

    def test_a_waived_finding_is_not_posted(self):
        rules = copy.deepcopy(RULES)
        rules["waivers"] = [{"rule": "patch_before_base", "issue": "AB:5.1.11-Patch1", "reason": "known", "until": "2026-12-31"}]
        items = runner.build_items("hygiene_watch", ctx(rules=rules))
        self.assertEqual([i["row"][0] for i in items], ["Duplicate title"])

    def test_the_release_documents_card_marks_the_watch_list(self):
        from agent import release_docs as rd
        required = [r["name"] for r in RULES["release_documents"]["required"]]
        index = [rd.DocPage(str(i), n, "page", None) for i, n in enumerate(required, 1)]
        rules = copy.deepcopy(RULES)
        rules["release_documents"].update({"index_root_id": "", "release_name_pattern": r"^\d+\.\d+\.\d+$", "warn_if_missing": ["QA - App Security Reports", "Release Notes"]})
        j = FakeJira()
        c = runner.Context(j, rules, 1, "AB", TODAY, NOW, doc_pages=lambda: index)
        c.preview = True
        row = runner.build_items("release_documents", c)[0]
        self.assertEqual(row["columns"][-1], "On the watch list")
        self.assertEqual(row["row"][-1], "QA - App Security Reports, Release Notes")


class RegistryTest(unittest.TestCase):
    def test_the_six_rule_blocks_are_no_longer_listed_as_unbuilt(self):
        for name in ("planning.subtask", "planning.open_defects_at_sprint_end", "release_documents.warn_if_missing", "daily.summary", "sprint.patch_before_base", "sprint.duplicate_titles"):
            self.assertNotIn(name, UNBUILT_RULES)
            self.assertNotIn(name, unbuilt_rules(RULES))

    def test_the_job_is_supported(self):
        self.assertIn("hygiene_watch", runner.SUPPORTED)


if __name__ == "__main__":
    unittest.main()
