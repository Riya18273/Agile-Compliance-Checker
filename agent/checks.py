"""Deterministic compliance checks. Pure functions: normalised issues + rules in, findings out.
Every finding carries evidence (issue key + the field/value that triggered it)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from .jira import Issue, Sprint, Version
from .rules import active_waiver, dor_item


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
    f.waived = f.waived or active_waiver(rules, f.rule, f.issue_key, today)  # keep an exemption set by the check itself
    return f


def _marker_regex(marker: str) -> re.Pattern:
    """Matches a marker only inside square brackets, ignoring case and whether words are joined by space, hyphen or
    underscore: the marker no-qa matches [NO-QA], [No-QA], [ no qa ] and [NO_QA]. Plain words such as "ensure no QA
    regressions" or "piano QA" do not match."""
    words = [re.escape(w) for w in re.split(r"[\s_-]+", marker.lower()) if w]
    return re.compile(r"\[\s*" + r"[\s_-]*".join(words) + r"\s*\]")


def _exemption(i: Issue, cfg: dict) -> str | None:
    """Reason text if the story is exempt from the required sub-tasks (a NO-QA marker in the title or a label)."""
    for m in cfg.get("exempt_markers", ["no-qa"]):
        if _marker_regex(m).search(i.summary.lower()):
            return f"exempt: {m} marker in the title"
    labels = {x.lower() for x in cfg.get("exempt_labels", ["no-qa"])}
    hit = [x for x in i.labels if x.lower() in labels]
    return f"exempt: label {hit[0]}" if hit else None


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
def _time_before_sprint(i: Issue, basis: str) -> list[Finding]:
    """Work logged before the issue was first added to a sprint. Carried-over issues are measured against
    their FIRST sprint, so time logged in an earlier sprint is not a violation."""
    out: list[Finding] = []
    if not i.worklogs and not i.time_spent_seconds:
        return out  # nothing logged: nothing to check
    if i.first_sprint_tagged_at is None:
        return [Finding("dor_time_before_sprint", "info", i.key,
                        "Time is logged but the history has no date for when the issue was first added to a sprint: "
                        "cannot check", "Check the issue history by hand")]
    tagged = i.first_sprint_tagged_at
    early = [w for w in i.worklogs if w.get(basis) and w[basis] < tagged]
    if early:
        hours = sum(w["seconds"] for w in early) / 3600
        first = min(w[basis] for w in early)
        out.append(Finding("dor_time_before_sprint", "fail", i.key,
                           f"{len(early)} work log(s) {basis} before the issue was first added to a sprint on "
                           f"{tagged:%Y-%m-%d} (earliest {first:%Y-%m-%d}, {hours:.1f} h in total)",
                           "Move the time to a task that was planned, or record why work started early"))
    if i.worklog_total > len(i.worklogs):
        out.append(Finding("dor_time_before_sprint", "info", i.key,
                           f"Only {len(i.worklogs)} of {i.worklog_total} work logs were read: the check may be incomplete",
                           "Read the full work log list for this issue"))
    return out


def velocity_average(points_per_sprint: list[float], window: int) -> float | None:
    recent = points_per_sprint[-window:]
    return sum(recent) / len(recent) if recent else None


def work_items(issues: list[Issue], rules: dict) -> list[Issue]:
    """The items the Definition of Ready applies to: not epics and not sub-tasks (including SDT, TCC, TCE and defects)."""
    names = {"epic", "sub-task", "subtask"}
    _on, cfg = dor_item(rules["story"].get("definition_of_ready", []) or [], "required_subtasks")
    names |= {t.lower() for t in cfg.get("types", ["SDT", "TCC", "TCE"])}
    names |= {t.lower() for t in rules["jira"].get("defect_issue_types", [])}
    return [i for i in issues if i.type.lower() not in names]


def check_planning(sprint: Sprint, issues: list[Issue], velocity_avg: float | None, rules: dict,
                   today: date) -> list[Finding]:
    out: list[Finding] = []
    story = rules["story"]
    jira_cfg = rules["jira"]
    keys = {i.key for i in issues}
    work = work_items(issues, rules)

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
    has = lambda name: dor_item(dor, name)[0]  # noqa: E731
    # Absent from the rules means not enforced. (Before, a missing item silently defaulted to 2 criteria.)
    min_ac = dor_item(dor, "acceptance_criteria_min")[1].get("value", 2) if has("acceptance_criteria_min") else 0
    comp_on, comp_cfg = dor_item(dor, "component_present")
    comp_except = {t.lower() for t in comp_cfg.get("except_types", ["Epic"])}
    time_on, time_cfg = dor_item(dor, "no_time_logged_before_sprint_tagging")
    sub_on, sub_cfg = dor_item(dor, "required_subtasks")
    sub_types = sub_cfg.get("types", ["SDT", "TCC", "TCE"])
    sub_apply = {t.lower() for t in sub_cfg.get("applies_to", ["Story"])}
    time_basis = time_cfg.get("basis", "started")
    if time_basis not in ("started", "created"):
        raise ValueError("no_time_logged_before_sprint_tagging.basis must be started or created")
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
        if has("assignee_present") and not i.assignee:
            out.append(Finding("dor_assignee", "fail", i.key, "No assignee", "Assign an owner before the sprint starts"))
        if has("fix_version_present") and not i.fix_versions:
            out.append(Finding("dor_fix_version", "fail", i.key, "Fix version is empty", "Set the release this story ships in"))
        if comp_on and i.type.lower() not in comp_except and not i.components:
            out.append(Finding("dor_component", "fail", i.key, f"Component is empty on a {i.type}", "Set the component"))
        if sub_on and i.type.lower() in sub_apply:
            have = {t.lower() for t in i.subtask_types}
            missing = [t for t in sub_types if t.lower() not in have]
            if missing:
                held = ", ".join("%s x%d" % (t, i.subtask_types.count(t)) for t in sorted(set(i.subtask_types))) or "none"
                finding = Finding("dor_required_subtasks", "fail", i.key,
                                  f"Missing sub-task type(s): {', '.join(missing)} (sub-tasks found: {held})",
                                  f"Create the {', '.join(missing)} sub-task(s) under the story")
                finding.waived = _exemption(i, sub_cfg)  # a NO-QA story is reported as waived, never silently skipped
                out.append(finding)
        if time_on:
            out += _time_before_sprint(i, time_basis)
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


# ------------------------------------------------------------------ sprint closure
def check_sprints(active: Sprint | None, closed: list[Sprint], rules: dict, today: date) -> list[Finding]:
    """Sprint timing: an active sprint past its end date, a sprint that is not the agreed length, a sprint completed early or late.
    `closed` is the few most recent closed sprints. Limits come from rules: sprint.max_days_after_end, sprint.length_tolerance_days,
    planning.sprint_timing.tolerance_days, and sprint_length_days."""
    cfg = rules.get("sprint") or {}
    timing = (rules.get("planning") or {}).get("sprint_timing") or {}
    agreed = rules["sprint_length_days"]
    len_tol = cfg.get("length_tolerance_days", 2)
    max_after = cfg.get("max_days_after_end", 1)
    tol = timing.get("tolerance_days", 1)
    out: list[Finding] = []
    if active and active.end:
        late = (today - active.end.date()).days
        if late > max_after:
            out.append(Finding("sprint_overdue", "fail", f"sprint:{active.id}",
                               f"Sprint '{active.name}' ended {active.end.date().isoformat()} and is still active {late} days later (limit {max_after})",
                               "Complete the sprint in Jira, or move its end date and tell the team why"))
    for s in ([active] if active else []) + list(closed):
        if s.start and s.end:
            n = (s.end.date() - s.start.date()).days
            if abs(n - agreed) > len_tol:
                out.append(Finding("sprint_length", "warn", f"sprint:{s.id}",
                                   f"Sprint '{s.name}' ran {n} days against the agreed {agreed} (tolerance {len_tol})",
                                   "Plan sprints to the agreed length"))
    for s in closed:
        if s.complete and s.end:
            lag = (s.complete.date() - s.end.date()).days
            if timing.get("warn_late_completion", True) and lag > tol:
                out.append(Finding("sprint_closed_late", "warn", f"sprint:{s.id}",
                                   f"Sprint '{s.name}' was completed {lag} days after its end date (limit {tol})", "Complete the sprint on the day it ends"))
            if timing.get("warn_early_completion", True) and -lag > tol:
                out.append(Finding("sprint_closed_early", "warn", f"sprint:{s.id}",
                                   f"Sprint '{s.name}' was completed {-lag} days before its end date (limit {tol})", "Complete the sprint on its end date"))
    return [_waive(f, rules, today) for f in out]


# ------------------------------------------------------------------ data quality
def data_quality_detail(issues: list[Issue], rules: dict) -> list[tuple[str, int, int, list[str]]]:
    """How complete the items are, for each field the Definition of Ready asks for: [(field, items that have it, items checked)].
    Only fields the team's rules switch on are listed. Pure counts: no judgement."""
    dor = rules["story"].get("definition_of_ready", []) or []
    work = work_items(issues, rules)
    stories = [i for i in work if i.type.lower() == "story"]
    rows: list = []

    def add(name, items, ok):
        rows.append((name, sum(1 for i in items if ok(i)), len(items), [i.key for i in items if not ok(i)]))

    if dor_item(dor, "persona_or_description")[0]:
        add("Description", work, lambda i: len((i.description or "").strip()) >= 20)
    on, cfg = dor_item(dor, "acceptance_criteria_min")
    if on:
        need = cfg.get("value", 1)
        add(f"Acceptance criteria (at least {need})", work, lambda i: count_criteria(i) >= need)
    if dor_item(dor, "estimate_present")[0]:
        add("Story points", work, lambda i: i.points is not None)
    if dor_item(dor, "assignee_present")[0]:
        add("Assignee", work, lambda i: bool(i.assignee))
    if dor_item(dor, "fix_version_present")[0]:
        add("Fix version", work, lambda i: bool(i.fix_versions))
    if dor_item(dor, "component_present")[0]:
        add("Component", work, lambda i: bool(i.components))
    if dor_item(dor, "epic_or_frs_link")[0]:
        add("Epic or parent", work, lambda i: bool(i.epic))
    on, cfg = dor_item(dor, "required_subtasks")
    if on:
        types = [t.lower() for t in cfg.get("types", ["SDT", "TCC", "TCE"])]
        add("Sub-tasks (" + ", ".join(cfg.get("types", ["SDT", "TCC", "TCE"])) + ")", stories, lambda i: all(t in [x.lower() for x in i.subtask_types] for t in types))
    return rows


def data_quality(issues: list[Issue], rules: dict) -> list[tuple[str, int, int]]:
    """The same counts without the keys: [(field, items that have it, items checked)]."""
    return [(n, h, t) for n, h, t, _ in data_quality_detail(issues, rules)]


def velocity_history(per_sprint_issues: list[list[Issue]]) -> list[float]:
    """Points completed per sprint, oldest first. A finished item is counted once, in the newest of the given sprints it appears in, so a story
    that was carried through several sprints is not counted again in each one. Counting it every time would overstate the velocity."""
    seen: set[str] = set()
    out: list[float] = []
    for issues in reversed(per_sprint_issues):
        done = [i for i in issues if i.status_category == "done" and i.key not in seen]
        out.append(sum(i.points or 0 for i in done))
        seen.update(i.key for i in issues if i.status_category == "done")
    return list(reversed(out))


# ------------------------------------------------------------------ sub-tasks, defects, duplicate titles, patch dates
def _subtask_names(rules: dict) -> set[str]:
    names = {"sub-task", "subtask"}
    _on, cfg = dor_item(rules["story"].get("definition_of_ready", []) or [], "required_subtasks")
    names |= {t.lower() for t in cfg.get("types", ["SDT", "TCC", "TCE"])}
    names |= {t.lower() for t in rules["jira"].get("defect_issue_types", [])}
    return names


def check_subtasks(issues: list[Issue], rules: dict, today: date) -> list[Finding]:
    """Sub-tasks (including SDT, TCC, TCE and defects): each has an assignee, and a finished one has time logged. Rules: planning.subtask."""
    cfg = (rules.get("planning") or {}).get("subtask")
    if not cfg:
        return []
    names = _subtask_names(rules)
    subs = [i for i in issues if i.type.lower() in names]
    out: list[Finding] = []
    if cfg.get("require_assignee"):
        out += [Finding("subtask_unassigned", "warn", i.key, f"Sub-task {i.key} has no assignee", "Assign the sub-task") for i in subs if not i.assignee]
    if cfg.get("warn_done_without_worklog"):
        out += [Finding("subtask_done_without_time", "warn", i.key, f"Sub-task {i.key} is done with no time logged", "Log the time that was spent")
                for i in subs if i.status_category == "done" and not i.time_spent_seconds]
    return [_waive(f, rules, today) for f in out]


def check_open_defects(sprint: Sprint | None, issues: list[Issue], rules: dict, today: date) -> list[Finding]:
    """Defects still open when the sprint is about to end or has ended. Rules: planning.open_defects_at_sprint_end (issue_types, severity, days_before_end)."""
    cfg = (rules.get("planning") or {}).get("open_defects_at_sprint_end")
    if not cfg or not sprint or not sprint.end:
        return []
    left = (sprint.end.date() - today).days
    if left > cfg.get("days_before_end", 2):
        return []
    types = {t.lower() for t in cfg.get("issue_types", ["Defect"])}
    when = ("ends on " if left >= 0 else "ended on ") + sprint.end.date().isoformat()
    out = [Finding("open_defect_at_sprint_end", cfg.get("severity", "warn"), i.key, f"Defect {i.key} is still open and the sprint {when}",
                   "Fix it, or move it out of the sprint and say why") for i in issues if i.type.lower() in types and i.status_category != "done"]
    return [_waive(f, rules, today) for f in out]


def _title_key(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def check_duplicate_titles(issues: list[Issue], rules: dict, today: date) -> list[Finding]:
    """Two or more stories or tasks with the same title (case, spacing and punctuation ignored). Rule: sprint.duplicate_titles.
    Epics and sub-tasks are not compared. One finding per group, keyed on the first issue."""
    if not (rules.get("sprint") or {}).get("duplicate_titles"):
        return []
    groups: dict[str, list[Issue]] = {}
    for i in work_items(issues, rules):
        k = _title_key(i.summary)
        if len(k) >= 8:                      # a very short title such as "TBD" is not a duplicate
            groups.setdefault(k, []).append(i)
    out = []
    for items in groups.values():
        keys = sorted(dict.fromkeys(i.key for i in items))
        if len(keys) > 1:
            out.append(Finding("duplicate_title", "warn", keys[0], f"{', '.join(keys)} share the title '{items[0].summary[:80]}'", "Merge, close or rename the duplicates"))
    return [_waive(f, rules, today) for f in sorted(out, key=lambda f: f.issue_key or "")]


_PATCH = re.compile(r"^(?P<base>\d+(?:\.\d+)+)\s*[-_ ]*patch", re.I)


def check_version_dates(versions: list[Version], rules: dict, today: date) -> list[Finding]:
    """A patch version dated before the release it patches, for example '5.1.11-Patch1' before '5.1.11'. Rule: sprint.patch_before_base."""
    if not (rules.get("sprint") or {}).get("patch_before_base"):
        return []
    live = [v for v in versions if not v.archived]
    by = {v.name.strip(): v for v in live}
    out = []
    for v in live:
        m = _PATCH.match(v.name.strip())
        base = by.get(m.group("base")) if m else None
        if v.release_date and base and base.release_date and v.release_date < base.release_date:
            n = (base.release_date - v.release_date).days
            out.append(Finding("patch_before_base", "warn", f"{v.project}:{v.name}",
                               f"Patch '{v.name}' is dated {v.release_date.isoformat()}, {n} days before its base release {base.name} ({base.release_date.isoformat()})",
                               "Check the patch's date: it cannot ship before the release it patches"))
    return [_waive(f, rules, today) for f in out]


# ------------------------------------------------------------------ scope added after the start, carry-over
def check_scope_added(sprint: Sprint | None, issues: list[Issue], rules: dict, today: date) -> list[Finding]:
    """Items added to the sprint after it started. Rule: planning.scope_added_after_start (severity, count_only_types, grace_days).
    A new story or task is HIGHLIGHTED, one finding per item. Defects (and other types in count_only_types) are expected after the start, because QA finds them,
    so they are only COUNTED: one sprint-level finding gives how many were added, by type. Sub-tasks are counted the same way.
    The date is when the item was first added to any sprint (from its history), or its creation date when the history has none, so an item carried over
    from an earlier sprint is never counted as new. An item with neither date is skipped: it cannot be known."""
    cfg = (rules.get("planning") or {}).get("scope_added_after_start")
    if not cfg or not sprint or not sprint.start:
        return []
    count_only = {t.lower() for t in cfg.get("count_only_types", [])} | {t.lower() for t in rules["jira"].get("defect_issue_types", [])}
    grace = cfg.get("grace_days", 0)
    work = {i.key for i in work_items(issues, rules)}
    out: list[Finding] = []
    counts: dict[str, list[str]] = {}
    for i in issues:
        t = i.first_sprint_tagged_at or i.created
        if t is None or i.type.lower() == "epic":
            continue
        late = (t.date() - sprint.start.date()).days
        if late <= grace:
            continue
        if i.key in work and i.type.lower() not in count_only:
            out.append(Finding("scope_added_after_start", cfg.get("severity", "warn"), i.key,
                               f"New {i.type.lower()} {i.key} was added to the sprint on {t.date().isoformat()}, {late} day(s) after it started on {sprint.start.date().isoformat()}",
                               "Agree it with the team and the Product Owner, or move it out of the sprint"))
        else:
            counts.setdefault(i.type, []).append(i.key)
    if counts:
        parts = ", ".join(f"{len(k)} x {t}" for t, k in sorted(counts.items(), key=lambda kv: -len(kv[1])))
        out.append(Finding("added_after_start_counts", "info", None, f"Added after the sprint started and not planned scope: {parts}",
                           "Expected for defects found in QA; check the number is in line with the sprint"))
    return [_waive(f, rules, today) for f in out]


def check_carry_over(sprint: Sprint | None, issues: list[Issue], previous: list[list[Issue]], rules: dict, today: date) -> list[Finding]:
    """Items that have stayed in the sprint, not done, for more sprints in a row than the team allows. Rule: sprint.max_carry_count.
    `previous` is the issue list of each earlier closed sprint, the newest first (as many as the limit). Team-level: it names the item, never a person."""
    limit = (rules.get("sprint") or {}).get("max_carry_count")
    if not limit or not sprint:
        return []
    earlier = [{i.key for i in p} for p in previous]
    out = []
    for i in work_items(issues, rules):
        if i.status_category == "done":
            continue
        n = 1
        for keys in earlier:
            if i.key not in keys:
                break
            n += 1
        if n > limit:
            out.append(Finding("carried_over_too_long", "warn", i.key, f"{i.key} has been in {n} sprints in a row and is not done (limit {limit})",
                               "Split it, re-plan it or take it out of the sprint"))
    return [_waive(f, rules, today) for f in out]


# ------------------------------------------------------------------ worklog against capacity
def rolled_up_seconds(issues: list[Issue]) -> dict[str, int]:
    """Time spent (Jira's `timespent`) rolled up from child to parent: each story, task or epic gets its own time plus its sub-tasks' time. Most of the work is
    logged on sub-tasks (SDT, TCC, TCE, defects), so a story's total is its sub-tasks'. A sub-task is never counted twice: it is in its parent's total, and only a
    sub-task whose parent is not among the issues is a total of its own. Jira's own aggregate on the parent is used when it covers sub-tasks that are not in the list."""
    keys = {i.key for i in issues}
    children: dict[str, int] = {}
    for i in issues:
        if i.parent and i.parent in keys:
            children[i.parent] = children.get(i.parent, 0) + (i.time_spent_seconds or 0)
    out: dict[str, int] = {}
    for i in issues:
        if i.parent and i.parent in keys:
            continue
        own = (i.time_spent_seconds or 0) + children.get(i.key, 0)
        out[i.key] = max(own, i.aggregate_time_spent_seconds or 0)
    return out


def time_spent_hours(issues: list[Issue]) -> float:
    """Team total: all the time spent on the sprint's items, sub-tasks rolled up into their stories and counted once."""
    return sum(rolled_up_seconds(issues).values()) / 3600


def time_by_epic(issues: list[Issue]) -> list[tuple[str, float]]:
    """The same total split by epic (the parent of a story), the largest first. Items with no epic are grouped as '' and listed last."""
    rolled, by_key = rolled_up_seconds(issues), {i.key: i for i in issues}
    hours: dict[str, float] = {}
    for key, sec in rolled.items():
        e = "" if by_key[key].parent else (by_key[key].epic or "")   # an orphan sub-task has no epic of its own
        hours[e] = hours.get(e, 0) + sec / 3600
    return sorted(((e, h) for e, h in hours.items() if h), key=lambda kv: (kv[0] == "", -kv[1]))


def check_worklog_capacity(sprint: Sprint | None, issues: list[Issue], rules: dict, today: date) -> list[Finding]:
    """Time spent on a completed sprint's items (Jira's timespent, rolled up from sub-tasks to stories) against the team's capacity in hours.
    Rule: planning.worklog_vs_capacity (capacity_hours, below_capacity, over_capacity_warn_pct). A team total, never per person. It counts ALL the time on
    the items, including time logged before the sprint on an item that was carried over. With no capacity_hours the total is reported and there is no verdict."""
    cfg = (rules.get("planning") or {}).get("worklog_vs_capacity")
    if not cfg or not sprint or not sprint.start or not sprint.end:
        return []
    hours = time_spent_hours(issues)
    cap = cfg.get("capacity_hours")
    name = sprint.name
    if not cap:
        out = [Finding("worklog_capacity_unset", "info", None, f"{hours:.0f} h were spent in sprint '{name}'. No capacity_hours is set, so there is no verdict",
                       "Set planning.worklog_vs_capacity.capacity_hours")]
    elif hours < cap:
        sev = {"critical": "fail", "fail": "fail", "warn": "warn"}.get(str(cfg.get("below_capacity", "warn")).lower(), "info")
        out = [Finding("worklog_under_capacity", sev, None, f"{hours:.0f} h were spent in sprint '{name}', {cap - hours:.0f} h under the capacity of {cap:g} h ({100 * hours / cap:.0f}%)",
                       "Ask the team to log the time that was spent")]
    elif hours > cap * (1 + cfg.get("over_capacity_warn_pct", 25) / 100):
        out = [Finding("worklog_over_capacity", "warn", None, f"{hours:.0f} h were spent in sprint '{name}', {hours - cap:.0f} h over the capacity of {cap:g} h "
                       f"({100 * hours / cap:.0f}%, limit {100 + cfg.get('over_capacity_warn_pct', 25)}%)", "Check the capacity figure and whether time was logged on the right sprint")]
    else:
        out = [Finding("worklog_within_capacity", "info", None, f"{hours:.0f} h were spent in sprint '{name}', within the capacity of {cap:g} h", "")]
    return [_waive(f, rules, today) for f in out]
