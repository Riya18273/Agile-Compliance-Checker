"""Sprint metrics: plain numbers for a closed sprint and a short trend. Pure functions: issues and rules in, numbers out. No judgement and no LLM.
Team level only: nothing here names or ranks a person. Velocity is for planning, never for comparing teams.

Definitions (stated in the message too, so nobody has to guess):
- Committed: work items in the sprint that were added on or before the start day (plus `grace_days`). Added: work items added later (see planning.scope_added_after_start).
- Completed: a work item that is done and whose last status change is on or before the sprint's completion day. Carried over: every other work item.
- Work items are stories and tasks: not epics, sub-tasks or defects.
- Lead time: creation to done. Cycle time: the first status change to done. Both are in days, for the items completed in the sprint.
- Removed from the sprint after the start is NOT measured: Jira's sprint list only holds the items still in it."""
from __future__ import annotations

import math
from datetime import date

from . import checks
from .jira import Issue, Sprint


def _percentile(values: list[float], pct: int) -> float | None:
    """Nearest-rank percentile; None when there is nothing to measure."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(pct / 100 * len(ordered)), 1) - 1]


def sprint_metrics(sprint: Sprint, issues: list[Issue], rules: dict, today: date) -> dict:
    """The numbers for one closed sprint. A value is None when it cannot be measured from the data (never a guess)."""
    grace = ((rules.get("planning") or {}).get("scope_added_after_start") or {}).get("grace_days", 0)
    end = (sprint.complete or sprint.end).date()
    start = sprint.start.date() if sprint.start else None
    work = checks.work_items(issues, rules)
    defect_types = {t.lower() for t in rules["jira"].get("defect_issue_types", [])}

    def added(i: Issue) -> bool:
        t = i.first_sprint_tagged_at or i.created
        return bool(start and t and (t.date() - start).days > grace)

    def done_in_sprint(i: Issue) -> bool:
        return i.status_category == "done" and i.status_changed.date() <= end

    pts = lambda items: sum(i.points or 0 for i in items)           # noqa: E731
    committed = [i for i in work if not added(i)]
    extra = [i for i in work if added(i)]
    completed = [i for i in work if done_in_sprint(i)]
    carried = [i for i in work if not done_in_sprint(i)]
    total = pts(committed) + pts(extra)
    lead = [(i.status_changed - i.created).total_seconds() / 86400 for i in completed if i.created]
    cycle = [(i.status_changed - i.first_status_change).total_seconds() / 86400 for i in completed if i.first_status_change]
    return {
        "sprint": sprint.name, "end": end, "items": len(work),
        "committed_points": pts(committed), "added_points": pts(extra), "added_items": len(extra),
        "completed_points": pts(completed), "completed_items": len(completed),
        "completion_pct": round(100 * pts(completed) / total) if total else None,
        "carried_points": pts(carried), "carried_items": len(carried),
        "carry_pct": round(100 * pts(carried) / total) if total else None,
        "lead_median": _percentile(lead, 50), "lead_p85": _percentile(lead, 85),
        "cycle_median": _percentile(cycle, 50), "cycle_p85": _percentile(cycle, 85),
        "defects": sum(1 for i in issues if i.type.lower() in defect_types),
        "stories_completed": sum(1 for i in completed if i.type.lower() == "story"),
        "without_estimate": sum(1 for i in work if i.points is None),
    }


def aging_items(issues: list[Issue], rules: dict, today: date) -> list[str]:
    """Keys of work items that are not done and were created more than metrics.aging_days ago. Empty when the limit is not set."""
    limit = (rules.get("metrics") or {}).get("aging_days")
    if not limit:
        return []
    return [i.key for i in checks.work_items(issues, rules) if i.status_category != "done" and i.created and (today - i.created.date()).days > limit]


def _fmt(v, suffix="") -> str:
    if v is None:
        return "n/a"
    return (f"{v:.1f}" if isinstance(v, float) and v != int(v) else f"{int(v)}") + suffix


def _arrow(prev, last) -> str:
    if prev is None or last is None:
        return ""
    return "up" if last > prev else "down" if last < prev else "same"


def trend_rows(history: list[dict], rules: dict) -> list[list]:
    """Rows [metric, value per sprint (oldest first)..., trend] for the metrics the team switched on (rules: metrics.*)."""
    cfg = rules.get("metrics") or {}
    spec = [("Committed points", "committed_points", "")]
    if cfg.get("scope_change", True):
        spec += [("Added after the start (points)", "added_points", "")]
    spec += [("Completed points", "completed_points", ""), ("Completion", "completion_pct", "%"), ("Carried over (points)", "carried_points", ""), ("Carried over", "carry_pct", "%")]
    if cfg.get("lead_and_cycle_time", True):
        spec += [("Lead time, median (days)", "lead_median", ""), ("Lead time, 85th percentile", "lead_p85", ""),
                 ("Cycle time, median (days)", "cycle_median", ""), ("Cycle time, 85th percentile", "cycle_p85", "")]
    if cfg.get("defects_vs_stories", True):
        spec += [("Defects in the sprint", "defects", ""), ("Stories completed", "stories_completed", "")]
    rows = []
    for name, key, suffix in spec:
        vals = [h[key] for h in history]
        rows.append([name, *[_fmt(v, suffix) for v in vals], _arrow(vals[-2], vals[-1]) if len(vals) > 1 else ""])
    return rows
