"""Node implementations for the story estimate and INVEST review blueprint.

The INVEST gaps come from the project's own agent/estimate_review.py. The suggested points from similar finished stories is new here:
the skill specifies it but the project has not built it. Code picks the comparables and the number; a model (only when switched on)
adds an advisory yes/no on Negotiable and Valuable and can never change a gap or a suggestion.
"""
from __future__ import annotations

import re
import statistics
from datetime import datetime

import agent_bridge
from sprint_impls import issue_from_dict, issue_to_dict

_STOP = {"with", "from", "that", "this", "into", "when", "then", "have", "will", "able", "allow", "user", "users", "page", "add", "new",
         "the", "and", "for", "all", "not", "are", "can", "show", "view", "make", "update", "support"}
LABELS = {"independent": "Independent", "estimable": "Estimable", "small": "Small", "testable": "Testable"}


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if len(w) > 3 and w not in _STOP}


def _scope(state):
    """The work items this run reviews, in sprint rank order (all of them, or the one story named by only_key)."""
    checks, _, _ = agent_bridge.agent()
    items = checks.work_items([issue_from_dict(d) for d in state["issues"]], state["rules"])
    return [i for i in items if i.key == state["only_key"]] if state.get("only_key") else items


def sprint_window(state, params, ctx, role):
    """The card is built on the day the sprint starts, or within trigger_window_days. A preview or a one-story run ignores the window."""
    sp = state["sprint"]
    start = datetime.fromisoformat(sp["start"]) if sp.get("start") else None
    window = params.get("trigger_window_days", 1)
    if state.get("preview") or state.get("only_key"):
        return {"in_window": True, "window_note": "Preview or single-story run: the sprint-start window is ignored."}
    if start is None:
        return {"in_window": False, "window_note": f"Sprint '{sp.get('name')}' has no start date, so the sprint-start window cannot be checked."}
    days = (ctx.today() - start.date()).days
    ok = 0 <= days <= window
    note = (f"Sprint '{sp['name']}' started {days} day(s) ago: inside the {window}-day window." if ok
            else f"Sprint '{sp['name']}' started {days} day(s) ago: outside the {window}-day window, so no review card is built.")
    return {"in_window": ok, "window_note": note}


def jira_fetch_history(state, params, ctx, role):
    """Finished work items from the last N closed sprints, each story once (a story carried through several sprints is one comparable)."""
    checks, _, _ = agent_bridge.agent()
    raw = ctx.fetch_history(state, params.get("history_sprints", 6))
    seen, out = set(), []
    for i in checks.work_items(raw, state["rules"]):
        if i.status_category == "done" and i.key not in seen:
            seen.add(i.key)
            out.append(issue_to_dict(i))
    return {"history": out}


def invest_review(state, params, ctx, role):
    checks, _, _ = agent_bridge.agent()
    er = agent_bridge.module("estimate_review")
    scope = _scope(state)
    notes = []
    if state.get("only_key") and not scope:
        notes.append(f"{state['only_key']} is not a work item in the sprint '{state['sprint'].get('name')}'")
    found = er.invest_findings(scope, state["rules"], ctx.today())
    return {"invest_findings": [f.to_dict() for f in found], "items_checked": len(scope),
            "scope_keys": [i.key for i in scope], "notes": notes}


def similar_points(state, params, ctx, role):
    checks, _, _ = agent_bridge.agent()
    rules, scale = state["rules"], state["rules"]["story"]["point_scale"]
    need, flag, tol = params.get("min_comparables", 3), params.get("steps_apart_to_flag", 2), params.get("size_tolerance", 1)
    history = [h for h in (issue_from_dict(d) for d in state["history"]) if h.points is not None]
    suggestions, few = {}, {}
    for s in _scope(state):
        if s.points is None or s.points not in scale:
            continue                      # no number to compare: the Estimable gap already says so
        sw, sc, ss = _words(s.summary), checks.count_criteria(s), len(s.subtask_types)
        comps = [h for h in history if h.key != s.key
                 and ((s.epic and h.epic == s.epic) or set(s.components) & set(h.components))
                 and sw & _words(h.summary)
                 and abs(checks.count_criteria(h) - sc) <= tol and abs(len(h.subtask_types) - ss) <= tol]
        if len(comps) < need:
            few[s.key] = len(comps)
            continue
        med = statistics.median(h.points for h in comps)
        sug = min(scale, key=lambda v: (abs(v - med), v))          # nearest on the scale; a tie goes to the smaller value
        steps = abs(scale.index(s.points) - scale.index(sug))
        timed = [h for h in comps if h.time_spent_seconds]
        hpp = round(sum(h.time_spent_seconds for h in timed) / 3600 / sum(h.points for h in timed), 1) if timed else None
        suggestions[s.key] = {"current": s.points, "suggested": sug, "median": med, "steps": steps, "shown": steps >= flag,
                              "comparables": [{"key": h.key, "points": h.points} for h in comps], "hours_per_point": hpp}
    return {"suggestions": suggestions, "few_comparables": few, "min_comparables": need}


def pick_for_judgment(state, params, ctx, role):
    return {"judge_queue": [i.key for i in _scope(state)][: params.get("max_judged", 10)]}


def build_estimate_card(state, params, ctx, role):
    er = agent_bridge.module("estimate_review")
    checks, _, _ = agent_bridge.agent()
    sp, cap = state["sprint"], params.get("max_rows", 10)
    title = f"Story review at sprint start: {sp.get('name')}"
    notes = list(state.get("notes") or [])
    if not state.get("in_window"):
        text = state["window_note"]
        return {"card": {"key": None, "title": title, "text": text, "columns": [], "rows": [], "button_keys": [], "notes": notes},
                "card_rows": [], "card_ready": False, "report_md": f"## {title}\n\n{text}"}
    findings = [checks.Finding(**d) for d in state["invest_findings"]]
    gaps = er.gaps_by_story(findings)
    sugg, few, judg = state.get("suggestions") or {}, state.get("few_comparables") or {}, state.get("judgment") or {}
    by = {d["key"]: d for d in state["issues"]}
    advice = {k: j for k, j in judg.items() if k in by and isinstance(j, dict)}
    flagged_by_model = {k for k, j in advice.items() if any(isinstance(j.get(x), dict) and j[x].get("ok") is False for x in ("negotiable", "valuable"))}
    keys = [k for k in state["scope_keys"] if k in gaps or (k in sugg and sugg[k]["shown"]) or k in flagged_by_model]
    rows = []
    for k in keys:
        d, remarks = by[k], []
        pts = f"{d['points']:g}" if d["points"] is not None else "none"
        sg = sugg.get(k)
        if k in gaps:
            remarks.append("; ".join(f.evidence for f in gaps[k]))
        if sg and sg["shown"]:
            comp = ", ".join(f"{c['key']} {c['points']:g} pts" for c in sg["comparables"])
            hp = f"; about {sg['hours_per_point']:g} h per point where time was logged" if sg["hours_per_point"] else ""
            remarks.append(f"{len(sg['comparables'])} similar finished stories: {comp}, median {sg['median']:g}{hp}")
        elif k in few:
            remarks.append(f"not enough similar stories ({few[k]} of {state['min_comparables']} needed), so no suggested points")
        if k in advice:
            parts = [f"{x.capitalize()}: {'yes' if advice[k][x].get('ok') else 'no'}, {advice[k][x].get('reason', '')}".strip(", ")
                     for x in ("negotiable", "valuable") if isinstance(advice[k].get(x), dict)]
            if parts:
                remarks.append("Advisory (model, for discussion): " + " / ".join(parts))
        rows.append([k, d["summary"][:45], pts, str(sg["suggested"]) if sg and sg["shown"] else "-",
                     ", ".join(LABELS[f.rule.split("_", 1)[1]] for f in gaps.get(k, [])) or "-", " / ".join(remarks)])
    checked = state["items_checked"]
    checks_named = "Independent, Estimable, Small and Testable" + (" are checked from the data; Negotiable and Valuable come from a model as advice" if judg
                                                                  else " are checked from the data; Negotiable and Valuable are not checked")
    if not rows:
        text = f"{checked} stories checked: no estimate or INVEST concerns found. {checks_named}."
    else:
        text = (f"{len(rows)} of {checked} stories have a gap or an estimate that differs from similar finished stories. {checks_named}. "
                "A proposal for the team to discuss: nothing changes in Jira."
                + (f" The first {cap} are listed; the button opens all {len(rows)}." if len(rows) > cap else ""))
    if few:
        text += f" For {len(few)} stories there were not enough similar finished stories to suggest points."
    shown = rows[:cap]
    key = f"{sp['id']}:estimate" + (f":{state['only_key']}" if state.get("only_key") else "")
    cols = ["Key", "Title", "Points now", "Points suggested", "INVEST gaps", "Remarks"]
    md = [f"## {title}", "", text, ""]
    if shown:
        md += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(r) + " |" for r in shown]
    card = {"key": key, "title": title, "text": text, "columns": cols, "rows": shown, "button_keys": keys, "notes": notes}
    return {"card": card, "card_rows": shown, "card_ready": True, "report_md": "\n".join(md + [f"\n_{n}_" for n in notes])}


def post_card(state, params, ctx, role):
    """The only outbound action: post the approved card once. The sender refuses a card key it has already posted (teams_card keeps a log of sent keys)."""
    result = ctx.send_card(state["card"]["key"], state["card"])
    return {"posted": {"key": state["card"]["key"], "result": result}}


EST_IMPLS = {"sprint_window": sprint_window, "jira_fetch_history": jira_fetch_history, "invest_review": invest_review,
             "similar_points": similar_points, "pick_for_judgment": pick_for_judgment, "build_estimate_card": build_estimate_card,
             "post_card": post_card}
