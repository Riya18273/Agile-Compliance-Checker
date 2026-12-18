"""Node implementations for sprint planning compliance.

The rules live in the project's agent/ package and are called through agent_bridge.
Nothing here re-implements a check. Issues and sprints are stored in state as plain
dicts (dates as ISO text) and rebuilt into the project's own Issue and Sprint objects
when a check runs.
Signature: impl(state, params, ctx, model_role) -> dict of state updates.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from datetime import date, datetime

import agent_bridge

_ISSUE_DT = ("updated", "status_changed", "first_sprint_tagged_at", "first_status_change", "created")
_SPRINT_DT = ("start", "end", "complete")


def _iso(o):
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, dict):
        return {k: _iso(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_iso(v) for v in o]
    return o


def _dt(s):
    return datetime.fromisoformat(s) if s else None


def issue_to_dict(issue) -> dict:
    return _iso(asdict(issue))


def issue_from_dict(d: dict):
    _, _, jira = agent_bridge.agent()
    d = dict(d)
    for f in _ISSUE_DT:
        d[f] = _dt(d.get(f))
    d["worklogs"] = [{**w, "started": _dt(w.get("started")), "created": _dt(w.get("created"))}
                     for w in d.get("worklogs", [])]
    return jira.Issue(**d)


def sprint_to_dict(sprint) -> dict:
    return _iso(asdict(sprint))


def sprint_from_dict(d: dict):
    _, _, jira = agent_bridge.agent()
    d = dict(d)
    for f in _SPRINT_DT:
        d[f] = _dt(d.get(f))
    return jira.Sprint(**d)


def load_team_rules(state, params, ctx, role):
    _, rules_mod, _ = agent_bridge.agent()
    rules, version, source = rules_mod.load_rules(state["team"], path=ctx.rules_path)
    return {"rules": rules, "rules_version": version, "rules_source": str(source),
            "unbuilt_rules": rules_mod.unbuilt_rules(rules)}


def jira_fetch_sprint(state, params, ctx, role):
    data = ctx.fetch_sprint(state)
    sp = data["sprint"]
    return {"sprint": sprint_to_dict(sp) if sp else {},
            "issues": [issue_to_dict(i) for i in data["issues"]],
            "points_history": list(data["points_history"])}


def sprint_checks(state, params, ctx, role):
    checks, _, _ = agent_bridge.agent()
    rules = state["rules"]
    avg = checks.velocity_average(state["points_history"], rules["velocity"]["window_sprints"])
    issues = [issue_from_dict(d) for d in state["issues"]]
    found = checks.check_planning(sprint_from_dict(state["sprint"]), issues, avg, rules, ctx.today())
    return {"velocity_avg": avg, "items_checked": len(checks.work_items(issues, rules)),
            "findings": [f.to_dict() for f in found]}


def score_findings(state, params, ctx, role):
    per_rule: dict[str, dict] = {}
    totals = {"fail": 0, "warn": 0, "info": 0, "waived": 0}
    for f in state["findings"]:
        key = "waived" if f["waived"] else f["severity"]
        per_rule.setdefault(f["rule"], {"fail": 0, "warn": 0, "info": 0, "waived": 0})[key] += 1
        totals[key] += 1
    verdict = "fail" if totals["fail"] else ("pass with warnings" if totals["warn"] else "pass")
    return {"score": {"verdict": verdict, "per_rule": per_rule, "items_checked": state["items_checked"], **totals}}


# A story that passes the criteria count but shows none of these words has no obvious negative case.
_NEGATIVE = re.compile(r"\b(not|no|never|invalid|incorrect|wrong|reject\w*|fail\w*|error|cannot|can't|denied|"
                       r"expired|insufficient|without|unauthori[sz]ed)\b", re.I)


def find_ambiguous_ac(state, params, ctx, role):
    checks, rules_mod, _ = agent_bridge.agent()
    rules = state["rules"]
    on, cfg = rules_mod.dor_item(rules["story"].get("definition_of_ready", []), "acceptance_criteria_min")
    need = cfg.get("value", 2) if on else 1
    queue = []
    for i in checks.work_items([issue_from_dict(d) for d in state["issues"]], rules):
        text = i.ac_text or i.description
        if checks.count_criteria(i) >= need and not _NEGATIVE.search(text):
            queue.append(i.key)
    return {"ac_review_queue": queue[: params.get("max_items", 5)]}


_ORDER = {"fail": 0, "warn": 1, "info": 2}


def render_report(state, params, ctx, role):
    name = state["sprint"].get("name", "the sprint")
    rows = sorted(state["findings"], key=lambda f: (bool(f["waived"]), _ORDER[f["severity"]]))
    lines = [f"## Sprint planning compliance: {name}", "",
             f"Rules: {state['rules_source']} (version {state['rules_version']}). "
             f"{state['score']['items_checked']} work items checked.", "",
             "| Rule | Status | Evidence | Suggested fix |", "|---|---|---|---|"]
    for f in rows:
        status = f"waived ({f['waived']})" if f["waived"] else f["severity"]
        cite = f["issue_key"] or f"sprint '{name}'"
        lines.append(f"| {f['rule']} | {status} | {cite}: {f['evidence']} | {f['suggestion']} |")
    s = state["score"]
    lines += ["", f"**Verdict: {s['verdict']}.** {s['fail']} fail, {s['warn']} warn, {s['info']} info, "
                  f"{s['waived']} waived."]
    review = state.get("ac_review") or {}
    if review:
        lines += ["", "Advisory, from the model (not a finding):"]
        lines += [f"- {k}: {'negative case found' if v['negative_case'] else 'no negative case'}. {v['reason']}"
                  for k, v in review.items()]
    lines += ["", state.get("coach_summary", "")]
    return {"report_md": "\n".join(lines)}


SPRINT_IMPLS = {
    "load_team_rules": load_team_rules, "jira_fetch_sprint": jira_fetch_sprint, "sprint_checks": sprint_checks,
    "score_findings": score_findings, "find_ambiguous_ac": find_ambiguous_ac, "render_report": render_report,
}
