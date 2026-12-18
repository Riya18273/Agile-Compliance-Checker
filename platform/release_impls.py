"""Node implementations for the quarterly release planner.

Dates, capacity, ordering, scope selection and every check are code. The model only
writes text (scope summary, sprint goals) and cannot change any number.
Signature: impl(state, params, ctx, model_role) -> dict of state updates.
"""
from __future__ import annotations

import calendar
import hashlib
import heapq
import json
import re
from datetime import date, timedelta

SETTLED = ("done", "released")


def quarter_bounds(q: str) -> tuple[date, date]:
    m = re.fullmatch(r"(\d{4})-Q([1-4])", q or "")
    if not m:
        raise ValueError(f"quarter must look like 2027-Q1, got {q!r}")
    y, n = int(m[1]), int(m[2])
    first = 3 * (n - 1) + 1
    return date(y, first, 1), date(y, first + 2, calendar.monthrange(y, first + 2)[1])


def _by_id(stories):
    return {s["id"]: s for s in stories}


def _is_enabler(s):
    return "enabler" in s.get("labels", [])


# ---------------- steps 1 to 4 ----------------

def jira_collect(state, params, ctx, role):
    data = ctx.collect_stories(state)
    return {"stories": data["stories"], "velocity_history": data["velocity_history"]}


def release_window(state, params, ctx, role):
    start, end = quarter_bounds(state["quarter"])
    year, q = state["quarter"].split("-Q")
    name = ctx.settings["release_name_pattern"].format(year=year, q=q)
    return {"release": {"name": name, "start": start.isoformat(), "end": end.isoformat(),
                        "days": (end - start).days + 1}}


def cut_sprints(state, params, ctx, role):
    rel = state["release"]
    length = ctx.settings["sprint_length_days"]
    start = date.fromisoformat(rel["start"])
    n = rel["days"] // length
    sprints, cur = [], start
    for i in range(n):
        last = cur + timedelta(days=length - 1)
        sprints.append({"n": i + 1, "start": cur.isoformat(), "end": last.isoformat()})
        cur = last + timedelta(days=1)
    return {"sprints": sprints,
            "hardening": {"start": cur.isoformat(), "end": rel["end"], "days": rel["days"] - n * length}}


def capacity(state, params, ctx, role):
    used = state.get("velocity_history", [])[-ctx.settings["velocity_window"]:]
    pct = ctx.settings.get("enabler_capacity_pct")
    missing = []
    if not used:
        missing.append("No closed-sprint velocity. Supply a velocity; it is not guessed.")
    if pct is None:
        missing.append("enabler_capacity_pct is not set. The PO sets it; it is not guessed.")
    if missing:
        return {"missing_data": missing}
    avg = sum(used) / len(used)
    n = len(state["sprints"])
    buf = ctx.settings["buffer_pct"]
    total = avg * n * (1 - buf)
    return {"missing_data": [],
            "capacity": {"avg_velocity": round(avg, 2), "window": len(used), "sprints": n,
                         "buffer_pct": round(buf * 100), "total": round(total, 1),
                         "enabler_pct": pct, "enabler": round(total * pct / 100, 1),
                         "user_value": round(total * (1 - pct / 100), 1),
                         "per_sprint": round(avg * (1 - buf), 1)}}


# ---------------- step 5: scope ----------------

def _dependency_order(cands):
    """Kahn's algorithm among candidates, lowest rank first, so blockers always precede."""
    ids = {s["id"] for s in cands}
    indeg = {s["id"]: 0 for s in cands}
    dependents = {s["id"]: [] for s in cands}
    for s in cands:
        for b in s.get("blocked_by", []):
            if b in ids:
                indeg[s["id"]] += 1
                dependents[b].append(s["id"])
    rank = {s["id"]: s["rank"] for s in cands}
    heap = [(rank[i], i) for i, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    out = []
    while heap:
        _, i = heapq.heappop(heap)
        out.append(i)
        for d in dependents[i]:
            indeg[d] -= 1
            if indeg[d] == 0:
                heapq.heappush(heap, (rank[d], d))
    if len(out) != len(cands):
        raise ValueError("dependency cycle among candidate stories")
    return out


def select_scope(state, params, ctx, role):
    stories = state["stories"]
    cap = state["capacity"]
    blocked_out = {e["id"] for e in state.get("excluded", [])} | set(state.get("pinned_out", []))
    openers = [s for s in stories if s["status"] == "open"]
    not_ready = [{"id": s["id"], "reason": s.get("dor_reason") or "fails Definition of Ready"}
                 for s in openers if not s.get("dor_ok", True)]
    ready = [s for s in openers if s.get("dor_ok", True)]
    unest = [s["id"] for s in ready if s.get("points") is None]
    cands = [s for s in ready if s.get("points") is not None and s["id"] not in blocked_out]
    by = _by_id(cands)
    pools = {"user": cap["user_value"], "enabler": cap["enabler"]}
    used, full = {"user": 0.0, "enabler": 0.0}, {"user": False, "enabler": False}
    scope, nxt = [], []
    for sid in _dependency_order(cands):
        s = by[sid]
        pool = "enabler" if _is_enabler(s) else "user"
        if not full[pool] and used[pool] + s["points"] <= pools[pool]:
            used[pool] += s["points"]
            scope.append(sid)
        else:
            full[pool] = True
            nxt.append(sid)
    return {"scope": scope, "next_release": nxt, "not_ready": not_ready, "unestimated": unest}


def _norm(text):
    return re.sub(r"\s+", "", text.lower())


def epic_coverage(stories, scope):
    scope = set(scope)
    rows = []
    epics = sorted({s["epic"] for s in stories if s.get("epic") and not _is_enabler(s)})
    for e in epics:
        group = [s for s in stories if s.get("epic") == e and not _is_enabler(s)]
        open_ = [s for s in group if s["status"] == "open"]
        in_rel = [s for s in group if s["id"] in scope]
        if not in_rel:
            continue
        if all(s["id"] in scope for s in open_):
            status = "Complete"
        else:
            slice1 = [s for s in group if "slice-1" in s.get("labels", [])]
            if slice1 and all(s["id"] in scope or s["status"] in SETTLED for s in slice1):
                status = "Working increment"
            else:
                status = "Incomplete"
        rows.append({"epic": e, "in_release": len(in_rel), "total": len(group), "status": status})
    return rows


def release_checks(state, params, ctx, role):
    stories = state["stories"]
    by = _by_id(stories)
    settled = {s["id"] for s in stories if s["status"] in SETTLED}
    scope = list(state["scope"])
    markers = {_norm(m) for m in ctx.settings["layer_markers"]}
    new, flags, waived = [], [], []

    def drop(sid, check, reason):
        if sid in scope:
            scope.remove(sid)
            new.append({"id": sid, "check": check, "reason": reason})

    for _ in range(10):
        before = len(new)
        # 5a dependency closure
        for sid in list(scope):
            for b in by[sid].get("blocked_by", []):
                if b in settled or (b in scope and scope.index(b) < scope.index(sid)):
                    continue
                drop(sid, "5a dependency closure",
                     f"blocked by {b}, which is not done, released or planned earlier in this release")
                break
        # 5b slice check
        for sid in list(scope):
            s = by[sid]
            tags = [_norm(t) for t in re.findall(r"\[([^\]]+)\]", s["title"])]
            if not any(t in markers for t in tags):
                continue
            partners = s.get("links", [])
            if not partners:
                flags.append({"id": sid, "check": "5b slice check",
                              "reason": "layer-only story with no linked counterpart: PO to confirm"})
            else:
                out = [p for p in partners if p not in scope and p not in settled]
                if out:
                    drop(sid, "5b slice check", f"counterpart {out[0]} is outside this release")
        # 5c feature coverage
        for row in epic_coverage(stories, scope):
            if row["status"] == "Incomplete":
                for s in stories:
                    if (s.get("epic") == row["epic"] and s["id"] in scope
                            and "feature-flag" not in s.get("labels", [])):
                        drop(s["id"], "5c feature coverage",
                             f"epic '{row['epic']}' would ship incomplete ({row['in_release']} of {row['total']})")
        # 5d testability
        for sid in list(scope):
            s = by[sid]
            exempt = "[no-qa]" in s["title"].lower() or "no-qa" in s.get("labels", [])
            ok = s.get("criteria") and {"TCC", "TCE"} <= set(s.get("tests", []))
            if not ok:
                if exempt:
                    waived.append(sid)
                else:
                    missing = [t for t in ("TCC", "TCE") if t not in s.get("tests", [])]
                    drop(sid, "5d testability",
                         "no acceptance criteria" if not s.get("criteria") else f"missing test sub-task {', '.join(missing)}")
        if len(new) == before:
            break

    seen = set()
    flags = [f for f in flags if not (f["id"] in seen or seen.add(f["id"]))]
    update = {"scope": scope, "excluded": state.get("excluded", []) + new, "scope_issues": new,
              "po_flags": flags, "waived": sorted(set(waived))}
    if new:
        update["reselects"] = state.get("reselects", 0) + 1
    return update


def plan_table(state, params, ctx, role):
    stories = state["stories"]
    by = _by_id(stories)
    scope = state["scope"]
    cap = state["capacity"]
    pts = lambda ids: sum(by[i]["points"] for i in ids)
    enablers = [i for i in scope if _is_enabler(by[i])]
    user = [i for i in scope if not _is_enabler(by[i])]
    by_epic = {}
    for i in user:
        by_epic.setdefault(by[i].get("epic") or "(no epic)", []).append(i)
    total = pts(scope)
    moved = list(state.get("excluded", [])) + [
        {"id": i, "check": "PO request", "reason": "PO asked to move this out"} for i in state.get("pinned_out", [])]
    risks = []
    if moved:
        risks.append(f"{len(moved)} stories were moved out by the checks or the PO.")
    if state.get("unestimated"):
        risks.append(f"{len(state['unestimated'])} ready stories have no estimate and are not in the sum.")
    if cap["total"] - total < 0:
        risks.append("Scope is above capacity.")
    questions = [f"{f['id']}: {f['reason']}" for f in state.get("po_flags", [])]
    questions.append("PO to confirm each slice works end to end: the checks prove nothing is missing, not that it works.")
    plan = {
        "release": state["release"]["name"], "start": state["release"]["start"], "end": state["release"]["end"],
        "sprints": len(state["sprints"]), "hardening_days": state["hardening"]["days"],
        "points": total, "user_points": pts(user), "enabler_points": pts(enablers),
        "capacity": cap["total"], "headroom": round(cap["total"] - total, 1),
        "scope_by_epic": [{"epic": e, "stories": ids, "points": pts(ids)} for e, ids in by_epic.items()],
        "coverage": epic_coverage(stories, scope),
        "enablers": [{"id": i, "title": by[i]["title"], "points": by[i]["points"]} for i in enablers],
        "enabler_share_pct": round(100 * pts(enablers) / cap["total"], 1) if cap["total"] else 0,
        "not_ready": state.get("not_ready", []), "unestimated": state.get("unestimated", []),
        "next_release": state.get("next_release", []), "moved_out": moved,
        "waived": state.get("waived", []), "risks": risks, "questions": questions,
    }
    return {"plan": plan, "reselects": 0}


# ---------------- steps 9 to 14 ----------------

def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:12]


def send_teams(state, params, ctx, role):
    payload = params["payload"]
    body = ({"plan": state["plan"], "summary": state.get("scope_summary", "")} if payload == "release_plan"
            else {"sprint_plan": state["sprint_plan"], "goals": state.get("sprint_goals", {})})
    digest = _hash(body)
    prior = [m for m in state.get("sent", []) if m["payload"] == payload]
    if prior and prior[-1]["hash"] == digest:
        return {}  # never send the same plan twice
    rec = ctx.send_teams(payload, len(prior) + 1, body)
    rec.update({"payload": payload, "revision": len(prior) + 1, "hash": digest})
    return {"sent": state.get("sent", []) + [rec]}


def plan_sprints(state, params, ctx, role):
    by = _by_id(state["stories"])
    per = state["capacity"]["per_sprint"]
    n = len(state["sprints"])
    used, placed, sprint_of, unplaced = [0.0] * n, [[] for _ in range(n)], {}, []
    for sid in state["scope"]:
        s = by[sid]
        lo = max([sprint_of[b] + 1 for b in s.get("blocked_by", []) if b in sprint_of] or [0])
        for i in range(lo, n):
            if used[i] + s["points"] <= per + 1e-9:
                used[i] += s["points"]
                placed[i].append(sid)
                sprint_of[sid] = i
                break
        else:
            unplaced.append({"id": sid, "reason": "no sprint with room after its blockers"})
    rows, warnings = [], []
    for i, sp in enumerate(state["sprints"]):
        ids = placed[i]
        rows.append({"n": sp["n"], "start": sp["start"], "end": sp["end"], "points": used[i],
                     "stories": ids, "capacity": per})
        if ids and all(_is_enabler(by[x]) for x in ids):
            warnings.append(f"Sprint {sp['n']} holds only enabling work: no demonstrable outcome.")
        if not ids:
            warnings.append(f"Sprint {sp['n']} has no stories.")
    return {"sprint_plan": {"rows": rows, "unplaced": unplaced, "warnings": warnings,
                            "not_ready": state.get("not_ready", [])}}


def jira_create_release(state, params, ctx, role):
    return {"jira_release": ctx.jira_create(state["release"], state["sprint_plan"])}


def write_audit(state, params, ctx, role):
    approvals = {k.replace("_ok", ""): {"approved": state.get(k), "by": state.get(f"{k}_by")}
                 for k in ("coach_ok", "po_ok", "sprint_ok", "jira_ok") if k in state}
    audit = {"quarter": state["quarter"], "rules_version": ctx.settings["rules_version"],
             "settings": ctx.settings, "capacity": state.get("capacity"), "plan": state.get("plan"),
             "approvals": approvals, "sent": [{k: m[k] for k in ("payload", "revision", "to", "at", "hash")}
                                              for m in state.get("sent", [])],
             "written_at": ctx.now()}
    return {"audit": audit}


RELEASE_IMPLS = {
    "jira_collect": jira_collect, "release_window": release_window, "cut_sprints": cut_sprints,
    "capacity": capacity, "select_scope": select_scope, "release_checks": release_checks,
    "plan_table": plan_table, "send_teams": send_teams,
    "plan_sprints": plan_sprints, 
    "jira_create_release": jira_create_release, "write_audit": write_audit,
}
