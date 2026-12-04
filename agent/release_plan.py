"""Quarterly release planning core: pure functions, no Jira and no Teams.
Design: .claude/skills/quarterly-release-planner. All dates, capacity, ordering and scope selection live here;
nothing in this module decides anything by judgment, and nothing is sent or written."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable


def quarter_window(year: int, quarter: int) -> tuple[date, date]:
    """First and last day of a calendar quarter."""
    if quarter not in (1, 2, 3, 4):
        raise ValueError("quarter must be 1 to 4")
    start = date(year, 3 * quarter - 2, 1)
    nxt = date(year + 1, 1, 1) if quarter == 4 else date(year, 3 * quarter + 1, 1)
    return start, nxt - timedelta(days=1)


def next_quarter(today: date) -> tuple[int, int]:
    """The calendar quarter after the one that contains today."""
    q = (today.month - 1) // 3 + 1
    return (today.year + 1, 1) if q == 4 else (today.year, q + 1)


def cut_sprints(start: date, end: date, length_days: int) -> tuple[list[dict], dict | None]:
    """Whole sprints of length_days, back to back from start, never crossing end.
    The days left over are the hardening window, not a sprint."""
    if length_days < 1:
        raise ValueError("sprint length must be at least 1 day")
    sprints, cur = [], start
    while cur + timedelta(days=length_days - 1) <= end:
        sprints.append({"sprint": len(sprints) + 1, "start": cur, "end": cur + timedelta(days=length_days - 1)})
        cur += timedelta(days=length_days)
    hardening = {"start": cur, "end": end, "days": (end - cur).days + 1} if cur <= end else None
    return sprints, hardening


def capacity(velocity: float, sprints: int, buffer_pct: float = 15, enabler_pct: float | None = None) -> dict:
    """Points available for product stories. Velocity less the buffer gives the sprint capacity; the enabler
    share (operational work) is carved out of that. Whole points per sprint, rounded down."""
    gross = int(velocity * (1 - buffer_pct / 100))
    product = int(velocity * (1 - buffer_pct / 100) * (1 - (enabler_pct or 0) / 100))
    return {"velocity": velocity, "sprints": sprints, "buffer_pct": buffer_pct, "enabler_pct": enabler_pct,
            "per_sprint": gross, "per_sprint_product": product, "enabler_per_sprint": gross - product,
            "release_product": product * sprints}


def select_scope(stories: list, release_capacity: int, satisfied: Iterable[str] = ()) -> tuple[list, list[tuple[str, str]]]:
    """Ready, estimated stories in rank order until the capacity is full. A story is in only when every blocker is
    already done or released (`satisfied`) or selected earlier. Returns (selected, [(story id, reason)])."""
    done = set(satisfied)
    selected, excluded, used = [], [], 0
    by_id = {s.id: s for s in stories}
    for s in sorted(stories, key=lambda x: (x.rank is None, x.rank or 0)):
        if not s.ready:
            excluded.append((s.id, "not ready: " + (s.ready_reason or "see Definition of Ready")))
            continue
        if s.points is None:
            excluded.append((s.id, "no estimate"))
            continue
        missing = [d for d in s.depends_on if d not in done]
        if missing:
            why = ", ".join(("%s (not in this release)" % d) if d in by_id else ("%s (unknown story)" % d) for d in missing)
            excluded.append((s.id, "blocked by " + why))
            continue
        if used + s.points > release_capacity:
            excluded.append((s.id, "no capacity left (%d of %d points used)" % (used, release_capacity)))
            continue
        selected.append(s)
        done.add(s.id)
        used += s.points
    return selected, excluded


def fill_sprints(selected: list, sprints: list[dict], per_sprint_capacity: int) -> tuple[list[dict], list[tuple[str, str]]]:
    """Fill the sprints in rank order. A story never lands in a sprint earlier than a blocker's sprint, and the
    pointer never moves back. Stories that do not fit in the sprints are returned with a reason."""
    plan = [dict(s, points=0, stories=[]) for s in sprints]
    sprint_of, overflow, i = {}, [], 0
    for s in selected:
        floor = max([sprint_of[d] for d in s.depends_on if d in sprint_of] or [1])
        i = max(i, floor - 1)
        while i < len(plan) and plan[i]["points"] + s.points > per_sprint_capacity and plan[i]["stories"]:
            i += 1
        if i >= len(plan):
            overflow.append((s.id, "does not fit in the sprints of this release"))
            continue
        plan[i]["points"] += s.points
        plan[i]["stories"].append(s.id)
        sprint_of[s.id] = i + 1
    return plan, overflow


def feature_coverage(selected_ids: set[str], features: dict[str, dict]) -> list[dict]:
    """features: name -> {"stories": [ids], "deferred": [text]}. Complete when every story is in and nothing is
    deferred; Working increment when every story is in but part is deferred; Incomplete when only some are in."""
    out = []
    for name, f in features.items():
        ids = f["stories"]
        inside = [i for i in ids if i in selected_ids]
        deferred = f.get("deferred", [])
        if not ids or not inside:
            status = "Not in this release"
        elif len(inside) < len(ids):
            status = "Incomplete"
        elif deferred:
            status = "Working increment"
        else:
            status = "Complete"
        out.append({"feature": name, "in_release": len(inside), "total": len(ids), "status": status, "deferred": deferred})
    return out


def plan_release(stories: list, today: date, velocity: float, sprint_length_days: int, buffer_pct: float = 15,
                 enabler_pct: float | None = None, year: int | None = None, quarter: int | None = None,
                 satisfied: Iterable[str] = (), features: dict | None = None) -> dict:
    y, q = (year, quarter) if year and quarter else next_quarter(today)
    start, end = quarter_window(y, q)
    sprints, hardening = cut_sprints(start, end, sprint_length_days)
    cap = capacity(velocity, len(sprints), buffer_pct, enabler_pct)
    selected, excluded = select_scope(stories, cap["release_product"], satisfied)
    plan, overflow = fill_sprints(selected, sprints, cap["per_sprint_product"])
    overflow_ids = {i for i, _ in overflow}
    selected = [s for s in selected if s.id not in overflow_ids]
    in_ids = {s.id for s in selected}
    sprint_of = {sid: p["sprint"] for p in plan for sid in p["stories"]}
    closure_ok = all(d in in_ids or d in set(satisfied) for s in selected for d in s.depends_on)
    order_ok = all(sprint_of[d] <= sprint_of[s.id] for s in selected for d in s.depends_on if d in sprint_of)
    total = sum(s.points for s in selected)
    return {"name": "R%d-Q%d" % (y, q), "year": y, "quarter": q, "start": start, "end": end, "sprints": plan,
            "hardening": hardening, "capacity": cap, "selected": selected, "excluded": excluded + overflow,
            "points": total, "headroom": cap["release_product"] - total, "sprint_of": sprint_of,
            "coverage": feature_coverage(in_ids, features or {}),
            "checks": {"dependency_closure": closure_ok, "blockers_in_earlier_or_same_sprint": order_ok,
                       "no_sprint_crosses_the_quarter": all(p["end"] <= end for p in plan)}}
