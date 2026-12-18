"""Node implementations for the acceptance-criteria-drafter blueprint.

Code finds the stories, checks every draft and decides what may be written. The model only drafts the scenario text.
The only write is appending criteria under a heading in a story's description, and only after two human gates.
"""
from __future__ import annotations

import hashlib

import agent_bridge
from sprint_impls import issue_from_dict, issue_to_dict


def fingerprint(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def _need(rules: dict) -> int:
    _, rules_mod, _ = agent_bridge.agent()
    on, cfg = rules_mod.dor_item(rules["story"].get("definition_of_ready", []), "acceptance_criteria_min")
    return int(cfg.get("value", 2)) if on else 2


def scenario_problems(scenarios, need: int, require_negative: bool) -> list[str]:
    """The format check from the skill. Returns the reasons a draft fails (empty list = it passes). Never repairs a draft."""
    if not isinstance(scenarios, list):
        return ["scenarios is not a list"]
    problems, seen = [], set()
    if len(scenarios) < need:
        problems.append(f"{len(scenarios)} scenario(s), needs at least {need}")
    for n, s in enumerate(scenarios, 1):
        if not isinstance(s, dict):
            problems.append(f"scenario {n} is not an object")
            continue
        missing = [p for p in ("given", "when", "then") if not str(s.get(p) or "").strip()]
        if missing:
            problems.append(f"scenario {n} has no {', '.join(missing)}")
            continue
        sig = tuple(" ".join(str(s[p]).lower().split()) for p in ("given", "when", "then"))
        if sig in seen:
            problems.append(f"scenario {n} repeats an earlier one")
        seen.add(sig)
    if require_negative and not any(isinstance(s, dict) and s.get("negative") is True for s in scenarios):
        problems.append("no negative case")
    return problems


def scenario_lines(scenarios: list[dict]) -> list[str]:
    return [f"Given {s['given'].strip()}, when {s['when'].strip()}, then {s['then'].strip()}" for s in scenarios]


def jira_fetch_backlog(state, params, ctx, role):
    data = ctx.fetch_backlog(state)
    return {"issues": [issue_to_dict(i) for i in data["issues"]], "epics": dict(data.get("epics") or {})}


def find_missing_ac(state, params, ctx, role):
    checks, _, _ = agent_bridge.agent()
    rules, need = state["rules"], _need(state["rules"])
    done_before = set(state.get("already_drafted") or [])
    eligible = [i for i in checks.work_items([issue_from_dict(d) for d in state["issues"]], rules) if i.status_category != "done"]
    horizon = eligible[: params.get("horizon_items", 20)]
    queue = [i.key for i in horizon if checks.count_criteria(i) < need and i.key not in done_before]
    return {"draft_queue": queue[: params.get("max_drafts", 5)], "min_scenarios": need}


def check_drafts(state, params, ctx, role):
    need, neg = state["min_scenarios"], params.get("require_negative", True)
    by = {d["key"]: d for d in state["issues"]}
    drafts = state.get("drafts") or {}
    valid, dropped = {}, {}
    for key in state["draft_queue"]:          # only stories the code queued: the model cannot add one
        d = drafts.get(key)
        problems = ["no draft returned"] if not isinstance(d, dict) else scenario_problems(d.get("scenarios"), need, neg)
        if problems:
            dropped[key] = problems
        else:
            valid[key] = [{"given": s["given"].strip(), "when": s["when"].strip(), "then": s["then"].strip(),
                           "negative": s.get("negative") is True} for s in d["scenarios"]]
    return {"valid_drafts": valid, "dropped_drafts": dropped,
            "fingerprints": {k: fingerprint(by[k]["description"]) for k in state["draft_queue"]}}


def plan_writes(state, params, ctx, role):
    """Dry run of the Jira write: decides, per approved story, what would be appended or why it is skipped. Reads Jira, writes nothing."""
    allowed, heading = set(params["allowed_projects"]), params.get("heading", "Acceptance Criteria")
    need, neg = state["min_scenarios"], params.get("require_negative", True)
    rejected = set(state.get("rejected_keys") or [])
    plan, skipped = [], {}
    for key in state["draft_queue"]:
        if key not in (state.get("approved_keys") or []) or key in rejected:
            continue
        if key not in state["valid_drafts"]:
            skipped[key] = "not a valid draft"
            continue
        if key.split("-")[0] not in allowed:
            skipped[key] = f"project {key.split('-')[0]} is not in the allowed projects"
            continue
        scenarios = (state.get("edited_drafts") or {}).get(key) or state["valid_drafts"][key]
        problems = scenario_problems(scenarios, need, neg)
        if problems:
            skipped[key] = "edited draft fails the format check: " + "; ".join(problems)
            continue
        story = ctx.read_story(key, state["rules"]["jira"])
        if story is None:
            skipped[key] = "story not found"
        elif fingerprint(story.description) != state["fingerprints"][key]:
            skipped[key] = "description changed since the draft"
        elif heading.lower() in (story.description or "").lower():
            skipped[key] = f"description already has the heading '{heading}'"
        else:
            plan.append({"key": key, "heading": heading, "lines": scenario_lines(scenarios),
                         "append_text": "\n\n" + heading + "\n" + "\n".join(scenario_lines(scenarios)),
                         "fingerprint": state["fingerprints"][key]})
    return {"write_plan": plan, "skipped_writes": skipped}


def jira_append_ac(state, params, ctx, role):
    """The only write: append the approved text to the description. The context refuses if the description has changed."""
    written, skipped = {}, dict(state.get("skipped_writes") or {})
    for item in state["write_plan"]:
        result = ctx.jira_append(item["key"], item["append_text"], item["fingerprint"])
        if result == "written":
            written[item["key"]] = "written"
        else:
            skipped[item["key"]] = f"not written: {result}"
    return {"written": written, "skipped_writes": skipped}


def render_ac_report(state, params, ctx, role):
    queue = state.get("draft_queue") or []
    valid, dropped = state.get("valid_drafts") or {}, state.get("dropped_drafts") or {}
    approved, rejected = set(state.get("approved_keys") or []), set(state.get("rejected_keys") or [])
    written, skipped = state.get("written") or {}, state.get("skipped_writes") or {}
    planned = {p["key"] for p in state.get("write_plan") or []}
    by = {d["key"]: d for d in state.get("issues") or []}
    rows, results = [], {}
    for key in queue:
        if key in dropped:
            status, why = "could not draft", "; ".join(dropped[key])
        elif key in approved and key in rejected:
            status, why = "skipped", "approved and rejected at once: unclear"
        elif key in written:
            status, why = "written", "criteria appended to the description"
        elif key in skipped:
            status, why = "skipped", skipped[key]
        elif key in approved and key in planned:
            status, why = "approved", "not written: the write was not approved"
        elif key in rejected:
            status, why = "rejected", ""
        elif key in valid:
            status, why = "pending", "draft waits for a decision"
        else:
            status, why = "skipped", ""
        results[key] = status
        rows.append(f"| {key} | {by.get(key, {}).get('summary', '')} | {status} | {why} |")
    out = ["## Acceptance criteria drafter", ""]
    if not state.get("issues"):
        out.append("No backlog stories were found.")
    elif not queue:
        out.append("No story in the horizon is missing acceptance criteria.")
    else:
        out += [f"{len(queue)} stories were missing criteria. Code decided that, the model only drafted text.", "",
                "| Story | Title | Result | Detail |", "|---|---|---|---|", *rows]
    return {"report_md": "\n".join(out), "ac_results": results}


AC_IMPLS = {"jira_fetch_backlog": jira_fetch_backlog, "find_missing_ac": find_missing_ac, "check_drafts": check_drafts,
            "plan_writes": plan_writes, "jira_append_ac": jira_append_ac, "render_ac_report": render_ac_report}
