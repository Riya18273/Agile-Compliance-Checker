"""The Release Plan job. It reads the ranked, estimated backlog, checks each story against the team's Definition of Ready, plans the next quarter with
agent/release_plan.py (capacity from the real velocity, sprints of the agreed length, dependencies), and builds two things:
  - a Confluence page with the plan and CSV and Excel attachments (updated in place when the plan changes), and
  - one notice for the Release channel with the page link.
The plan is a PROPOSAL: the team decides. Nothing here approves, commits or writes to Jira. Only stories that meet the Definition of Ready are in scope;
a second view shows what would fit once the rest are ready."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from datetime import date, datetime
from html import escape
from pathlib import Path

from . import checks, confluence_pages as cp, release_plan as rp
from .jira import Sprint
from .state import Story

STATE_FILE = Path(__file__).resolve().parent.parent / "runs" / "release_plan.json"


def _labels(rules_findings, label):
    out: dict[str, list[str]] = {}
    for f in rules_findings:
        if f.issue_key and f.severity == "fail":
            out.setdefault(f.issue_key, []).append(label(f.rule))
    return {k: list(dict.fromkeys(v)) for k, v in out.items()}


def backlog_stories(ctx) -> tuple[list[Story], dict[str, list[str]]]:
    """The ranked, estimated backlog as planner stories. A story is ready when the Definition of Ready finds nothing wrong with it."""
    from .runner import label
    cfg = ctx.rules["jira"]
    job_cfg = ctx.rules["schedule"]["jobs"].get("release_plan") or {}
    num = re.sub(r"\D", "", cfg["story_points_field"])
    jql = f"cf[{num}] > 0 AND statusCategory != Done AND issuetype in (Story, Task)"
    issues = ctx.jira.backlog_issues(ctx.board, cfg, jql, job_cfg.get("backlog_limit", 300))
    probe = Sprint(0, "backlog", "future", "backlog", None, None)
    missing = _labels(checks.check_planning(probe, issues, None, ctx.rules, ctx.today), label)
    link_types = set((ctx.rules.get("release_planning") or {}).get("dependency_link_types") or ["Blocks"])
    stories = []
    for rank, i in enumerate(issues, 1):
        deps = [l["key"] for l in i.links if l["type"] in link_types and l["direction"] == "inward" and l["status_category"] != "done"]
        stories.append(Story(id=i.key, title=i.summary, persona="p", points=int(round(i.points)) if i.points else None, depends_on=deps, rank=rank,
                             ready=i.key not in missing, ready_reason=", ".join(missing.get(i.key, [])[:3])))
    return stories, missing


def build_plan(ctx) -> dict:
    """The plan for the next quarter and the what-if view. Raises ValueError when no velocity exists (the planner never guesses one)."""
    velocity = ctx.velocity
    if velocity is None:
        raise ValueError("No velocity: fewer closed sprints with points than the velocity window")
    rp_cfg = ctx.rules.get("release_planning") or {}
    stories, missing = backlog_stories(ctx)
    args = dict(today=ctx.today, velocity=velocity, sprint_length_days=ctx.rules["sprint_length_days"], buffer_pct=rp_cfg.get("buffer_pct", 15),
                enabler_pct=rp_cfg.get("enabler_capacity_pct"))
    plan = rp.plan_release(stories, **args)
    what_if = rp.plan_release([s.model_copy(update={"ready": True}) for s in stories], **args)
    in_scope = {s.id for s in plan["selected"]}
    candidates = [s for s in what_if["selected"] if s.id not in in_scope]
    titles = {s.id: s.title for s in stories}
    reasons = Counter(re.split(r" \(|: ", why, maxsplit=1)[0] for _, why in plan["excluded"])
    return {"plan": plan, "what_if": what_if, "candidates": candidates, "missing": missing, "titles": titles, "reasons": dict(reasons),
            "stories": len(stories), "ready": sum(1 for s in stories if s.ready)}


def scope_rows(info: dict) -> list[list]:
    plan = info["plan"]
    return [[s.id, info["titles"].get(s.id, ""), s.points, plan["sprint_of"].get(s.id, "")] for s in plan["selected"]]


def candidate_rows(info: dict) -> list[list]:
    return [[s.id, info["titles"].get(s.id, ""), s.points, "; ".join(info["missing"].get(s.id, [])[:3])] for s in info["candidates"]]


def sprint_rows(info: dict) -> list[list]:
    cap = info["plan"]["capacity"]["per_sprint_product"]
    return [[p["sprint"], p["start"].isoformat(), p["end"].isoformat(), p["points"], cap] for p in info["plan"]["sprints"]]


def summary(info: dict) -> str:
    plan = info["plan"]
    cap = plan["capacity"]
    text = (f"{plan['start'].isoformat()} to {plan['end'].isoformat()}. Capacity {cap['release_product']} product points over {cap['sprints']} sprints "
            f"at a velocity of {cap['velocity']:.0f} (buffer {cap['buffer_pct']}%, enablers {cap['enabler_pct'] or 0}%). ")
    if plan["selected"]:
        text += f"In scope: {len(plan['selected'])} stories, {plan['points']} points. "
    else:
        text += "No story is ready yet, so nothing is in scope. "
    if info["candidates"]:
        text += f"{len(info['candidates'])} more would fit once they meet the Definition of Ready. "
    return text + "This plan is a proposal: the team decides."


def notice_item(info: dict) -> dict:
    from .runner import jira_action
    return {"job": "release_plan", "key": info["plan"]["name"], "title": f"Release plan {info['plan']['name']}, proposal",
            "columns": ["Sprint", "From", "To", "Planned", "Capacity"], "row": None, "rows_table": sprint_rows(info), "widths": [1, 2, 2, 1, 1], "text": summary(info),
            "actions": jira_action([s.id for s in info["plan"]["selected"]], "stories in the plan") + jira_action([s.id for s in info["candidates"]], "stories that would fit once ready")}


def page_title(info: dict) -> str:
    return f"Release plan {info['plan']['name']}"


def page_html(info: dict, now: datetime) -> str:
    base = os.environ.get("JIRA_BASE_URL", "")

    def key(k):
        return cp.jira_link(base, k)

    plan = info["plan"]
    cap = plan["capacity"]
    html = f"<h1>{escape(page_title(info))}</h1>"
    html += (f"<p>{escape(summary(info))} Updated automatically on {now.strftime('%d %b %Y %H:%M')}. Edits made here are overwritten at the next update; "
             "earlier versions stay in the page history.</p>")
    html += "<h2>Capacity</h2>" + cp.table_html(["Velocity", "Sprints", "Product points per sprint", "Product points for the release", "Buffer", "Enablers"],
                                                 [[f"{cap['velocity']:.0f}", cap["sprints"], cap["per_sprint_product"], cap["release_product"], f"{cap['buffer_pct']}%", f"{cap['enabler_pct'] or 0}%"]])
    html += "<h2>Sprints</h2>" + cp.table_html(["Sprint", "From", "To", "Planned points", "Capacity"], sprint_rows(info))
    if plan["hardening"]:
        h = plan["hardening"]
        html += f"<p>Hardening window: {h['start'].isoformat()} to {h['end'].isoformat()}.</p>"
    html += f"<h2>In scope ({len(plan['selected'])} stories, {plan['points']} points)</h2>"
    rows = [[key(r[0]), r[1], r[2], r[3]] for r in scope_rows(info)]
    html += cp.table_html(["Story", "Title", "Points", "Sprint"], rows) if rows else "<p>No story is ready yet, so nothing is in scope.</p>"
    cand = [[key(r[0]), r[1], r[2], r[3]] for r in candidate_rows(info)]
    html += f"<h2>Would fit once ready ({len(cand)} stories)</h2>"
    html += (cp.table_html(["Story", "Title", "Points", "Still missing"], cand) if cand else "<p>None.</p>")
    html += "<h2>Left out</h2>" + (cp.table_html(["Reason", "Stories"], [[k, v] for k, v in sorted(info["reasons"].items(), key=lambda kv: -kv[1])]) or "")
    html += f"<p>{info['stories']} estimated stories were read; {info['ready']} meet the Definition of Ready.</p>"
    return html


def _hash(info: dict) -> str:
    blob = json.dumps([info["plan"]["name"], scope_rows(info), candidate_rows(info), sprint_rows(info), info["plan"]["capacity"], info["reasons"]], default=str, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _load(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save(state: dict, path: Path | None = None) -> None:
    path = path or STATE_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def page_url(rules: dict, page_id: str) -> str:
    base = os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/")
    space = (rules.get("confluence_writes") or {}).get("space", "")
    return f"{base}/spaces/{space}/pages/{page_id}" if base.startswith("https://") and space and re.match(r"^[0-9]+$", str(page_id or "")) else ""


def publish_plan_page(rules: dict, info: dict, now: datetime, apply: bool, preview: bool, out_dir, writer=None, state_path: Path | None = None):
    """Build and, only on a real run, update the plan page and its CSV and Excel. Returns (lines, ok, problem, page url).
    A plan that did not change since the last update is not written again. A preview never writes. A failure is ok=False, never silent."""
    from . import confluence_writer as cw
    cwrite = rules.get("confluence_writes") or {}
    space = cwrite.get("space", "")
    title = page_title(info)
    state = _load(state_path)
    known = state.get(info["plan"]["name"]) or {}
    url = page_url(rules, known.get("page_id", ""))
    if preview:
        return [f"Plan page skipped in a preview ('{title}' is not touched)."], True, "", url
    digest = _hash(info)
    page = {"title": title, "html": page_html(info, now), "parent": None,
            "tables": [{"name": "release_plan_stories", "columns": ["Story", "Title", "Points", "Sprint or missing", "View"],
                        "rows": [[r[0], r[1], r[2], r[3], "In scope"] for r in scope_rows(info)] + [[r[0], r[1], r[2], r[3], "Would fit once ready"] for r in candidate_rows(info)]}]}
    try:
        bundle = cw.load_bundle(cp.build_bundle(Path(out_dir), {"key": "", "name": ""}, [page]))
        if not apply:
            cw.check_allowed(space, cwrite.get("allowed_spaces") or [])
            same = known.get("hash") == digest
            return ([a.line() for a in cw.plan(bundle, space)] + ["(dry run: the page and its files are not updated)" + (" The plan is unchanged since the last update." if same else "")], True, "", url)
        if known.get("hash") == digest and known.get("page_id"):
            return [f"Plan page unchanged since the last update: '{title}' not rewritten."], True, "", url
        w = writer or cw.ConfluenceWriter.from_env()
        acts = w.refresh(bundle, space, cwrite.get("allowed_spaces") or [], cwrite.get("refresh_pages") or [])
        pid = next((a.page_id for a in acts if a.kind == "page" and a.page_id), "")
        state[info["plan"]["name"]] = {"hash": digest, "page_id": pid, "updated": now.date().isoformat()}
        _save(state, state_path)
        return [a.line() for a in acts], True, "", page_url(rules, pid)
    except cw.PublishError as e:
        from .runner import safe_error
        return [f"[failed] plan page: {safe_error(e)}"], False, f"plan page not updated: {safe_error(e)}", url
