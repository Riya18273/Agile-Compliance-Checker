from __future__ import annotations

import heapq
import json
import logging
import os
from pathlib import Path
from typing import Literal

from langgraph.types import interrupt
from pydantic import BaseModel, Field

from . import audit, confluence
from .models import get_llm
from .rules import load_rules
from .state import (
    FIBONACCI,
    MAX_INVEST_LOOPS,
    MAX_SPLIT_LOOPS,
    REQUIRED_SECTIONS,
    SPLIT_THRESHOLD,
    AgentState,
    Story,
)

SPRINT_BUFFER = 0.15  # share of velocity held back
log = logging.getLogger("frs_agent")


def _llm():
    return get_llm("mid")


def _ask(schema, system: str, human: str):
    return _llm().with_structured_output(schema).invoke([("system", system), ("human", human)])


def _stories_json(stories: list[Story], fields: set[str] | None = None) -> str:
    return json.dumps([s.model_dump(include=fields) for s in stories], indent=1)


# --------------------------------------------------------------------------- 1
def story_rules(state: AgentState) -> tuple[int, list[int]]:
    """Split threshold and point scale for this run (team rules, else the shared defaults)."""
    return state.get("split_threshold", SPLIT_THRESHOLD), state.get("point_scale", FIBONACCI)


def fetch_frs(state: AgentState) -> dict:
    rules, version, source = load_rules(state.get("team", "default"))
    text, frs_source = confluence.fetch_frs(
        state.get("space", "TPE"), state.get("page_title"), state.get("page_id")
    )
    return {
        "frs_text": text, "frs_source": frs_source, "invest_loops": 0, "split_loops": 0,
        "split_threshold": rules["story"]["split_threshold"],
        "point_scale": list(rules["story"]["point_scale"]),
        "rules_source": source,
        "rules_version": version,
    }


def _audit(state: AgentState, outcome: str, findings: list[dict], report_path: str | None = None,
           extra: dict | None = None) -> str | None:
    """One audit JSON per run, same format as the compliance agents. A failed write is logged, not fatal."""
    src = state.get("frs_source", {})
    inputs = {"space": state.get("space", "TPE"), "page_id": src.get("id"), "page_title": src.get("title"),
              "frs_version": src.get("version"), "velocity": state.get("velocity"), "outcome": outcome,
              **(extra or {})}
    try:
        path = audit.record_run("frs", state.get("team", "default"), state.get("rules_version", "defaults"),
                                state.get("rules_source", "built-in defaults"), inputs, findings, report_path)
        return str(path)
    except OSError as e:
        log.warning("audit write failed: %s", e)
        return None


def _story_findings(stories: list[Story]) -> list[dict]:
    """Stories that are not ready, plus any INVEST issues still open, as audit findings."""
    out = []
    for s in stories:
        if s.ready is False:
            out.append({"rule": "story_not_ready", "severity": "warn", "issue_key": s.id,
                        "evidence": s.ready_reason, "suggestion": "Resolve before committing", "waived": None})
        for issue in s.invest_issues:
            out.append({"rule": "invest", "severity": "warn", "issue_key": s.id, "evidence": issue,
                        "suggestion": "Re-cut or clarify the story", "waived": None})
    return out


# --------------------------------------------------------------------------- 2
class SectionCheck(BaseModel):
    name: str
    found: bool
    note: str = ""


class ContentIssue(BaseModel):
    frs_ref: str = Field(description="Requirement ID or section heading")
    problem: str
    question: str = Field(description="Clarifying question for the author")


class TemplateReport(BaseModel):
    sections: list[SectionCheck]
    issues: list[ContentIssue]
    verdict: Literal["pass", "fail"]


def validate_template(state: AgentState) -> dict:
    report = _ask(
        TemplateReport,
        "You audit Functional Requirement Specifications. Required sections: "
        + "; ".join(REQUIRED_SECTIONS)
        + ". Flag requirements that lack an ID, are ambiguous, untestable, contradictory or use "
        "undefined terms. Verdict is 'fail' if any required section is missing or any requirement "
        "is untestable. Do not invent content.",
        state["frs_text"],
    )
    return {"template_report": report.model_dump()}


def route_after_validation(state: AgentState) -> Literal["draft_stories", "gap_report"]:
    return "draft_stories" if state["template_report"]["verdict"] == "pass" else "gap_report"


def gap_report(state: AgentState) -> dict:
    r = state["template_report"]
    lines = [f"# FRS verification: FAILED ({state['frs_source']['title']})", "", "## Sections"]
    lines += [f"- {'OK' if s['found'] else 'MISSING'}: {s['name']} {s['note']}" for s in r["sections"]]
    lines += ["", "## Content issues and questions"]
    lines += [f"- [{i['frs_ref']}] {i['problem']} -> Q: {i['question']}" for i in r["issues"]]
    findings = [{"rule": "frs_section_missing", "severity": "fail", "issue_key": s["name"],
                 "evidence": s["note"] or "Required section not found", "suggestion": "Add the section",
                 "waived": None} for s in r["sections"] if not s["found"]]
    findings += [{"rule": "frs_content", "severity": "fail", "issue_key": i["frs_ref"], "evidence": i["problem"],
                  "suggestion": i["question"], "waived": None} for i in r["issues"]]
    return {"gap_report": "\n".join(lines), "audit_path": _audit(state, "gap_report", findings)}


# --------------------------------------------------------------------------- 3
class DraftStory(BaseModel):
    id: str = Field(description="US-001 style")
    title: str
    persona: str
    frs_ref: str


class DraftList(BaseModel):
    stories: list[DraftStory]


def draft_stories(state: AgentState) -> dict:
    out = _ask(
        DraftList,
        "Create the list of user stories for this FRS following INVEST: Independent, Negotiable, "
        "Valuable to a named persona (never 'build the API'), Estimable, Small, Testable. One story "
        "per cohesive requirement. Every story must cite an FRS requirement ID or section. "
        "Do not add anything the FRS does not state.",
        state["frs_text"],
    )
    return {"stories": [Story(**s.model_dump()) for s in out.stories]}


# --------------------------------------------------------------------------- 4
class WrittenStory(BaseModel):
    id: str
    want: str
    benefit: str
    acceptance_criteria: list[str] = Field(description="Given/When/Then; include a negative case")
    nfrs: list[str] = []
    open_questions: list[str] = []


class WrittenList(BaseModel):
    stories: list[WrittenStory]


def write_stories(state: AgentState) -> dict:
    stories = state["stories"]
    feedback = {s.id: s.invest_issues for s in stories if s.invest_issues}
    out = _ask(
        WrittenList,
        "For each story write: want, benefit, and acceptance criteria in Given/When/Then covering "
        "the happy path, at least one negative case and the relevant business rules. List applicable "
        "NFRs and open questions. Keep assumptions out of the criteria. If INVEST feedback is "
        "supplied, fix those issues.",
        f"FRS:\n{state['frs_text']}\n\nSTORIES:\n{_stories_json(stories, {'id','title','persona','frs_ref'})}"
        f"\n\nINVEST FEEDBACK:\n{json.dumps(feedback)}",
    )
    by_id = {w.id: w for w in out.stories}
    for s in stories:
        if s.id in by_id:
            w = by_id[s.id]
            s.want, s.benefit = w.want, w.benefit
            s.acceptance_criteria, s.nfrs, s.open_questions = w.acceptance_criteria, w.nfrs, w.open_questions
            s.invest_issues = []
    return {"stories": stories}


class InvestVerdict(BaseModel):
    id: str
    issues: list[str] = Field(default_factory=list, description="Empty if the story passes INVEST")


class InvestVerdicts(BaseModel):
    items: list[InvestVerdict]


def invest_check(state: AgentState) -> dict:
    stories = state["stories"]
    out = _ask(
        InvestVerdicts,
        "Review each story against INVEST. Report only real violations (e.g. not independent, no "
        "user value, too large for one sprint, untestable criteria). Empty list = passes.",
        _stories_json(stories),
    )
    by_id = {v.id: v.issues for v in out.items}
    for s in stories:
        s.invest_issues = by_id.get(s.id, [])
    return {"stories": stories, "invest_loops": state.get("invest_loops", 0) + 1}


def route_after_invest(state: AgentState) -> Literal["write_stories", "rank_and_deps"]:
    failing = any(s.invest_issues for s in state["stories"])
    return "write_stories" if failing and state["invest_loops"] < MAX_INVEST_LOOPS else "rank_and_deps"


# --------------------------------------------------------------------------- 5
class Scored(BaseModel):
    id: str
    value_score: int = Field(ge=1, le=10, description="WSJF-style business value, 10 = highest")
    depends_on: list[str] = []


class ScoredList(BaseModel):
    items: list[Scored]


def _rank(stories: list[Story]) -> list[Story]:
    """Topological order (dependencies first), highest value first among the ready ones."""
    ids = {s.id for s in stories}
    for s in stories:
        s.depends_on = [d for d in s.depends_on if d in ids and d != s.id]
    by_id = {s.id: s for s in stories}
    indeg = {s.id: len(s.depends_on) for s in stories}
    heap = [(-(s.value_score or 0), s.id) for s in stories if indeg[s.id] == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        _, sid = heapq.heappop(heap)
        order.append(sid)
        for s in stories:
            if sid in s.depends_on:
                indeg[s.id] -= 1
                if indeg[s.id] == 0:
                    heapq.heappush(heap, (-(s.value_score or 0), s.id))
    cyclic = [sid for sid in by_id if sid not in order]
    for sid in cyclic:  # flag instead of crashing; the SM review surfaces it
        by_id[sid].invest_issues.append(f"Dependency cycle among {cyclic}: re-cut these stories")
    order += sorted(cyclic, key=lambda i: -(by_id[i].value_score or 0))
    for n, sid in enumerate(order, 1):
        by_id[sid].rank = n
    return [by_id[i] for i in order]


def rank_and_deps(state: AgentState) -> dict:
    stories = state["stories"]
    todo = [s for s in stories if s.value_score is None]
    if todo:
        out = _ask(
            ScoredList,
            "Give each story a business value score 1-10 and list the story IDs it depends on "
            "(only real, technical or functional prerequisites; no cycles).",
            _stories_json(stories, {"id", "title", "persona", "want", "benefit", "frs_ref"}),
        )
        by_id = {i.id: i for i in out.items}
        for s in todo:
            if s.id in by_id:
                s.value_score, s.depends_on = by_id[s.id].value_score, by_id[s.id].depends_on
            else:
                s.value_score = 5
    return {"stories": _rank(stories)}


# --------------------------------------------------------------------------- 6
class Estimate(BaseModel):
    id: str
    points: int
    rationale: str


class EstimateList(BaseModel):
    items: list[Estimate]


def _snap(p: int, scale: list[int] | None = None) -> int:
    return min(scale or FIBONACCI, key=lambda f: (abs(f - p), f))


def estimate(state: AgentState) -> dict:
    stories = state["stories"]
    _, scale = story_rules(state)
    todo = [s for s in stories if s.points is None]
    if todo:
        out = _ask(
            EstimateList,
            f"Suggest story points on this agreed scale: {scale}. Base it on complexity, risk "
            "and unknowns, not hours. One sentence of rationale each.",
            _stories_json(todo, {"id", "title", "want", "acceptance_criteria", "nfrs", "tasks", "depends_on"}),
        )
        by_id = {e.id: e for e in out.items}
        for s in todo:
            e = by_id.get(s.id)
            # unknown -> treat as large (above the threshold), which forces a split
            s.points = _snap(e.points, scale) if e else max(scale)
            s.point_rationale = e.rationale if e else "No estimate returned"
    return {"stories": stories}


def route_after_estimate(state: AgentState) -> Literal["split_large", "scrum_master"]:
    threshold, _ = story_rules(state)
    oversized = any((s.points or 0) > threshold for s in state["stories"])
    return "split_large" if oversized and state["split_loops"] < MAX_SPLIT_LOOPS else "scrum_master"


class Slice(BaseModel):
    title: str
    persona: str
    want: str
    benefit: str
    acceptance_criteria: list[str]
    tasks: list[str] = Field(description="Horizontal work (UI/API/DB/test) inside this slice")
    depends_on_slices: list[int] = Field(default_factory=list, description="0-based indexes of earlier slices")


class SliceList(BaseModel):
    slices: list[Slice]


def split_large(state: AgentState) -> dict:
    result: list[Story] = []
    replaced: dict[str, list[str]] = {}
    threshold, _ = story_rules(state)
    for s in state["stories"]:
        if (s.points or 0) <= threshold:
            result.append(s)
            continue
        out = _ask(
            SliceList,
            "Split this story VERTICALLY into 2-4 thin end-to-end slices that each deliver user value "
            "and can be demoed (cut by workflow step, business rule, data variation, happy path vs "
            "exception, or role). Put horizontal work (UI/API/DB/tests) in each slice's tasks, never "
            "as separate stories. Together the slices must cover the original acceptance criteria.",
            _stories_json([s]),
        )
        child_ids = [f"{s.id}.{n}" for n in range(1, len(out.slices) + 1)]
        replaced[s.id] = child_ids
        for n, sl in enumerate(out.slices):
            inner = [child_ids[i] for i in sl.depends_on_slices if 0 <= i < n]
            result.append(
                Story(
                    id=child_ids[n], title=sl.title, persona=sl.persona, want=sl.want, benefit=sl.benefit,
                    acceptance_criteria=sl.acceptance_criteria, tasks=sl.tasks, nfrs=s.nfrs,
                    frs_ref=s.frs_ref, depends_on=list(dict.fromkeys(s.depends_on + inner)),
                    value_score=s.value_score, parent_id=s.id, points=None,
                )
            )
    for s in result:  # repoint dependencies on a split parent to its children
        s.depends_on = [c for d in s.depends_on for c in replaced.get(d, [d])]
    return {"stories": _rank(result), "split_loops": state["split_loops"] + 1}


# --------------------------------------------------------------------------- 7
def _definition_of_ready(s: Story, threshold: int = SPLIT_THRESHOLD) -> tuple[bool, str]:
    reasons = []
    if not s.persona:
        reasons.append("no persona")
    if len(s.acceptance_criteria) < 2:
        reasons.append("fewer than 2 acceptance criteria")
    if not s.frs_ref:
        reasons.append("no FRS reference")
    if s.points is None or s.points > threshold:
        reasons.append(f"estimate above {threshold}: needs split or a spike")
    if s.open_questions:
        reasons.append("open questions: " + "; ".join(s.open_questions))
    if any("cycle" in i for i in s.invest_issues):
        reasons.append("dependency cycle")
    return (not reasons, "; ".join(reasons))


def _plan_sprints(stories: list[Story], velocity: int) -> list[dict]:
    capacity = max(1, int(velocity * (1 - SPRINT_BUFFER)))
    plan: list[dict] = [{"sprint": 1, "points": 0, "stories": []}]
    for s in stories:  # already in dependency + value order; the pointer never moves back
        pts = s.points or 0
        if plan[-1]["points"] + pts > capacity and plan[-1]["stories"]:
            plan.append({"sprint": len(plan) + 1, "points": 0, "stories": []})
        plan[-1]["points"] += pts
        plan[-1]["stories"].append(s.id)
        s.sprint = plan[-1]["sprint"]
    return plan


def scrum_master(state: AgentState) -> dict:
    stories = state["stories"]
    threshold, _ = story_rules(state)
    for s in stories:
        s.ready, s.ready_reason = _definition_of_ready(s, threshold)
    plan = _plan_sprints(stories, state.get("velocity", 30))
    summary = [
        {"id": s.id, "title": s.title, "rank": s.rank, "points": s.points, "sprint": s.sprint,
         "depends_on": s.depends_on, "ready": s.ready, "why_not_ready": s.ready_reason,
         "tasks": s.tasks}
        for s in stories
    ]
    report = _llm().invoke([
        ("system",
         "You are a Scrum Master advising the team (you advise, the team decides). From the backlog "
         "and sprint plan write concise Markdown with sections: Risks and impediments (cross-team "
         "dependencies, unclear NFRs, uncertain 5-pointers), Spikes needed, Refinement agenda "
         "(questions to settle before planning), Sprint plan notes. Reference story IDs."),
        ("human", json.dumps({"velocity": state.get("velocity", 30), "buffer": SPRINT_BUFFER,
                              "sprints": plan, "stories": summary})),
    ]).content
    return {"stories": stories, "sprint_plan": plan,
            "sm_report": report if isinstance(report, str) else json.dumps(report)}


# --------------------------------------------------------------------------- 8
def human_approval(state: AgentState) -> dict:
    decision = interrupt({
        "message": "Review backlog, sprint plan and SM report. Approve to export.",
        "stories": len(state["stories"]),
        "sprints": state["sprint_plan"],
        "sm_report": state["sm_report"],
    })
    approved = bool(decision.get("approved"))
    update = {"approved": approved, "feedback": decision.get("feedback", "")}
    if not approved:  # runs once, after the pause: code above the interrupt re-runs on resume
        update["audit_path"] = _audit(state, "rejected", _story_findings(state["stories"]),
                                      extra={"feedback": update["feedback"]})
    return update


def route_after_approval(state: AgentState) -> Literal["export", "__end__"]:
    return "export" if state.get("approved") else "__end__"


def export(state: AgentState) -> dict:
    out_dir = Path(os.environ.get("OUTPUT_DIR", "output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"backlog_{state['frs_source']['id']}"
    md = [f"# Backlog: {state['frs_source']['title']} (v{state['frs_source']['version']})",
          f"Rules: {state.get('rules_source', 'defaults')} @ {state.get('rules_version', 'defaults')}", ""]
    for s in state["stories"]:
        md += [
            f"## {s.id} {s.title}",
            f"Rank {s.rank} | Suggested points {s.points} | Sprint {s.sprint} | "
            f"Depends on {', '.join(s.depends_on) or '-'} | FRS {s.frs_ref} | "
            f"{'Ready' if s.ready else 'NOT ready: ' + s.ready_reason}",
            f"As a {s.persona}, I want {s.want}, so that {s.benefit}.",
            "**Acceptance criteria**", *[f"- {a}" for a in s.acceptance_criteria],
        ]
        if s.tasks:
            md += ["**Tasks**", *[f"- {t}" for t in s.tasks]]
        md.append("")
    md += ["# Scrum Master report", state["sm_report"]]
    (out_dir / f"{stem}.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / f"{stem}.json").write_text(
        json.dumps([s.model_dump() for s in state["stories"]], indent=2), encoding="utf-8"
    )
    report = str(out_dir / f"{stem}.md")
    return {"output_path": report,
            "audit_path": _audit(state, "approved", _story_findings(state["stories"]), report,
                                 {"stories": len(state["stories"]), "feedback": state.get("feedback", "")})}
