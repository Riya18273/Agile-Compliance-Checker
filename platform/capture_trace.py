"""Run a blueprint offline and write ui/data_<scenario>.json for the inspector page.

Usage: python capture_trace.py planner|sprint
Records, for every step: the node, the state change it made, the model role it used, what every
outgoing edge condition evaluated to, and a one-sentence note on what happened.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import yaml
from langgraph.types import Command

from engine import _rule_fn, compile_app, validate
from impls import IMPLS

scenario = sys.argv[1] if len(sys.argv) > 1 else "planner"


# ---------------------------------------------------------------- scenarios
def planner():
    from demo_planner import build
    reg, bp, ctx, logs = build()

    def insight(t, s):
        d = t["delta"]
        n = t["node"]
        if n == "capacity" and s.get("capacity"):
            c = s["capacity"]
            return (f"Capacity = average velocity {c['avg_velocity']} x {c['sprints']} sprints x (1 - {c['buffer_pct']}%) = "
                    f"{c['total']} points. {c['enabler']} of that is set aside for enablers.")
        if n == "checks":
            new = d.get("scope_issues") or []
            if new:
                names = ", ".join(f"{x['id']} by {x['check'].split(' ')[0]}" for x in new)
                return (f"{len(new)} stories moved out this pass ({names}). The issue list is not empty and the loop budget is "
                        "not used up, so the edge back to select_scope fires.")
            return "No new problems this pass, so the loop ends and the plan is built."
        if n == "select_scope":
            nr = (f" Not ready: " + ", ".join(f"{x['id']} ({x['reason']})" for x in d["not_ready"]) + ".") if d["not_ready"] else ""
            return f"Selected {len(d['scope'])} stories in dependency order until the pool was full. {len(d['next_release'])} go to the next release.{nr}"
        if n == "plan_table" and d.get("plan"):
            q = d["plan"]
            return f"{q['points']} points planned against {q['capacity']} capacity, {q['headroom']} spare. {len(q['moved_out'])} stories moved out in total."
        if n == "po_gate" and t["decision"] and not t["decision"].get("po_ok"):
            out = ", ".join((t["decision"].get("patch") or {}).get("pinned_out", []))
            return (f"The PO asked to move {out} out. The decision writes the feedback and bumps the revision counter, "
                    "so the under_budget rule sends the run back to select_scope.")
        if n == "send_release":
            rec = (d.get("sent") or [{}])[-1]
            return f"Release plan sent as revision {rec.get('revision')} (dry run). A changed plan goes out as a new revision; an identical one would be skipped."
        if n == "sprint_goals":
            return "The cheaper checker model wrote one goal per sprint. It cannot change points or stories."
        if n == "scope_summary":
            return "The drafter model writes text only. All numbers above it came from code."
        if n == "jira_create":
            return "The only write to Jira. It ran only because the separate jira_gate was approved."
        if n == "plan_sprints":
            sp = d["sprint_plan"]
            w = (" Warnings: " + " ".join(sp["warnings"])) if sp["warnings"] else ""
            return f"{len(sp['rows'])} sprints filled. Blockers sit in earlier sprints than the stories they block.{w}"
        return ""

    decisions = [
        ("coach_gate", {"coach_ok": True, "by": "Scrum coach"}),
        ("po_gate", {"po_ok": False, "feedback": "Compliance screening (MF-133) is not signed off. Move it out.",
                     "patch": {"pinned_out": ["MF-133"]}, "by": "Product Owner"}),
        ("coach_gate", {"coach_ok": True, "by": "Scrum coach"}),
        ("po_gate", {"po_ok": True, "by": "Product Owner"}),
        ("sprint_gate", {"sprint_ok": True, "by": "Scrum coach"}),
        ("jira_gate", {"jira_ok": True, "by": "Release manager"}),
    ]
    meta = {
        "doc_title": "Release planner blueprint run",
        "search": "An inspector for a LangGraph agent built from a blueprint. It shows the quarterly release planner as a graph, the node, rule and model registries behind it, and a 31-step offline run you can scrub through, with the edge conditions and state at every step. Resembles a workflow debugger or pipeline run viewer.",
        "title": "Quarterly release planner, run as a LangGraph blueprint",
        "intro": "The planner skill is a YAML file. Its nodes come from a node registry, its conditions from a rule registry and its models from a model registry. Scrub through the run to see which node fired, what every edge condition evaluated to, and what the state looked like after each step.",
        "note": "Offline run on sample data (stories MF-090 to MF-199, Q1 2027). Jira read, Teams send, Jira write and the two model nodes use stand-ins, so nothing was sent or written. The model names shown are the ones each role resolves to.",
        "tests_text": "Offline tests: <b>49 planner + 17 engine</b> checks pass",
        "yaml_name": "quarterly_release_planner.yaml",
        "loops_text": "Every cycle passes through an under_budget edge, so a loop cannot run forever. Here: scope re-selection (2), coach changes (2), PO changes (2).",
        "fx_text": "Teams sends and the Jira write cannot be reached from START without passing a human gate.",
        "settings_title": "Team settings used by this run",
        "settings_sub": "Demo values. On the real project these come from the team rules file. The PO sets the enabler share.",
    }
    spec = {"main": ["collect", "window", "sprints", "capacity", "select_scope", "checks", "plan_table", "scope_summary",
                     "coach_gate", "send_release", "po_gate", "plan_sprints", "sprint_goals", "sprint_gate",
                     "send_sprints", "jira_gate", "jira_create", "audit"],
            "side": {"missing_data_gate": "select_scope"},
            "lanes": {"checks": [1, "loop (max 2)"], "coach_gate": [2, "coach changes (max 2)"], "po_gate": [3, "PO changes (max 2)"]}}
    return dict(reg=reg, bp=bp, ctx=ctx, logs=logs, initial={"quarter": "2027-Q1"}, decisions=decisions,
                insight=insight, meta=meta, spec=spec, yaml="quarterly_release_planner.yaml")


def sprint():
    from demo_sprint import build
    reg, bp, ctx, logs = build()

    def insight(t, s):
        d, n = t["delta"], t["node"]
        if n == "rules":
            return (f"Loaded {os.path.basename(d['rules_source'])} (version {d['rules_version']}) through the project's load_rules. "
                    "An unknown Definition of Ready item would stop the run here.")
        if n == "fetch":
            return (f"Read {d['sprint']['name']}: {len(d['issues'])} issues, and points finished in the last "
                    f"{len(d['points_history'])} closed sprints {d['points_history']}. Read-only.")
        if n == "checks":
            fails = sum(1 for f in d["findings"] if f["severity"] == "fail" and not f["waived"])
            return (f"Ran the project's check_planning on {d['items_checked']} work items: {len(d['findings'])} findings, "
                    f"{fails} unwaived fails. Average velocity {d['velocity_avg']:g}. No check is written in the platform.")
        if n == "score":
            sc = d["score"]
            return (f"Verdict {sc['verdict']}: {sc['fail']} fail, {sc['warn']} warn, {sc['waived']} waived. "
                    "Waived findings are shown in the report but never counted.")
        if n == "find_ac":
            q = d["ac_review_queue"]
            return (f"Code found {len(q)} stories that pass the criteria count but show no negative case ({', '.join(q)}). "
                    "Only these go to a model, so the has_items rule sends the run to ac_review.")
        if n == "ac_review":
            return "The mid-tier model judged each queued story. Its answer is advice, kept apart from the findings."
        if n == "summary":
            return "The small model wrote the read-aloud summary. It cannot change a finding or the verdict."
        if n == "report":
            return "Report built: every row cites an issue key, or the sprint for sprint-level rules."
        return ""

    meta = {
        "doc_title": "Sprint compliance blueprint run",
        "search": "An inspector for a LangGraph agent built from a blueprint. It shows the sprint planning compliance check as a graph, the registries behind it, and an offline run you can step through, with the edge conditions, findings and state at every step. Resembles a workflow debugger or audit report viewer.",
        "title": "Sprint planning compliance, run as a LangGraph blueprint",
        "intro": "The skill is a YAML file whose nodes call your own agent/checks.py. Code finds every violation. A model only words the coach summary and judges stories whose criteria are ambiguous. Step through the run to see each node, what its edge conditions evaluated to, and the state after each step.",
        "note": "Offline run on a made-up sprint (MF-301 to MF-310). The checks and the rules loader are your project's own code, called through a bridge. The Jira read and the two model calls are stand-ins, so no model was called. The model names are what each tier resolves to.",
        "tests_text": "Offline tests: <b>32 sprint + 17 engine</b> checks pass",
        "yaml_name": "sprint_planning_compliance.yaml",
        "loops_text": "This blueprint has no loops. If one were added, the validator would reject it unless it passed through an under_budget edge.",
        "fx_text": "No node here changes Jira or sends a message, so there is nothing to put behind a gate. The one gate is a pause that asks for a missing sprint; it was not taken in this run.",
        "settings_title": "Team rules used by this run",
        "settings_sub": "Loaded by the project's own rules loader: the demo file overrides the built-in defaults. A waiver turns a finding into 'waived' in the report; it never turns it into a pass.",
    }
    spec = {"main": ["rules", "fetch", "checks", "score", "find_ac", "summary", "report"],
            "side": {"input_gate": "checks", "ac_review": "summary"}, "lanes": {}}
    return dict(reg=reg, bp=bp, ctx=ctx, logs=logs, initial={"team": "demo-squad"}, decisions=[],
                insight=insight, meta=meta, spec=spec)


def ac():
    from demo_ac import build
    reg, bp, ctx, logs = build()
    ctx.settings = {"rules file": "settings/demo_rules.yaml", "horizon_items": 10, "max_drafts": 7,
                    "minimum scenarios": "from the Definition of Ready (acceptance_criteria_min)", "require_negative_case": True,
                    "allowed_projects": ["MF"], "heading": "Acceptance Criteria",
                    "drafter model": reg.model_for("drafter")}

    def insight(t, s):
        d, n = t["delta"], t["node"]
        if n == "rules":
            return "Loaded the team rules through the project's load_rules. The Definition of Ready sets the minimum number of scenarios."
        if n == "fetch":
            return f"Read the ranked backlog ({len(d['issues'])} issues) and the epics they belong to. Read-only."
        if n == "find":
            return (f"Code queued {len(d['draft_queue'])} stories with fewer than {d['min_scenarios']} criteria: {', '.join(d['draft_queue'])}. "
                    "Done stories, epics, stories that already have criteria and stories beyond the horizon or the cap are left out.")
        if n == "draft":
            return "The mid-tier model drafted scenarios for the queued stories. It cannot add a story, and nothing it writes is trusted yet."
        if n == "check":
            drop = d["dropped_drafts"]
            return (f"{len(d['valid_drafts'])} drafts passed the format check. " +
                    (" ".join(f"{k} dropped: {'; '.join(v)}." for k, v in drop.items()) if drop else "") +
                    " A failed draft is dropped, never repaired.")
        if n == "review_gate":
            return "A person decided per story: approve, reject, or edit a scenario first. Stories with no decision stay pending. Nothing has been read for a write yet."
        if n == "plan":
            sk = d["skipped_writes"]
            return (f"Dry run of the Jira write: {len(d['write_plan'])} stories would get criteria appended. " +
                    " ".join(f"{k}: {v}." for k, v in sk.items()))
        if n == "write_gate":
            return "A second, separate approval for the exact text the dry run shows. Without it nothing is written."
        if n == "append":
            return f"Appended the approved criteria under the heading for {len(d['written'])} stories. Append only; the original description is untouched."
        if n == "report":
            return "Report built from the state: one result per queued story."
        return ""

    edit = [{"given": "an agent on the statements page", "when": "a month with no activity is chosen", "then": "an empty file with headers is offered", "negative": False},
            {"given": "an agent on the statements page", "when": "a future month is chosen", "then": "the export is refused with a message", "negative": True}]
    decisions = [
        ("review_gate", {"review_done": True, "by": "Product Owner",
                         "patch": {"approved_keys": ["MF-401", "MF-405", "XX-409", "MF-410"], "rejected_keys": ["MF-406"], "edited_drafts": {"MF-405": edit}}}),
        ("write_gate", {"write_ok": True, "by": "Product Owner"}),
    ]
    meta = {
        "doc_title": "Acceptance criteria drafter blueprint run",
        "search": "An inspector for a LangGraph agent built from a blueprint. It shows the acceptance criteria drafter as a graph, the registries behind it, and an offline run with two human approvals you can step through, with the edge conditions and state at every step. Resembles a workflow debugger or approval pipeline viewer.",
        "title": "Acceptance criteria drafter, run as a LangGraph blueprint",
        "intro": "Code finds the stories that lack criteria and checks every draft. A mid-tier model only writes the scenario text. A person approves or edits each draft, and then approves the exact Jira write separately. Step through the run to see each node, its edge conditions and the state after it.",
        "note": "Offline run on a made-up backlog (MF-401 to MF-421). The Jira read, the Jira write and the model are stand-ins, so nothing was sent or written. The finding, checking and write-planning code is the real code. The model name is what the drafter tier resolves to.",
        "tests_text": "Offline tests: <b>43 drafter + 17 model node + 17 engine</b> checks pass",
        "yaml_name": "acceptance_criteria_drafter.yaml",
        "loops_text": "This blueprint has no loops: a draft that fails the format check is dropped, not retried.",
        "fx_text": "The Jira append is the only side effect. It cannot be reached from START without passing the review gate, and in this blueprint it also waits behind a second write gate.",
        "settings_title": "Settings used by this run",
        "settings_sub": "Blueprint parameters and the team rules the run used. Allowed projects is required configuration: there is no default.",
    }
    spec = {"main": ["rules", "fetch", "find", "draft", "check", "review_gate", "plan", "write_gate", "append", "report"], "side": {}, "lanes": {}}
    return dict(reg=reg, bp=bp, ctx=ctx, logs=logs, initial={"team": "demo-squad", "board": 5}, decisions=decisions,
                insight=insight, meta=meta, spec=spec)


def estimate():
    from demo_estimate import build
    reg, bp, ctx, logs = build()
    ctx.settings = {"rules file": "settings/demo_rules.yaml", "sprint-start window (days)": 1, "history_sprints": 6, "min_comparables": 3,
                    "steps_apart_to_flag": 2, "size_tolerance": 1, "max_rows": 10, "point_scale": [1, 2, 3, 5, 8, 13], "split_threshold": 5,
                    "llm_checks (Negotiable, Valuable)": "on in this run", "drafter model": reg.model_for("drafter")}

    def insight(t, s):
        d, n = t["delta"], t["node"]
        if n == "rules":
            return "Loaded the team rules through the project's load_rules: the point scale, split threshold and Definition of Ready come from here."
        if n == "fetch":
            return f"Read {d['sprint']['name']} and its {len(d['issues'])} issues. Read-only. This node is shared with the sprint compliance blueprint."
        if n == "window":
            return d["window_note"] + " If it were outside the window, the run would skip straight to the card and nothing would be posted."
        if n == "history":
            return f"{len(d['history'])} finished work items from the last closed sprints, each story once. These are the only candidates for 'similar'."
        if n == "invest":
            ks = sorted({f['issue_key'] for f in d['invest_findings']})
            return (f"The project's own invest_findings checked {d['items_checked']} work items: {len(d['invest_findings'])} gaps on {', '.join(ks)}. "
                    "Independent, Estimable, Small and Testable need no model.")
        if n == "similar":
            sh = [k for k, v in d["suggestions"].items() if v["shown"]]
            return (f"Compared each estimated story with finished stories in the same epic or component with shared title words and similar size. "
                    f"A suggestion is shown only with at least {d['min_comparables']} comparables and a big enough difference: {', '.join(sh) or 'none'}. "
                    f"{len(d['few_comparables'])} stories had too few comparables, so they get no number.")
        if n == "pick":
            return f"Chose {len(d['judge_queue'])} stories for the optional model check. It was switched on for this run (llm_checks)."
        if n == "judge":
            return "The mid-tier model gave an advisory yes or no on Negotiable and Valuable. It cannot change a gap or a suggested number."
        if n == "card":
            return f"Built the card: {len(d['card_rows'])} rows. It names stories, never people, and states what was not checked. Nothing has been posted."
        if n == "post_gate":
            return "A person reads the exact card and approves posting it. Without this approval the post node cannot run."
        if n == "post":
            return f"Card {d['posted']['key']}: {d['posted']['result']}. A card for the same sprint is never posted twice."
        return ""

    meta = {
        "doc_title": "Story estimate and INVEST review blueprint run",
        "search": "An inspector for a LangGraph agent built from a blueprint. It shows the story estimate and INVEST review as a graph, the registries behind it, and an offline run you can step through, with the edge conditions, suggested points and state at every step. Resembles a workflow debugger or review pipeline viewer.",
        "title": "Story estimate and INVEST review, run as a LangGraph blueprint",
        "intro": "On the day a sprint starts, code finds the INVEST gaps with your own estimate_review.py and suggests points from similar finished stories, always with the stories it compared. A model only adds an advisory view on Negotiable and Valuable. A person approves the card before it is posted, once per sprint.",
        "note": "Offline run on a made-up sprint (MF-501 to MF-508) and six closed sprints of history. The Jira reads, the Teams post and the model are stand-ins, so nothing was sent. The INVEST gaps are your project's own code; the similar-story suggestion is new in the platform, because the skill specifies it and the project has not built it.",
        "tests_text": "Offline tests: <b>42 estimate review + 17 model node + 17 engine</b> checks pass",
        "yaml_name": "story_estimate_invest_review.yaml",
        "loops_text": "This blueprint has no loops.",
        "fx_text": "Posting the card is the only side effect. It cannot be reached from START without passing the post gate. Nothing is ever written to Jira.",
        "settings_title": "Settings used by this run",
        "settings_sub": "Blueprint parameters and the team rules the run used. The thresholds are data in the blueprint, not code.",
    }
    spec = {"main": ["rules", "fetch", "window", "history", "invest", "similar", "pick", "judge", "card", "post_gate", "post"],
            "side": {"input_gate": "window"}, "lanes": {}}
    return dict(reg=reg, bp=bp, ctx=ctx, logs=logs, initial={"team": "demo-squad", "board": 5, "sprint_ref": "active", "llm_checks": True},
                decisions=[("post_gate", {"post_ok": True, "by": "Scrum coach"})], insight=insight, meta=meta, spec=spec)


sc = {"planner": planner, "sprint": sprint, "ac": ac, "estimate": estimate}[scenario]()
reg, bp, ctx = sc["reg"], sc["bp"], sc["ctx"]
app = compile_app(bp, reg, IMPLS, ctx)
cfg = {"configurable": {"thread_id": "ui-" + scenario}}
nodes = {n.id: n for n in bp.nodes}
out_edges = {}
for e in bp.edges:
    out_edges.setdefault(e.from_, []).append(e)

state = dict(sc["initial"])
trace, pending, current = [], None, {}


def conditions_after(node_id):
    rows, chosen = [], None
    for e in out_edges.get(node_id, []):
        if e.when is not None:
            res = _rule_fn(e.when.rule, e.when.args, reg)(state)
            rows.append({"to": e.to, "rule": e.when.rule, "args": e.when.args, "result": bool(res), "default": False})
            if res and chosen is None:
                chosen = e.to
        else:
            rows.append({"to": e.to, "rule": None, "args": {}, "result": None, "default": True})
    if chosen is None:
        chosen = next(r["to"] for r in rows if r["default"])
    for r in rows:
        r["chosen"] = r["to"] == chosen
    return rows, chosen


def record(node_id, update):
    state.update(update)
    n = nodes[node_id]
    role = reg.role_of(n)
    rows, chosen = conditions_after(node_id)
    t = {"i": len(trace), "node": node_id, "type": n.type, "delta": update, "role": role,
         "model": reg.model_for(role) if role else None, "decision": current.get(node_id), "conditions": rows, "next": chosen}
    t["insight"] = sc["insight"](t, state)
    trace.append(t)


def drive(inp):
    global pending
    pending = None
    for ev in app.stream(inp, cfg, stream_mode="updates"):
        for k, v in ev.items():
            if k == "__interrupt__":
                pending = v[0].value
            else:
                record(k, v or {})


drive(dict(state))
for gate, decision in sc["decisions"]:
    assert pending, gate
    current.clear()
    current[gate] = decision
    drive(Command(resume=decision))
assert pending is None, pending

used_by_node, used_by_rule, roles_used = {}, {}, {}
for n in bp.nodes:
    used_by_node.setdefault(n.type, []).append(n.id)
    r = reg.role_of(n)
    if r:
        roles_used.setdefault(r, []).append(n.id)
for e in bp.edges:
    if e.when:
        used_by_rule.setdefault(e.when.rule, []).append(f"{e.from_}→{e.to}")

registry = {
    "node_types": [{"name": k, "description": v.get("description", ""), "params": v.get("params", {}),
                    "reads": v.get("reads", []), "writes": v.get("writes", []), "writes_if": v.get("writes_if", {}),
                    "model_role": v.get("model_role"), "pauses": bool(v.get("pauses")),
                    "side_effect": bool(v.get("side_effect")), "used_by": used_by_node.get(k, [])}
                   for k, v in reg.node_types.items()],
    "rules": [{"name": k, "op": v["op"], "field": v.get("field"), "counter": v.get("counter"), "value": v.get("value"),
               "args": v.get("args", {}), "used_by": used_by_rule.get(k, [])} for k, v in reg.rules.items()],
    "models": [{"role": k, "tier": v.get("tier"), "model": reg.model_for(k), "env": v["env"], "purpose": v["purpose"],
                "used_by": roles_used.get(k, [])} for k, v in reg.models.items()],
    "settings": ({k: v for k, v in ctx.settings.items()} if ctx.settings else {
        "rules file": os.path.basename(state["rules_source"]) + " (version " + state["rules_version"] + ")",
        "velocity": state["rules"]["velocity"],
        "story.split_threshold": state["rules"]["story"]["split_threshold"],
        "story.point_scale": state["rules"]["story"]["point_scale"],
        "story.definition_of_ready": state["rules"]["story"]["definition_of_ready"],
        "waivers": state["rules"]["waivers"]}),
}
blueprint = {
    "name": bp.name, "version": bp.version, "state": bp.state,
    "nodes": [{"id": n.id, "type": n.type, "params": n.params,
               "pauses": bool(reg.node_types[n.type].get("pauses")), "side_effect": bool(reg.node_types[n.type].get("side_effect")),
               "role": reg.role_of(n)} for n in bp.nodes],
    "edges": [{"from": e.from_, "to": e.to, "default": e.when is None, "rule": e.when.rule if e.when else None,
               "args": e.when.args if e.when else {}} for e in bp.edges],
}
bp_file = sc["meta"]["yaml_name"]
data = {"blueprint": blueprint, "registry": registry, "trace": trace, "validation_errors": validate(bp, reg),
        "blueprint_yaml": open(os.path.join(HERE, "blueprints", bp_file), encoding="utf-8").read(),
        "meta": sc["meta"], "layout_spec": sc["spec"]}
os.makedirs(os.path.join(HERE, "ui"), exist_ok=True)
json.dump(data, open(os.path.join(HERE, "ui", f"data_{scenario}.json"), "w", encoding="utf-8"), default=str)
print(scenario, "steps", len(trace), "errors", data["validation_errors"])
print([t["node"] for t in trace])
