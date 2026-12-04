"""Deterministic compliance checks. Pure functions: normalised issues + rules in, findings out.
Every finding carries evidence (issue key + the field/value that triggered it)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from .jira import Issue, Sprint, Version
from .rules import active_waiver


@dataclass
class Finding:
    rule: str
    severity: str  # fail | warn | info
    issue_key: str | None
    evidence: str
    suggestion: str = ""
    waived: str | None = None  # waiver reason, if one applies

    def to_dict(self) -> dict:
        return asdict(self)


def _waive(f: Finding, rules: dict, today: date) -> Finding:
    f.waived = active_waiver(rules, f.rule, f.issue_key, today)
    return f


def working_days_between(start: datetime, end: datetime) -> int:
    """Whole Mon-Fri days from start to end (holidays not modelled)."""
    d, n = start.date(), 0
    while d < end.date():
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def count_criteria(issue: Issue) -> int:
    text = issue.ac_text or issue.description
    givens = len(re.findall(r"(?im)^\s*[-*\d.)]*\s*given\b", text))  # one Given line = one scenario
    if givens:
        return givens
    if issue.ac_text:  # dedicated field without Given/When/Then wording: one criterion per non-empty line
        return len([l for l in issue.ac_text.splitlines() if l.strip()])
    return 0


# ------------------------------------------------------------------ releases
def check_releases(versions: list[Version], rules: dict, today: date) -> list[Finding]:
    """Releases past their release date that are still not marked as released.
    Key for waivers is 'PROJECT:Version name'. Released, archived and undated versions are skipped."""
    r = rules["release"]
    out: list[Finding] = []
    for v in versions:
        if v.released or v.archived or v.release_date is None:
            continue
        late = (today - v.release_date).days
        if late <= r["grace_days"]:
            continue
        out.append(Finding("release_overdue", "fail" if late >= r["fail_after_days"] else "warn",
                           f"{v.project}:{v.name}",
                           f"Release '{v.name}' was due {v.release_date.isoformat()} ({late} days ago) "
                           "and is not marked as released",
                           "Mark it released in Jira if it shipped, or move the date and tell the team why"))
    out.sort(key=lambda f: (0 if f.severity == "fail" else 1, f.issue_key or ""))
    return [_waive(f, rules, today) for f in out]


# ------------------------------------------------------------------ planning
def velocity_average(points_per_sprint: list[float], window: int) -> float | None:
    recent = points_per_sprint[-window:]
    return sum(recent) / len(recent) if recent else None


def check_planning(sprint: Sprint, issues: list[Issue], velocity_avg: float | None, rules: dict,
                   today: date) -> list[Finding]:
    out: list[Finding] = []
    story = rules["story"]
    jira_cfg = rules["jira"]
    keys = {i.key for i in issues}
    work = [i for i in issues if i.type.lower() not in ("epic", "sub-task", "subtask")]

    if not sprint.goal.strip():
        out.append(Finding("sprint_goal", "fail", None, f"Sprint '{sprint.name}' has no goal",
                           "Agree and record a sprint goal"))

    committed = sum(i.points or 0 for i in work)
    if velocity_avg is None:
        out.append(Finding("capacity", "info", None, "No closed sprints with points: capacity not checked",
                           "Re-run once velocity history exists"))
    else:
        limit = velocity_avg * (1 + rules["velocity"]["tolerance_pct"] / 100)
        if committed > limit:
            out.append(Finding("capacity", "fail", None,
                               f"Committed {committed:g} pts > allowed {limit:.1f} (avg velocity {velocity_avg:.1f}"
                               f" + {rules['velocity']['tolerance_pct']}%)",
                               "Remove or defer lowest-ranked stories"))

    dor = story["definition_of_ready"]
    min_ac = next((d["acceptance_criteria_min"] for d in dor if isinstance(d, dict)), 2)
    has = lambda name: name in dor  # noqa: E731
    for i in work:
        if has("persona_or_description") and len(i.description.strip()) < 20:
            out.append(Finding("dor_description", "fail", i.key, "Description empty or under 20 characters",
                               "Add the persona, need and benefit"))
        if min_ac and count_criteria(i) < min_ac:
            out.append(Finding("dor_acceptance_criteria", "fail", i.key,
                               f"{count_criteria(i)} acceptance criteria found, rule needs {min_ac}",
                               "Add Given/When/Then criteria including a negative case"))
        if has("estimate_present") and i.points is None:
            out.append(Finding("dor_estimate", "fail", i.key, "No story points", "Estimate in refinement"))
        elif i.points is not None:
            if i.points > story["split_threshold"]:
                out.append(Finding("story_too_large", "fail", i.key,
                                   f"{i.points:g} pts > split threshold {story['split_threshold']}",
                                   "Split vertically into thin end-to-end slices"))
            if i.points not in story["point_scale"]:
                out.append(Finding("estimate_scale", "warn", i.key,
                                   f"{i.points:g} is not on the agreed scale {story['point_scale']}",
                                   "Re-estimate on the agreed scale"))
        if has("epic_or_frs_link") and not (i.epic or "/wiki/" in i.description):
            out.append(Finding("dor_traceability", "warn", i.key, "No epic/parent and no Confluence link",
                               "Link the epic or the FRS page"))
        if has("no_blocking_open_question") and jira_cfg["open_question_label"] in i.labels:
            out.append(Finding("dor_open_question", "fail", i.key,
                               f"Label '{jira_cfg['open_question_label']}' present", "Resolve before committing"))
        if not i.assignee and i.status_category != "new":
            out.append(Finding("unassigned_started", "warn", i.key, f"Status '{i.status}' but no assignee",
                               "Assign an owner"))
        for l in i.links:
            if "block" in l["phrase"].lower() and l["direction"] == "inward":  # "is blocked by"
                if l["key"] not in keys and l["status_category"] != "done":
                    out.append(Finding("dependency_outside_sprint", "fail", i.key,
                                       f"Blocked by {l['key']} which is not done and not in this sprint",
                                       "Pull the blocker in, resequence, or remove from sprint"))
    return [_waive(f, rules, today) for f in out]


# --------------------------------------------------------------------- daily
def check_daily(sprint: Sprint, issues: list[Issue], rules: dict, now: datetime) -> list[Finding]:
    d = rules["daily"]
    jira_cfg = rules["jira"]
    out: list[Finding] = []
    active = [i for i in issues if i.status_category in jira_cfg["in_progress_categories"]]
    blocked_labels = set(jira_cfg["blocked_labels"])

    for i in active:
        age = working_days_between(i.status_changed, now)
        idle = working_days_between(i.updated, now)
        if idle > d["stale_days"]:
            out.append(Finding("stale", "warn", i.key,
                               f"No update for {idle} working days (limit {d['stale_days']}); status '{i.status}'"
                               f" since {age}d", "Ask the owner what is blocking progress"))
        is_blocked = i.flagged or bool(blocked_labels & set(i.labels))
        if is_blocked and age > d["blocked_escalation_days"] and not any(
                "block" in l["phrase"].lower() and l["direction"] == "inward" for l in i.links):
            out.append(Finding("blocker_not_escalated", "fail", i.key,
                               f"Flagged/blocked for {age} working days with no linked blocking issue",
                               "Link or raise the blocker and name who can clear it"))
        if not i.assignee:
            out.append(Finding("in_progress_unassigned", "warn", i.key, f"'{i.status}' with no assignee",
                               "Assign an owner or move back"))

    by_person: dict[str, list[Issue]] = {}
    for i in active:
        if i.assignee:
            by_person.setdefault(i.assignee, []).append(i)
    for person, items in by_person.items():  # about work in progress, not about the person
        if len(items) > d["wip_limit_per_person"]:
            out.append(Finding("wip_limit", "warn", None,
                               f"{person} has {len(items)} items in progress (limit {d['wip_limit_per_person']}): "
                               + ", ".join(x.key for x in items), "Finish before starting; swarm on the oldest"))

    if sprint.start and sprint.end and sprint.end > sprint.start:
        total = sum(i.points or 0 for i in issues)
        remaining = sum(i.points or 0 for i in issues if i.status_category != "done")
        span = (sprint.end - sprint.start).total_seconds()
        left = max(0.0, (sprint.end - now).total_seconds()) / span
        expected = total * left
        if total and remaining > expected * (1 + d["burndown_risk_pct"] / 100) + 0.01:
            out.append(Finding("burndown_risk", "warn", None,
                               f"{remaining:g} of {total:g} pts remain with {left:.0%} of the sprint left "
                               f"(linear expectation {expected:.1f})", "Discuss scope or help needed"))

    order = {"fail": 0, "warn": 1, "info": 2}
    out.sort(key=lambda f: (order[f.severity], f.issue_key or ""))
    return [_waive(f, rules, now.date()) for f in out]
