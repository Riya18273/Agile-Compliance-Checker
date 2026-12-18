"""QA compliance checks: pure functions. Issues and rules in, findings out. Read-only; no model.

It follows the project's own QA model: every story has test sub-tasks (TCC = Test Case Creation, TCE = Test Case Execution), a story marked
[NO-QA] (or labelled no-qa) is exempt and shown as waived, defects are the issue types in jira.defect_issue_types, and waivers come from the
team rules (waivers: rule + issue + until). The project's own helpers are used for the exemption marker, the waivers, the acceptance
criteria count and the Finding class, so a waiver or an exemption means the same here as in the sprint planning check.

The settings are the team rules' `qa:` block. Every one has a default below, so the checks run without it.
Nothing here names a person: evidence quotes issue keys, statuses and counts only.
"""
from __future__ import annotations

from datetime import date

import agent_bridge

DEFAULTS = {
    "scope": "last_closed",            # last_closed: the sprint that was completed most recently. active: the sprint that is running now.
    "story_types": ["Story"],
    "test_subtask_types": ["TCC", "TCE"],
    "min_acceptance_criteria": None,   # None: use the Definition of Ready's acceptance_criteria_min, else 2
    "defect_link_types": [],           # link type names whose far end counts as a defect, besides defects found in the same sprint
    "defect_min_description_chars": 20,
    "open_defect_severity": "warn",
    "open_defect_days_before_end": 2,  # active scope only: from this many days before the sprint ends
    "waiver_share_warn_pct": 20,       # warn when more than this share of the stories is exempt
    "max_rows": 12,                    # rows in the Teams card; the full list is in the report
    "post_when": "findings",           # findings: post only when something is found. always: post a pass as well
    "disabled": [],                    # rule names to switch off, e.g. [qa_testability_ac]
}

RULES = {   # rule -> (label for the summary table, what it counts)
    "qa_missing_test_subtasks": ("Test sub-tasks present", "stories"),
    "qa_done_with_open_test_subtasks": ("Done stories: tests finished", "done stories"),
    "qa_done_with_open_defect": ("Done stories: no open defect", "done stories"),
    "qa_testability_ac": ("Acceptance criteria to test against", "stories"),
    "qa_defect_no_repro": ("Defects: description to reproduce", "defects"),
    "qa_defect_unassigned": ("Defects: open ones have an owner", "defects"),
    "qa_defect_untraced": ("Defects: linked to a story", "defects"),
    "qa_open_defect_at_sprint_end": ("Defects: none left open at sprint end", "defects"),
    "qa_test_subtask_unassigned": ("Test sub-tasks: assigned", "test sub-tasks"),
    "qa_test_subtask_done_without_time": ("Test sub-tasks: time logged when done", "test sub-tasks"),
    "qa_waiver_share": ("NO-QA exemptions within limit", "stories"),
}


def config(rules: dict) -> dict:
    return {**DEFAULTS, **(rules.get("qa") or {})}


def _lower(xs):
    return {str(x).lower() for x in xs or []}


def _min_ac(rules: dict, cfg: dict) -> int:
    if cfg.get("min_acceptance_criteria") is not None:
        return int(cfg["min_acceptance_criteria"])
    on, c = agent_bridge.module("rules").dor_item(rules["story"].get("definition_of_ready", []) or [], "acceptance_criteria_min")
    return int(c.get("value", 2)) if on else 2


def _exempt_cfg(rules: dict, cfg: dict) -> dict:
    _, sub = agent_bridge.module("rules").dor_item(rules["story"].get("definition_of_ready", []) or [], "required_subtasks")
    pick = lambda k: cfg.get(k) or sub.get(k) or ["no-qa"]      # noqa: E731  (the QA block wins, then the project's required_subtasks item, then no-qa)
    return {"exempt_markers": pick("exempt_markers"), "exempt_labels": pick("exempt_labels")}


def run_checks(sprint, issues: list, rules: dict, today: date, scope: str) -> dict:
    """The findings for one sprint, with a per-check summary. `issues` are the project's Issue objects, sub-tasks included.
    Returns {findings: [dict], summary: [dict], counts: {...}, verdict, exempt: [key], cannot_check: [key]}."""
    checks = agent_bridge.module("checks")
    cfg = config(rules)
    off = set(cfg["disabled"])
    story_types, test_types = _lower(cfg["story_types"]), _lower(cfg["test_subtask_types"])
    defect_types = _lower((rules.get("jira") or {}).get("defect_issue_types") or ["Defect"])
    done = lambda i: i.status_category == "done"        # noqa: E731
    by_key = {i.key: i for i in issues}
    tests = [i for i in issues if i.type.lower() in test_types]
    defects = [i for i in issues if i.type.lower() in defect_types]
    stories = [i for i in issues if i.type.lower() in story_types]
    subs_of: dict[str, list] = {}
    for t in tests:
        if t.parent:
            subs_of.setdefault(t.parent, []).append(t)
    ex_cfg = _exempt_cfg(rules, cfg)
    exempt = {s.key: checks._exemption(s, ex_cfg) for s in stories}
    covered = [s for s in stories if not exempt[s.key]]
    covered_done = [s for s in covered if done(s)]
    closed_scope = scope == "last_closed"
    out: list = []
    seen = {r: 0 for r in RULES}                 # how many items each check looked at
    cannot_check: list[str] = []

    def add(rule, severity, key, evidence, fix):
        if rule not in off:
            out.append(checks._waive(checks.Finding(rule, severity, key, evidence, fix), rules, today))

    # ---- stories
    seen["qa_missing_test_subtasks"] = len(covered)
    for s in covered:
        have = _lower(s.subtask_types) | {t.type.lower() for t in subs_of.get(s.key, [])}
        missing = [t for t in cfg["test_subtask_types"] if t.lower() not in have]
        if missing:
            sev = "fail" if (closed_scope or done(s)) else "warn"
            add("qa_missing_test_subtasks", sev, s.key, f"{s.key} ({s.status}) is missing the {' and '.join(missing)} sub-task{'s' if len(missing) > 1 else ''}", f"Add {' and '.join(missing)}, or mark the story [NO-QA] with a reason")
    seen["qa_done_with_open_test_subtasks"] = len(covered_done)
    seen["qa_done_with_open_defect"] = len(covered_done)
    for s in covered_done:
        subs = subs_of.get(s.key, [])
        declared = _lower(s.subtask_types) & test_types
        unread = [t for t in declared if t not in {x.type.lower() for x in subs}]
        open_subs = [t for t in subs if not done(t)]
        if open_subs:
            add("qa_done_with_open_test_subtasks", "fail", s.key, f"{s.key} is done but " + ", ".join(f"{t.type} {t.key} is {t.status}" for t in open_subs),
                "Finish the tests, or reopen the story")
        if unread:
            cannot_check.append(s.key)
            add("qa_done_with_open_test_subtasks", "info", s.key, f"{s.key} has {', '.join(sorted(u.upper() for u in unread))} but the sub-task was not read, so its status could not be checked", "Read the sub-tasks of this story")
        bad = []
        for lk in s.links or []:
            far = by_key.get(lk.get("key"))
            is_defect = (far is not None and far.type.lower() in defect_types) or str(lk.get("type", "")).lower() in _lower(cfg["defect_link_types"])
            cat = far.status_category if far is not None else lk.get("status_category")
            if is_defect and cat != "done":
                bad.append(lk.get("key"))
        if bad:
            add("qa_done_with_open_defect", "fail", s.key, f"{s.key} is done while {', '.join(sorted(set(bad)))} (defect) is still open", "Fix the defect, or reopen the story")
    seen["qa_testability_ac"] = len(covered)
    need = _min_ac(rules, cfg)
    for s in covered:
        n = checks.count_criteria(s)
        if n < need:
            add("qa_testability_ac", "warn", s.key, f"{s.key} has {n} acceptance {'criterion' if n == 1 else 'criteria'}; QA needs {need} to write tests", "Add Given/When/Then criteria, including a negative case")
    # ---- exemptions
    seen["qa_waiver_share"] = len(stories)
    if stories:
        pct = 100 * sum(1 for v in exempt.values() if v) / len(stories)
        if pct > float(cfg["waiver_share_warn_pct"]):
            add("qa_waiver_share", "warn", None, f"{sum(1 for v in exempt.values() if v)} of {len(stories)} stories ({pct:.0f}%) are exempt from QA (limit {cfg['waiver_share_warn_pct']}%)", "Review the NO-QA exemptions")
    # ---- defects
    seen["qa_defect_no_repro"] = seen["qa_defect_untraced"] = seen["qa_open_defect_at_sprint_end"] = len(defects)
    seen["qa_defect_unassigned"] = sum(1 for d in defects if not done(d))
    min_chars = int(cfg["defect_min_description_chars"])
    left = (sprint.end.date() - today).days if sprint and sprint.end else None
    for d in defects:
        if len((d.description or "").strip()) < min_chars:
            add("qa_defect_no_repro", "warn", d.key, f"{d.key} has a description of under {min_chars} characters: it cannot be reproduced from it", "Add the steps, the expected result and the actual result")
        if not done(d) and not d.assignee:
            add("qa_defect_unassigned", "warn", d.key, f"{d.key} is open and has no assignee", "Assign the defect")
        if not d.parent and not d.links:
            add("qa_defect_untraced", "warn", d.key, f"{d.key} is not linked to a story or parent", "Link it to the story it was found in")
        late = closed_scope or (left is not None and left <= int(cfg["open_defect_days_before_end"]))
        if not done(d) and late:
            when = f"the sprint ended on {sprint.end.date().isoformat()}" if closed_scope and sprint and sprint.end else (f"the sprint ends on {sprint.end.date().isoformat()}" if sprint and sprint.end else "the sprint is ending")
            add("qa_open_defect_at_sprint_end", cfg["open_defect_severity"], d.key, f"{d.key} is still open and {when}", "Fix it, or move it out of the sprint and say why")
    # ---- test sub-tasks
    seen["qa_test_subtask_unassigned"] = len(tests)
    seen["qa_test_subtask_done_without_time"] = sum(1 for t in tests if done(t))
    for t in tests:
        if not t.assignee:
            add("qa_test_subtask_unassigned", "warn", t.key, f"{t.type} {t.key} has no assignee", "Assign the test sub-task")
        if done(t) and not t.time_spent_seconds:
            add("qa_test_subtask_done_without_time", "warn", t.key, f"{t.type} {t.key} is done with no time logged", "Log the time that was spent")

    # ---- summary and verdict
    summary = []
    for rule, (label, unit) in RULES.items():
        if rule in off:
            continue
        mine = [f for f in out if f.rule == rule]
        live = [f for f in mine if not f.waived]
        summary.append({"rule": rule, "label": label, "unit": unit, "checked": seen[rule],
                        "fail": sum(1 for f in live if f.severity == "fail"), "warn": sum(1 for f in live if f.severity == "warn"),
                        "info": sum(1 for f in live if f.severity == "info"), "waived": sum(1 for f in mine if f.waived)})
    counts = {k: sum(s[k] for s in summary) for k in ("fail", "warn", "info", "waived")}
    counts.update(stories=len(stories), exempt=sum(1 for v in exempt.values() if v), defects=len(defects), test_subtasks=len(tests))
    verdict = "fail" if counts["fail"] else ("pass with warnings" if counts["warn"] else "pass")
    order = {"fail": 0, "warn": 1, "info": 2}
    findings = sorted((f for f in out), key=lambda f: (f.waived is not None, order.get(f.severity, 3), f.rule, f.issue_key or ""))
    return {"findings": [f.to_dict() for f in findings], "summary": summary, "counts": counts, "verdict": verdict,
            "exempt": sorted(k for k, v in exempt.items() if v), "cannot_check": sorted(set(cannot_check))}
