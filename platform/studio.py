"""Agent Studio: a local web app to pick an agent (a blueprint), launch it, watch the LangGraph run and approve its gates.

  python platform\\studio.py [--port 8765] [--open]

It listens on 127.0.0.1 only and every API call needs the one-time token printed in the address, so another web page cannot drive it.
Credentials never reach the page: Jira, Anthropic and Teams settings are read from the project's .env by the server and are not sent anywhere
but to their own services. Live runs read Jira only; a post to Teams happens only after the person clicks Approve at the post gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import yaml

import forge
import nl
import tools as toolslib
import persist
from tools import ToolRunner
from engine import Registry, compile_app, node_side_effect, parse, validate
from impls import IMPLS

GEN_DIR = os.path.join(HERE, "blueprints", "generated")

# What each shipped agent needs to launch it: its inputs (shown as a form), and how to build the offline demo.
AGENTS = {
    "story_estimate_invest_review": {
        "title": "Story estimate and INVEST review", "demo": "demo_estimate", "live": True,
        "about": "On a sprint's start day: INVEST gaps and suggested points from similar finished stories. A person approves the card before it is posted.",
        "inputs": [{"key": "team", "label": "Team (rules file name)", "type": "text", "demo": "demo", "default": "m5r"},
                   {"key": "board", "label": "Jira board id", "type": "number", "demo": 1, "default": 71},
                   {"key": "sprint_ref", "label": "Sprint (active, next or an id)", "type": "text", "demo": "active", "default": "active"},
                   {"key": "preview", "label": "Ignore the sprint-start window", "type": "bool", "default": True},
                   {"key": "llm_checks", "label": "Model check for Negotiable and Valuable (needs Anthropic credit)", "type": "bool", "default": False}]},
    "acceptance_criteria_drafter": {
        "title": "Acceptance criteria drafter", "demo": "demo_ac", "live": False,
        "about": "Finds stories below the Definition of Ready, drafts criteria, checks the format, and appends only what a person approves.",
        "inputs": [{"key": "team", "label": "Team", "type": "text", "demo": "demo-squad", "default": "demo-squad"},
                   {"key": "board", "label": "Board id", "type": "number", "demo": 5, "default": 5}]},
    "sprint_planning_compliance": {
        "title": "Sprint planning compliance", "demo": "demo_sprint", "live": False,
        "about": "Checks a sprint against your planning rules, using the project's own checks.",
        "inputs": [{"key": "team", "label": "Team", "type": "text", "demo": "demo-squad", "default": "demo-squad"}]},
    "quarterly_release_planner": {
        "title": "Quarterly release planner", "demo": "demo_planner", "live": False,
        "about": "Builds a quarter's release plan from capacity and ready stories; the PO and a separate Jira gate approve it.",
        "inputs": [{"key": "quarter", "label": "Quarter", "type": "text", "demo": "2027-Q1", "default": "2027-Q1"}]},
}
AGENTS["release_documentation_compliance"] = {
    "title": "Release documentation compliance", "demo": "demo_release", "live": True, "builder": "build_docs", "live_skill": "docs",
    "post_label": "After I approve, post the messages to the release channel now, even if a reminder was already sent today",
    "about": "After a release is marked released, checks the 10 required documents in the Confluence index. Reminders at day 7 and 14, the Excel from day 15. Code decides; no model.",
    "inputs": [{"key": "team", "label": "Team (rules file name)", "type": "text", "demo": "demo-squad", "default": "m5r"},
               {"key": "project", "label": "Jira project key", "type": "text", "demo": "MF", "default": "M5R"}]}
AGENTS["release_overdue_watch"] = {
    "title": "Release overdue watch", "demo": "demo_release", "live": True, "builder": "build_overdue", "live_skill": "overdue",
    "post_label": "After I approve, post the reminder to the release channel now, even if one was already sent today",
    "about": "Finds Jira releases past their date that are not marked released, and reminds the Scrum Master once per remind_every_days. Code decides; no model.",
    "inputs": [{"key": "team", "label": "Team (rules file name)", "type": "text", "demo": "demo-squad", "default": "m5r"},
               {"key": "project", "label": "Jira project key", "type": "text", "demo": "MF", "default": "M5R"}]}
_T = {"key": "team", "label": "Team (rules file name)", "type": "text", "demo": "demo-squad", "default": "m5r"}
_B = {"key": "board", "label": "Jira board id", "type": "number", "demo": 5, "default": 71}
AGENTS["sprint_metrics"] = {
    "title": "Sprint metrics", "demo": "demo_ops", "live": True, "builder": "build_metrics", "live_skill": "metrics",
    "post_label": "After I approve, post the scorecard to the Weekly channel now, even if it was already posted for this sprint",
    "about": "A scorecard for the sprint just completed: points committed, added, completed and carried over, lead and cycle time, defects, and the sprints before it as a trend. Numbers only, no judgement; code computes, no model.",
    "inputs": [_T, _B, {"key": "preview", "label": "Ignore the trigger window (show the latest closed sprint)", "type": "bool", "default": False}]}
AGENTS["mom_action_tracker"] = {
    "title": "MoM action tracker", "demo": "demo_ops", "live": True, "builder": "build_mom", "live_skill": "mom",
    "post_label": "After I approve, post the reminder to the Weekly channel now, even if one was already posted",
    "about": "Reads the minutes of meeting and lists the open action items with owner and due date as the notes give them ('Not mentioned' otherwise). Nobody is counted or ranked; code reads, no model.",
    "inputs": [_T, {"key": "preview", "label": "Ignore the lookback (newest two pages of each type)", "type": "bool", "default": False}]}
AGENTS["retro_pending"] = {
    "title": "Retro pending", "demo": "demo_ops", "live": True, "builder": "build_retro", "live_skill": "retro",
    "post_label": "After I approve, post the reminder to the Daily channel now, even if one was already posted",
    "about": "A sprint was completed in the last 8 days and the minutes hold no retro page for it: a daily 'Retro is pending' reminder until the page appears or it is dismissed. An unreadable folder is never reported as 'no retro'.",
    "inputs": [_T, _B, {"key": "preview", "label": "Show the latest closed sprint even if it is old", "type": "bool", "default": False}]}
AGENTS["sla_and_linked_ticket_watch"] = {
    "title": "SLA and linked ticket watch", "demo": "demo_ops", "live": True, "builder": "build_sla", "live_skill": "sla",
    "post_label": "After I approve, post the cards now, even if they were already posted (SLA list to Daily, closed list to Weekly)",
    "about": "Service desk tickets whose Jira SLA clock has breached or is nearly out, and tickets closed while the linked Bug or Technical Task is still open. Jira's clock is quoted, never recalculated; read-only; no people shown; no model.",
    "inputs": [_T, {"key": "ticket_key", "label": "Only this ticket (optional)", "type": "text", "demo": "", "default": ""},
               {"key": "preview", "label": "Include tickets that were dismissed", "type": "bool", "default": False}]}
AGENTS["qa_compliance_checker"] = {
    "title": "QA compliance checker", "demo": "demo_qa", "live": True, "builder": "build_qa", "live_skill": "qa",
    "post_label": "After I approve, post the QA card to the Weekly channel now, even if it was already posted for this sprint",
    "about": "Checks the last completed sprint against the QA model: each story has its test sub-tasks (TCC, TCE) and they are finished before it is done, no done story has an open defect, defects can be reproduced and are owned and linked, stories have criteria to test against. [NO-QA] stories are listed, never hidden. Read-only; code decides, no model; nobody is named.",
    "inputs": [_T, _B, {"key": "preview", "label": "Show the card even when nothing is found", "type": "bool", "default": False}]}
BP_FILES = {"sprint_metrics": "sprint_metrics.yaml", "mom_action_tracker": "mom_action_tracker.yaml", "retro_pending": "retro_pending.yaml",
            "sla_and_linked_ticket_watch": "sla_and_linked_ticket_watch.yaml", "release_documentation_compliance": "release_documentation_compliance.yaml", "release_overdue_watch": "release_overdue_watch.yaml",
            "story_estimate_invest_review": "story_estimate_invest_review.yaml", "acceptance_criteria_drafter": "acceptance_criteria_drafter.yaml",
            "sprint_planning_compliance": "sprint_planning_compliance.yaml", "quarterly_release_planner": "quarterly_release_planner.yaml",
            "frs_to_stories": "frs_to_stories.yaml", "qa_compliance_checker": "qa_compliance_checker.yaml"}


CATEGORY = {"story_estimate_invest_review": "Backlog quality", "acceptance_criteria_drafter": "Backlog quality", "sprint_planning_compliance": "Sprint compliance",
            "quarterly_release_planner": "Release management", "release_documentation_compliance": "Release management", "release_overdue_watch": "Release management",
            "sprint_metrics": "Metrics", "mom_action_tracker": "Ceremonies", "retro_pending": "Ceremonies", "sla_and_linked_ticket_watch": "Service desk",
            "frs_to_stories": "Backlog quality", "qa_compliance_checker": "QA"}
# Plain words for the Compliance Agent page: what each check looks for, and who hears about it. "check" agents look for compliance and notify; "author" agents draft something.
PLAIN = {
    "story_estimate_invest_review": ("check", "Stories in the sprint are well formed (INVEST) and carry an estimate that fits similar finished stories.", "Posts the review card to the team channel."),
    "sprint_planning_compliance": ("check", "The sprint plan meets your planning rules: stories are ready, the sprint fits capacity, sub-tasks exist.", "Report only. It does not notify anyone yet."),
    "release_documentation_compliance": ("check", "Every released version has its release notes page in Confluence.", "Reminds the owner in Teams, escalates if the page stays missing, and sends the summary workbook."),
    "release_overdue_watch": ("check", "No release is past its release date without being marked as released.", "Reminds the release owner in Teams."),
    "sprint_metrics": ("check", "The sprint scorecard: committed against completed points, carry-over, and the trend over three sprints.", "Posts the scorecard to the team channel."),
    "mom_action_tracker": ("check", "Action items from meeting minutes are followed up, each with an owner and a due date.", "Reminds the owners in Teams."),
    "retro_pending": ("check", "A retrospective was held for the sprint that just ended.", "Reminds the team in Teams."),
    "sla_and_linked_ticket_watch": ("check", "Service-desk tickets are inside their SLA, and closed tickets have no open linked work.", "Posts breaches and open links to the support channel."),
    "qa_compliance_checker": ("check", "QA evidence for the last sprint: tests written and run, no open defect on a done story, defects that can be reproduced.", "Posts the QA findings to the team channel."),
    "acceptance_criteria_drafter": ("author", "Stories that lack acceptance criteria get a draft for a person to review.", "Appends to Jira only what a person approves."),
    "quarterly_release_planner": ("author", "A draft quarterly release plan built from capacity and ready stories.", "Sends the plan to the product owner after approval."),
}
HEALTH_JIRA = ["JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"]
HEALTH_CONF = ["CONFLUENCE_BASE_URL", "CONFLUENCE_EMAIL", "CONFLUENCE_API_TOKEN"]
OPS_AGENTS = ("sprint_metrics", "mom_action_tracker", "retro_pending", "sla_and_linked_ticket_watch", "qa_compliance_checker")


def short(v, n=400):
    s = json.dumps(v, default=str, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + f"… ({len(s)} characters)"


def bp_json(bp, reg):
    nodes = []
    for n in bp.nodes:
        spec = reg.node_types.get(n.type, {})
        nodes.append({"id": n.id, "type": n.type, "params": n.params, "description": spec.get("description", ""), "pauses": bool(spec.get("pauses")),
                      "side_effect": node_side_effect(n, reg), "role": reg.role_of(n), "reads": spec.get("reads", []), "writes": spec.get("writes", [])})
    edges = [{"from": e.from_, "to": e.to, "rule": e.when.rule if e.when else None, "args": e.when.args if e.when else {}, "default": e.default}
             for e in bp.edges]
    return {"name": bp.name, "version": bp.version, "state": bp.state, "nodes": nodes, "edges": edges}


class Studio:
    def __init__(self, token: str, call_model=None, gen_dir: str = GEN_DIR, builders=None, audit_path: str | None = None,
                 db_path: str | None = None, max_age_hours: float | None = None, retention_days: float | None = None, forge_root: str | None = None):
        self.token, self.reg, self.gen_dir = token, Registry(), gen_dir
        self.forge_root = forge_root or (forge.GEN_ROOT if gen_dir == GEN_DIR else os.path.join(gen_dir, "_forge"))
        self.impls, self.forge_manifests, self.forge_problems, self.forge_tool_manifests = dict(IMPLS), [], [], []
        self.audit_path = audit_path or os.path.join(HERE, "audit", "studio_audit.jsonl")
        self.call_model = call_model or nl.anthropic_call
        self._reload_forge()
        self.builders = builders or {}          # tests inject {agent: callable(inputs, options) -> (reg, bp, ctx)}
        self.runs, self.lock, self.alock = {}, threading.Lock(), threading.Lock()
        # how long a paused run may wait for its approval: the card was built from data read at the start, so an old one is not posted
        self.max_age_hours = float(max_age_hours if max_age_hours is not None else os.environ.get("STUDIO_RUN_MAX_AGE_HOURS", 48))
        self.retention_days = float(retention_days if retention_days is not None else os.environ.get("STUDIO_RETENTION_DAYS", 30))
        self.saver, self.store, self.db_path, self.durable_note = None, None, db_path, "off: runs are kept in memory and are lost when Studio stops"
        if db_path:
            try:
                self.saver, self.store = persist.checkpointer(db_path), persist.Store(db_path)
                self.durable_note = ""
                self._load_runs()
            except ImportError as e:
                self.saver, self.store = None, None
                self.durable_note = f"off: {e}. Runs are kept in memory and are lost when Studio stops"
            except Exception as e:  # noqa: BLE001  (a locked or unreadable file must not stop Studio: it falls back to memory and says so)
                self.saver, self.store = None, None
                self.durable_note = f"off: the database could not be opened ({type(e).__name__}). Runs are kept in memory and are lost when Studio stops"

    # ---- durable runs
    def _record(self, run):
        st = run.get("state") or {}
        view = {k: (st[k] if len(json.dumps(st[k], default=str)) <= 20000 else short(st[k], 20000)) for k in ("posted", "written", "sent", "plan") if k in st}
        view["report_md"] = str(st.get("report_md", ""))[:500000]
        view["cards"] = self._cards(st)
        view["problems"], view["notes"] = list(st.get("problems") or [])[:30], list(st.get("notes") or [])[:30]
        view["headline"], view["tone"] = self._headline(st, run["status"])
        return {"id": run["id"], "agent": run["agent"], "mode": run["mode"], "started": run["started"], "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "status": run["status"], "by": run.get("by", ""), "posting": bool(run.get("posting")), "bp_hash": run.get("bp_hash", ""), "inputs": run.get("inputs") or {},
                "options": run.get("options") or {}, "pending": run.get("pending") or {}, "error": run.get("error", ""), "events": run["events"], "view": view}

    def _save(self, run):
        if self.store is None:
            return
        try:
            self.store.save(self._record(run))
        except Exception as e:  # noqa: BLE001  (the run goes on in memory; the audit log says it was not saved)
            self.audit("not_saved", run=run["id"], agent=run["agent"], error=f"{type(e).__name__}: {str(e)[:200]}")

    def _load_runs(self):
        recs = self.store.load_all()
        cutoff = datetime.now(timezone.utc).timestamp() - self.retention_days * 86400
        old = [r["id"] for r in recs if datetime.fromisoformat(r["started"]).timestamp() < cutoff]
        for i in old:
            try:
                self.saver.delete_thread(i)
            except Exception:  # noqa: BLE001
                pass
        if old:
            self.store.delete(old)
            self.audit("purged", runs=len(old), older_than_days=self.retention_days)
        interrupted = waiting = 0
        for r in recs:
            if r["id"] in old:
                continue
            if r["status"] == "running":                      # Studio stopped in the middle of this one: nothing to resume
                r["status"], r["error"], r["pending"] = "failed", "Studio stopped while this run was working. Run the agent again.", {}
                interrupted += 1
            waiting += r["status"] == "paused"
            run = {"started": r["started"], "by": r["by"], "posting": r["posting"], "id": r["id"], "agent": r["agent"], "mode": r["mode"], "app": None,
                   "cfg": {"configurable": {"thread_id": r["id"]}}, "events": r["events"], "status": r["status"], "pending": r["pending"] or None, "error": r["error"],
                   "state": r["view"], "bp": None, "lock": threading.Lock(), "inputs": r["inputs"], "options": r["options"], "bp_hash": r["bp_hash"]}
            self.runs[r["id"]] = run
            if r["status"] == "failed" and interrupted:
                self._save(run)
        if self.runs:
            self.audit("restored", runs=len(self.runs), waiting_for_approval=waiting, interrupted=interrupted)

    def _reload_forge(self):
        """Registry and implementations = the shipped ones + the approved generated parts whose files still match their approval."""
        parts, self.forge_manifests, self.forge_problems = forge.load_approved(self.forge_root)
        tools, self.forge_tool_manifests, tprobs = forge.load_approved_tools(self.forge_root)
        self.forge_problems = self.forge_problems + tprobs
        self.reg = forge.extend(Registry(), parts, tools)
        self.impls = {**IMPLS, **forge.impl_table(parts)}

    def _bp_hash(self, bp) -> str:
        return hashlib.sha256(bp.model_dump_json().encode("utf-8")).hexdigest()[:16]

    def _ready_to_resume(self, run) -> str:
        """'' when the run can be resumed now, else a plain reason. Rebuilds the graph for a run that was loaded from the database."""
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(run["started"])).total_seconds() / 3600
        if age_h > self.max_age_hours:
            return (f"This run started {age_h:.0f} hours ago and the data it read may be out of date, so it will not be approved. "
                    f"Run the agent again to get a fresh preview. (Limit: {self.max_age_hours:g} hours, STUDIO_RUN_MAX_AGE_HOURS.)")
        if run.get("app") is None:
            try:
                reg, bp, ctx = self._build(run["agent"], run.get("inputs") or {}, run["mode"], run.get("options") or {}, run["id"])
                app = compile_app(bp, reg, self.impls, ctx, checkpointer=self.saver)
            except Exception as e:  # noqa: BLE001
                name = str(e).strip("'\"")
                if isinstance(e, KeyError) and name.isupper() and "_" in name:
                    return f"The setting {name} is not set, so this run cannot be rebuilt. It should come from the project's .env file."
                return f"This run could not be rebuilt after the restart: {type(e).__name__}: {str(e)[:200]}"
            if run.get("bp_hash") and self._bp_hash(bp) != run["bp_hash"]:
                return "The agent's blueprint changed after this run started, so it cannot continue safely. Run the agent again."
            if not app.get_state(run["cfg"]).next:
                return "The saved progress for this run is not in the database any more. Run the agent again."
            run["app"], run["bp"] = app, bp
        return ""

    # ---- audit trail: append-only, one JSON object per line. It records who decided what and when. It never holds a webhook address, a key or a token.
    def audit(self, event: str, **fields):
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event, **fields}
        try:
            os.makedirs(os.path.dirname(self.audit_path), exist_ok=True)
            with self.alock, open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        except OSError:
            pass                                    # the audit file is best effort: a full disk must not stop a run

    def audit_tail(self, limit: int = 100):
        try:
            lines = open(self.audit_path, encoding="utf-8").read().splitlines()
        except OSError:
            return []
        out = []
        for ln in lines[-max(1, min(int(limit), 500)):]:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return list(reversed(out))

    # ---- generated agents: a blueprint saved from the forge carries a small sidecar that says how it is shown and launched
    def _meta(self, name: str) -> dict:
        try:
            return json.load(open(os.path.join(self.gen_dir, name + ".meta.json"), encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def agent_spec(self, name: str):
        """The launch spec of a shipped agent, or of a generated one that borrows the demo data and inputs of an existing agent."""
        if name in AGENTS:
            return AGENTS[name]
        meta = self._meta(name)
        if not meta:
            return None
        base = AGENTS.get(meta.get("demo_from", ""))
        if base:
            return {"title": meta.get("title") or name, "demo": base["demo"], "live": False, "about": meta.get("checks", ""), "inputs": base["inputs"],
                    "demo_from": meta["demo_from"], "generated": True}
        if meta.get("inputs") is not None:                   # an agent with no base: it needs only its inputs and its tools
            return {"title": meta.get("title") or name, "demo": None, "live": bool(meta.get("live")), "about": meta.get("checks", ""), "inputs": meta["inputs"],
                    "generated": True, "post_label": meta.get("post_label", "")}
        return None

    # ---- blueprints
    def load_bp(self, name: str):
        path = os.path.join(self.gen_dir, name + ".yaml") if name not in BP_FILES else os.path.join(HERE, "blueprints", BP_FILES[name])
        if not re.fullmatch(r"[a-z][a-z0-9_]{2,60}", name) or not os.path.exists(path):
            raise KeyError(f"unknown blueprint '{name}'")
        bp, errs = parse(yaml.safe_load(open(path, encoding="utf-8")))
        return bp, (errs or (validate(bp, self.reg) if bp else []))

    def list_blueprints(self):
        out = []
        names = list(BP_FILES) + (sorted(f[:-5] for f in os.listdir(self.gen_dir) if f.endswith(".yaml")) if os.path.isdir(self.gen_dir) else [])
        for name in names:
            bp, errs = self.load_bp(name)
            agent = self.agent_spec(name)
            meta = self._meta(name) if name not in BP_FILES else {}
            out.append({"name": name, "title": (agent or {}).get("title", name), "generated": name not in BP_FILES, "errors": errs,
                        "launchable": bool(agent), "about": (agent or {}).get("about", "A generated blueprint: graph and validation only."),
                        "inputs": (agent or {}).get("inputs", []), "live": bool(agent and agent["live"]), "generic": bool(agent and agent.get("generated") and not agent.get("demo_from")), "demo_from": (agent or {}).get("demo_from", ""), "post_label": (agent or {}).get("post_label", ""),
                        "purpose": PLAIN.get(name, ("check" if meta else "", "", ""))[0], "checks": PLAIN.get(name, ("", meta.get("checks", ""), ""))[1], "notifies": PLAIN.get(name, ("", "", meta.get("notifies", "")))[2],
                        "graph": bp_json(bp, self.reg) if bp else None,
                        "category": CATEGORY.get(name, "Generated" if name not in BP_FILES else "Other"),
                        "uses_model": bool(bp and any(self.reg.role_of(n) for n in bp.nodes)),
                        "posts": bool(bp and any(node_side_effect(n, self.reg) for n in bp.nodes)),
                        "gates": sum(1 for n in (bp.nodes if bp else []) if self.reg.node_types.get(n.type, {}).get("pauses")),
                        "node_count": len(bp.nodes) if bp else 0})
        return out

    def blueprint_yaml(self, name: str):
        path = os.path.join(self.gen_dir, name + ".yaml") if name not in BP_FILES else os.path.join(HERE, "blueprints", BP_FILES[name])
        if not re.fullmatch(r"[a-z][a-z0-9_]{2,60}", name) or not os.path.exists(path):
            return {"error": f"unknown blueprint '{name}'"}
        return {"name": name, "yaml": open(path, encoding="utf-8").read()}

    # ---- run history and readiness
    def runs_list(self):
        rows = [{"id": r["id"], "agent": r["agent"], "title": (self.agent_spec(r["agent"]) or {}).get("title", r["agent"]), "mode": r["mode"], "status": r["status"],
                 "started": r.get("started", ""), "by": r.get("by", ""), "waiting_at": (r.get("pending") or {}).get("node", ""), "steps": len(r["events"]),
                 "category": CATEGORY.get(r["agent"], "Other"), "headline": self.view(r)["headline"], "tone": self.view(r)["tone"],
                 "outcome": self._outcome(r)[0], "outcome_tone": self._outcome(r)[1]} for r in self.runs.values()]
        return sorted(rows, key=lambda x: x["started"], reverse=True)

    def health(self, team: str = "m5r"):
        """Is the machine ready to run live? Names and yes/no only: a value of a setting, key or webhook address is never read into the answer."""
        import importlib.util
        team = team if re.fullmatch(r"[a-z0-9_-]{1,40}", team or "") else "m5r"
        groups = []

        def item(name, ok, detail="", level="required"):
            return {"name": name, "ok": bool(ok), "detail": detail, "level": level}
        proj = []
        try:
            import agent_bridge
            root = agent_bridge.project_root()
            proj.append(item("Project folder with agent/", True, "found"))
            rpath = os.path.join(root, "rules", f"{team}.yaml")
            has_rules = os.path.exists(rpath)
            proj.append(item(f"Team rules: rules/{team}.yaml", has_rules, "found" if has_rules else "not found"))
            rules = (yaml.safe_load(open(rpath, encoding="utf-8")) or {}) if has_rules else {}
            hook_env = [(k, (v or {}).get("webhook_env", "")) for k, v in ((rules.get("notifications") or {}).get("channels") or {}).items()]
            counters = os.path.join(root, "runs", "teams_posts.json")
            proj.append(item("Post counters: runs/teams_posts.json", os.path.exists(counters), "found" if os.path.exists(counters) else "none yet (nothing posted from this folder)", "info"))
        except Exception as e:  # noqa: BLE001
            proj.append(item("Project folder with agent/", False, f"{type(e).__name__}: set AGENT_PROJECT_ROOT or put platform/ inside the project"))
            hook_env = []
        groups.append({"title": "Project", "items": proj})
        env = lambda names, level="required": [item(n, bool(os.environ.get(n)), "set" if os.environ.get(n) else "not set", level) for n in names]      # noqa: E731
        groups.append({"title": "Jira (read-only)", "items": env(HEALTH_JIRA)})
        groups.append({"title": "Confluence (read-only)", "items": env(HEALTH_CONF)})
        groups.append({"title": f"Teams channels for {team}", "items": [item(f"{ch}: {name or 'no variable named'}", bool(name and os.environ.get(name)),
                                                                           "set" if name and os.environ.get(name) else "not set", "required") for ch, name in hook_env]
                       + env(["RELEASE_NOTIFY_WEBHOOK_URL"], "optional")})
        groups.append({"title": "Model (only for natural-language agents and the model checks)", "items": env(["ANTHROPIC_API_KEY"], "optional")})
        def have(m):
            try:
                return importlib.util.find_spec(m) is not None
            except (ImportError, ValueError):
                return False
        pipname = {"yaml": "pyyaml", "bs4": "beautifulsoup4", "langgraph.checkpoint.sqlite": "langgraph-checkpoint-sqlite"}
        pk = [item(f"Python package: {m}", have(m), "installed" if have(m) else f"pip install {pipname.get(m, m)}",
                   "optional" if m in ("openpyxl", "langgraph.checkpoint.sqlite") else "required") for m in ("langgraph", "yaml", "requests", "bs4", "openpyxl", "langgraph.checkpoint.sqlite")]
        groups.append({"title": "Python", "items": pk})
        saved = self.store.count() if self.store else 0
        groups.append({"title": "Storage", "items": [item("Runs survive a restart (SQLite)", self.store is not None,
                                                           f"on: {os.path.relpath(self.db_path, HERE) if self.db_path else ''} · {saved} runs saved · kept {self.retention_days:g} days · "
                                                           f"approval window {self.max_age_hours:g} hours" if self.store else self.durable_note, "optional")]})
        groups.append({"title": "Generated parts", "items": [item("Approved generated parts load", not self.forge_problems,
                                                                  f"{len(self.forge_manifests)} parts and {len(self.forge_tool_manifests)} tools approved" + (f" · refused: {'; '.join(self.forge_problems)}" if self.forge_problems else ""), "optional")]})
        bad = sum(1 for g in groups for i in g["items"] if not i["ok"] and i["level"] == "required")
        return {"team": team, "groups": groups, "required_missing": bad}

    def registry(self):
        r = self.reg
        return {"node_types": [{"name": k, "description": v.get("description", ""), "params": list(v.get("params", {})), "model_role": v.get("model_role"),
                                "pauses": bool(v.get("pauses")), "side_effect": bool(v.get("side_effect")), "generated": bool(v.get("generated"))} for k, v in r.node_types.items()],
                "rules": [{"name": k, "op": v["op"]} for k, v in r.rules.items()],
                "tools": [{"name": k, "description": v.get("description", ""), "method": v.get("method"), "host": forge.urllib_host(v), "writes_outside": toolslib.is_write(v),
                           "credential": ", ".join((v.get("auth") or {}).get("env") or []) or "none"} for k, v in r.tools.items()],
                "tasks": [{"name": k, "kind": v["kind"], "description": v["description"]} for k, v in r.tasks.items()],
                "models": [{"role": k, "tier": v.get("tier"), "model": r.model_for(k), "purpose": v["purpose"]} for k, v in r.models.items()]}

    def generate(self, requirement: str):
        if not requirement.strip():
            return {"errors": ["Describe the agent first."]}
        try:
            bp, errs = nl.generate_blueprint(requirement, self.reg, self.call_model)
        except Exception as e:                                  # key, credit or network: say what, not the key
            return {"errors": [f"The model call failed: {type(e).__name__}: {str(e)[:300]}"]}
        return {"errors": errs} if bp is None else {"errors": [], "graph": bp_json(bp, self.reg), "yaml": yaml.safe_dump(json.loads(bp.model_dump_json(by_alias=True, exclude_defaults=False)), sort_keys=False)}

    # ---- the forge: requirement -> missing parts + logic + blueprint, reviewed by a person before anything is active
    def _forge_catalog(self, reg):
        names = [f"{n} ({self.agent_spec(n)['title']})" for n in list(AGENTS) if self.agent_spec(n)]
        return nl.catalog(reg) + "\n\nEXISTING AGENTS you may borrow demo data from (launch.demo_from): " + ", ".join(names)

    def _forge_view(self, draft_id, rec, report):
        build, reg = rec["build"], forge.extend(self.reg, rec["build"].get("parts") or [], rec["build"].get("tools") or [])
        bp = report["blueprint"]
        return {"id": draft_id, "requirement": rec["requirement"], "summary": build.get("summary", ""), "needs_developer": build.get("needs_developer") or [],
                "launch": build.get("launch") or {}, "ok": report["ok"], "errors": report["blueprint_errors"] + report["errors"],
                "parts": [{**p, "report": r} for p, r in zip(build.get("parts") or [], report["parts"])],
                "tools": [{**t, "report": r} for t, r in zip(build.get("tools") or [], report["tools"])],
                "writes_outside": [t["name"] for t, r in zip(build.get("tools") or [], report["tools"]) if r.get("writes_outside")],
                "graph": bp_json(bp, reg) if bp is not None and not report["blueprint_errors"] else None,
                "yaml": yaml.safe_dump(json.loads(bp.model_dump_json(by_alias=True)), sort_keys=False) if bp is not None else ""}

    def forge_build(self, requirement: str):
        if not requirement.strip():
            return {"errors": ["Describe the agent first."]}
        try:
            build, report = forge.generate_build(requirement, self.reg, self.call_model, self._forge_catalog)
        except Exception as e:                                  # key, credit or network: say what, not the key
            return {"errors": [f"The model call failed: {type(e).__name__}: {str(e)[:300]}"]}
        draft_id = uuid.uuid4().hex[:12]
        rec = {"requirement": requirement, "build": build, "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        forge.save_draft(draft_id, rec, self.forge_root)
        self.audit("forge_drafted", draft=draft_id, parts=[p.get("name") for p in build.get("parts") or []], checks_passed=report["ok"])
        return {"errors": [], **self._forge_view(draft_id, rec, report)}

    def forge_draft(self, draft_id: str):
        rec = forge.load_draft(draft_id, self.forge_root)
        if rec is None:
            return {"errors": ["That draft no longer exists."]}
        return {"errors": [], **self._forge_view(draft_id, rec, forge.check_build(rec["build"], self.reg))}

    def forge_approve(self, draft_id: str, by: str, confirm_writes: bool = False):
        by = str(by or "").strip()
        if not by:
            return {"errors": ["Enter your name: the approval is recorded with it."]}
        rec = forge.load_draft(draft_id, self.forge_root)
        if rec is None:
            return {"errors": ["That draft no longer exists."]}
        build = rec["build"]
        report = forge.check_build(build, self.reg)             # checked again now: what is approved is what passes today, not what passed when drafted
        if not report["ok"]:
            return {"errors": ["The checks no longer pass: " + "; ".join(report["blueprint_errors"] + report["errors"] + [p for r in report["parts"] + report["tools"] for p in r["problems"]])[:600]]}
        bp = report["blueprint"]
        tool_specs = build.get("tools") or []
        writers = [t["name"] for t in tool_specs if toolslib.is_write(t)]
        if writers and not confirm_writes:
            return {"errors": [f"This agent can change an outside system ({', '.join(writers)}). Confirm that you read the request it sends."]}
        taken_t = [t["name"] for t in tool_specs if os.path.isdir(os.path.join(self.forge_root, "tools", t["name"]))]
        if taken_t:
            return {"errors": [f"Tool(s) {taken_t} are already approved. Ask for a different name."]}
        if bp.name in BP_FILES or os.path.exists(os.path.join(self.gen_dir, bp.name + ".yaml")):
            return {"errors": [f"An agent named '{bp.name}' already exists. Ask for a different name."]}
        parts = build.get("parts") or []
        taken = [p["name"] for p in parts if os.path.isdir(os.path.join(self.forge_root, "parts", p["name"]))]
        if taken:
            return {"errors": [f"Part(s) {taken} are already approved. Ask for a different name."]}
        forge.approve_parts(parts, by, rec["requirement"], self.forge_root)
        forge.approve_tools(tool_specs, by, rec["requirement"], self.forge_root)
        self._reload_forge()
        text = yaml.safe_dump(json.loads(bp.model_dump_json(by_alias=True)), sort_keys=False)
        saved = self.save(text)
        if saved["errors"]:
            return saved
        launch = build.get("launch") or {}
        demo_from = launch.get("demo_from") if launch.get("demo_from") in AGENTS else ""
        inputs = [] if demo_from else self._clean_inputs(launch.get("inputs"), bp)
        uses_tools = any(n.type == "call_tool" for n in bp.nodes)
        hosts = sorted({forge.urllib_host(t) for t in tool_specs if toolslib.is_write(t)})
        json.dump({"title": str(launch.get("title") or bp.name)[:80], "checks": str(launch.get("checks") or "")[:300], "notifies": str(launch.get("notifies") or "")[:300],
                   "demo_from": demo_from, "inputs": None if demo_from else inputs, "live": bool(uses_tools and not demo_from),
                   "post_label": ("This agent may change: " + ", ".join(hosts) + ".") if hosts else "", "approved_by": by, "requirement": rec["requirement"][:500]},
                  open(os.path.join(self.gen_dir, bp.name + ".meta.json"), "w", encoding="utf-8"))
        forge.delete_draft(draft_id, self.forge_root)
        self.audit("forge_approved", draft=draft_id, by=by, agent=bp.name, parts=[p["name"] for p in parts], hashes={m["name"]: m["sha256"][:12] for m in self.forge_manifests + self.forge_tool_manifests if m["name"] in [p["name"] for p in parts] + [t["name"] for t in tool_specs]}, writes_outside=writers, confirmed_writes=bool(confirm_writes))
        return {"errors": [], "name": bp.name, "parts": [p["name"] for p in parts], "tools": [t["name"] for t in tool_specs], "launchable": True}

    @staticmethod
    def _clean_inputs(raw, bp):
        """The form the person fills in to start a generated agent: only declared state fields, plain types."""
        out = []
        for f in (raw or []):
            if not isinstance(f, dict) or f.get("key") not in bp.state or f.get("type") not in ("text", "number", "bool"):
                continue
            d = f.get("default", "" if f["type"] == "text" else 0 if f["type"] == "number" else False)
            out.append({"key": f["key"], "label": str(f.get("label") or f["key"])[:80], "type": f["type"], "default": d, "demo": d})
        return out

    def forge_discard(self, draft_id: str):
        ok = forge.delete_draft(draft_id, self.forge_root)
        if ok:
            self.audit("forge_discarded", draft=draft_id)
        return {"errors": [] if ok else ["That draft no longer exists."]}

    def forge_list(self):
        return {"drafts": forge.list_drafts(self.forge_root), "approved": [{k: m[k] for k in ("name", "approved_by", "approved_at", "requirement")} | {"sha256": m["sha256"][:12], "kind": "part"} for m in self.forge_manifests]
                + [{k: m[k] for k in ("name", "approved_by", "approved_at", "requirement")} | {"sha256": m["sha256"][:12], "kind": "tool", "writes_outside": m["writes_outside"], "host": m["host"]} for m in self.forge_tool_manifests],
                "problems": self.forge_problems}

    def save(self, text: str):
        bp, errs = parse(yaml.safe_load(text))
        errs = errs or (validate(bp, self.reg) if bp else [])
        if errs:
            return {"errors": errs}
        if bp.name in BP_FILES:
            return {"errors": [f"'{bp.name}' is a shipped agent and cannot be overwritten. Use another name."]}
        os.makedirs(self.gen_dir, exist_ok=True)
        with open(os.path.join(self.gen_dir, bp.name + ".yaml"), "w", encoding="utf-8") as f:
            f.write(text)
        return {"errors": [], "name": bp.name}

    # ---- runs
    def _build(self, agent: str, inputs: dict, mode: str, options: dict, run_id: str = ""):
        """The registry, blueprint and services for a run, with this run's tool runner attached (demo: never the network; live outside changes only if the box was ticked)."""
        reg, bp, ctx = self._build_base(agent, inputs, mode, options)
        ctx.tool_runner = ToolRunner(self.reg.tools, mode=mode, allow_writes=bool(options.get("post")), audit=self.audit, run_label=run_id)
        return reg, bp, ctx

    def _build_base(self, agent: str, inputs: dict, mode: str, options: dict):
        if agent in self.builders:
            return self.builders[agent](inputs, options, mode)
        if agent not in AGENTS and self._meta(agent):                 # a generated agent: its own graph and parts, with its base agent's data or with tools only
            meta = self._meta(agent)
            bp, errs = self.load_bp(agent)
            if errs:
                raise ValueError("; ".join(errs))
            if meta.get("demo_from"):
                if mode == "live":
                    raise ValueError("Live data is not wired for this agent: it borrows its base agent's sample data. Run it on the demo data")
                _, _, ctx = self._build_base(meta["demo_from"], inputs, mode, options)
                return self.reg, bp, ctx
            if mode == "live" and not meta.get("live"):
                raise ValueError("This agent has no outside tools, so there is no live mode")
            from impls import Context
            return self.reg, bp, Context(registry=self.reg)
        if mode == "live":
            return self._build_live(agent, inputs, options)
        mod = __import__(AGENTS[agent]["demo"])
        if "builder" in AGENTS[agent]:
            return getattr(mod, AGENTS[agent]["builder"])()[:3]
        built = mod.build(quarter=inputs.get("quarter") or "2027-Q1") if agent == "quarterly_release_planner" else mod.build()
        return built[:3]

    def _build_live(self, agent, inputs, options):
        if not AGENTS.get(agent, {}).get("live"):
            raise ValueError("Live data is not wired for this agent yet")
        if agent in ("release_documentation_compliance", "release_overdue_watch"):
            import run_release_live
            return run_release_live.live_context(AGENTS[agent]["live_skill"], send=bool(options.get("post")))
        if agent in OPS_AGENTS:
            import run_ops_live
            return run_ops_live.live_context(AGENTS[agent]["live_skill"], post=bool(options.get("post")))
        import agent_bridge
        import teams_card  # noqa: F401
        from live_jira import make_live_fetch, make_live_history_fetch
        agent_bridge.agent()
        from agent.env import load_env
        load_env()
        reg = self.reg
        bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", BP_FILES[agent]), encoding="utf-8")))
        kw = {"send_card_fn": lambda key, card: "dry run: not posted (the Teams box was not ticked)"}
        if inputs.get("llm_checks"):
            from llm_live import make_anthropic_llm
            kw["llm_fn"] = make_anthropic_llm(registry=reg)
        if options.get("post"):
            import project_sender
            rules = yaml.safe_load(open(os.path.join(agent_bridge.project_root(), "rules", f"{inputs.get('team') or 'm5r'}.yaml"), encoding="utf-8")) or {}
            kw["send_card_fn"] = project_sender.make_project_sender(rules, jira_base=os.environ.get("JIRA_BASE_URL", ""), manual=True)
        from impls import Context
        ctx = Context(registry=reg, fetch_sprint_fn=make_live_fetch(), fetch_history_fn=make_live_history_fetch(), **kw)
        return reg, bp, ctx

    def start(self, agent: str, mode: str, inputs: dict, options: dict):
        spec = self.agent_spec(agent)
        if spec is None:
            return {"error": f"'{agent}' cannot be launched from here (graph and validation only)"}
        if mode == "live" and not spec["live"]:
            return {"error": "Live data is not wired for this agent yet; run it on the demo data"}
        state = {}
        for f in spec["inputs"]:
            v = inputs.get(f["key"], f["default"] if mode == "live" else f.get("demo", f["default"]))
            state[f["key"]] = int(v) if f["type"] == "number" else bool(v) if f["type"] == "bool" else str(v)
        if agent == "story_estimate_invest_review":
            state["only_key"] = str(inputs.get("only_key") or "")
        run_id = uuid.uuid4().hex[:10]
        try:
            reg, bp, ctx = self._build(agent, inputs, mode, options, run_id)
            app = compile_app(bp, reg, self.impls, ctx, checkpointer=self.saver)
        except Exception as e:
            return {"error": f"Could not start: {type(e).__name__}: {str(e)[:300]}"}
        run = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": "", "posting": bool(options.get("post")), "id": run_id, "agent": agent, "mode": mode, "app": app, "cfg": {"configurable": {"thread_id": run_id}}, "events": [], "status": "running",
               "pending": None, "error": "", "state": {}, "bp": bp, "lock": threading.Lock(),
               "inputs": inputs, "options": options, "bp_hash": self._bp_hash(bp)}
        with self.lock:
            self.runs[run_id] = run
        self.audit("launched", run=run_id, agent=agent, mode=mode, inputs={k: v for k, v in state.items()}, posting_enabled=bool(options.get("post")))
        self._save(run)
        self._drive(run, state)
        self._save(run)
        self._audit_outcome(run)
        return self.view(run)

    def _audit_outcome(self, run):
        if run["status"] in ("done", "failed"):
            st = run["state"]
            self.audit("finished", run=run["id"], agent=run["agent"], mode=run["mode"], status=run["status"], by=run.get("by", ""),
                       sent=short(st.get("sent") or st.get("posted") or "", 600) if (st.get("sent") or st.get("posted")) else "", error=run["error"][:300])
        elif run["status"] == "paused":
            self.audit("waiting", run=run["id"], agent=run["agent"], node=(run["pending"] or {}).get("node", ""))

    def _drive(self, run, inp):
        from langgraph.types import Command
        run["pending"], run["error"], run["status"] = None, "", "running"
        try:
            for ev in run["app"].stream(inp, run["cfg"], stream_mode="updates"):
                for k, v in ev.items():
                    if k == "__interrupt__":
                        run["pending"] = {"prompt": v[0].value.get("prompt", ""), "key": v[0].value.get("key", ""), "can_revise": v[0].value.get("can_revise", False)}
                    else:
                        run["events"].append({"node": k, "writes": {a: short(b) for a, b in (v or {}).items()}})
            snap = run["app"].get_state(run["cfg"])
            run["state"] = dict(snap.values)
            if run["pending"]:
                gate = snap.next[0] if snap.next else ""
                node = next((n for n in run["bp"].nodes if n.id == gate), None)
                run["pending"].update(node=gate, patch_fields=list((node.params if node else {}).get("patch_fields", [])))
                run["status"] = "paused"
            else:
                run["status"] = "done"
        except Exception as e:
            name = str(e).strip("'\"")
            if isinstance(e, KeyError) and name.isupper() and "_" in name:      # a missing setting: say which, and where it belongs
                run["status"], run["error"] = "failed", f"The setting {name} is not set. It should come from the project's .env file."
            else:
                run["status"], run["error"] = "failed", f"{type(e).__name__}: {str(e)[:400]}"

    def resume(self, run_id: str, decision: dict):
        from langgraph.types import Command
        run = self.runs.get(run_id)
        if not run or run["status"] != "paused":
            return {"error": "That run is not waiting for a decision"}
        if not isinstance(decision, dict):
            return {"error": "The decision must be a JSON object"}
        problem = self._ready_to_resume(run)
        if problem:
            self.audit("refused", run=run_id, agent=run["agent"], mode=run["mode"], reason=problem[:300])
            return {"error": problem}
        key = (run["pending"] or {}).get("key", "")
        by = str(decision.get("by") or "unnamed")[:80]
        run["by"] = by
        self.audit("decision", run=run_id, agent=run["agent"], mode=run["mode"], node=(run["pending"] or {}).get("node", ""),
                   approved=bool(decision.get(key, decision.get("approved", False))), by=by, patched_fields=sorted((decision.get("patch") or {}).keys()))
        with run["lock"]:
            self._drive(run, Command(resume=decision))
        self._save(run)
        self._audit_outcome(run)
        return self.view(run)

    @staticmethod
    def _cards(st):
        """The cards the run built, as plain tables (what would be, or was, posted). Capped so a page stays small."""
        out = []
        for it in (st.get("items") or [])[:20]:
            if not isinstance(it, dict):
                continue
            tabs = [{"heading": t.get("heading", ""), "columns": t.get("columns", []), "rows": t.get("rows", [])[:60]} for t in (it.get("tables") or []) if isinstance(t, dict)]
            main = it.get("rows_table") or ([it["row"]] if it.get("row") else [])
            out.append({"title": it.get("title", ""), "text": it.get("text", ""), "columns": it.get("columns", []), "rows": main[:60], "tables": tabs})
        calls = [(k, v) for k, v in st.items() if isinstance(v, dict) and "dry_run" in v and "ok" in v]
        if calls:
            out.append({"title": "Calls to outside systems", "text": "", "columns": ["Step", "Request", "What happened"], "tables": [],
                        "rows": [[k, f"{(v.get('request') or {}).get('method', '')} {(v.get('request') or {}).get('url', '')}".strip(),
                                  ("Not sent: " + v.get("reason", "")) if v["dry_run"] else f"Sent. HTTP {v.get('status')}"] for k, v in calls]})
        f = st.get("findings")
        if not out and isinstance(f, list) and f and all(isinstance(x, dict) for x in f):          # a generated check: findings as {item, finding, fix}
            out.append({"title": "Findings", "text": "", "columns": ["Item", "Finding", "Fix"], "tables": [],
                        "rows": [[str(x.get("item") or x.get("issue_key") or x.get("rule") or ""),
                                  str(x.get("finding") or x.get("evidence") or ""),
                                  str(x.get("fix") or x.get("suggestion") or "")] for x in f[:60]]})
        return out

    @staticmethod
    def _headline(st, status, error=""):
        """(text, tone) in plain words for the top of a result: tone is ok, warn or bad."""
        if status == "failed":
            return "The check could not run", "bad"
        qa = st.get("qa") or {}
        if qa.get("ran") and qa.get("verdict"):
            c = qa["counts"]
            txt = f"{qa['verdict'].capitalize()}: {c['fail']} fail, {c['warn']} warnings" + (f", {c['waived']} waived" if c["waived"] else "")
            return txt, ("bad" if c["fail"] else "warn" if c["warn"] else "ok")
        score = st.get("score")
        if isinstance(score, dict) and score.get("verdict"):
            per = (score.get("per_rule") or {}).values()
            fail, warn = sum(v.get("fail", 0) for v in per), sum(v.get("warn", 0) for v in per)
            return f"{str(score['verdict']).capitalize()}: {fail} fail, {warn} warnings", ("bad" if fail else "warn" if warn else "ok")
        if st.get("problems"):
            return "Some data could not be read", "warn"
        calls = [v for v in st.values() if isinstance(v, dict) and "dry_run" in v and "ok" in v]
        if calls and not st.get("findings"):
            sent = [c for c in calls if not c["dry_run"]]
            if sent:
                return f"{len(sent)} call{'s' if len(sent) != 1 else ''} made to outside systems", "ok"
            return ("Ready: nothing has been sent" if status != "done" else "Done: nothing was sent"), "warn" if status != "done" else "ok"
        n, f = len(st.get("items") or []), st.get("findings")
        nf = len(f) if isinstance(f, list) else None
        if nf or n:
            parts = ([f"{nf} finding{'s' if nf != 1 else ''}"] if nf else []) + ([f"{n} notification{'s' if n != 1 else ''} ready"] if n else [])
            return ", ".join(parts), "warn"
        if nf is None and not n and status == "paused":
            return "Ready for your review", "warn"
        return "Nothing to report", "ok"

    @staticmethod
    def _outcome(run):
        """(label, tone) for the Notification column: what happened to the message."""
        st, status = run.get("state") or {}, run["status"]
        if status == "paused":
            return "Awaiting your approval", "warn"
        if status == "failed":
            return "Failed", "bad"
        if status != "done":
            return "Running", "muted"
        calls = [v for v in st.values() if isinstance(v, dict) and "dry_run" in v and "ok" in v and v.get("write")]
        if calls:
            if any(not c["dry_run"] for c in calls):
                return "Sent: an outside system was changed", "ok"
            return ("Demo: nothing sent" if any("demo" in str(c.get("reason", "")) for c in calls) else "Dry run: nothing sent"), "muted"
        sent = str(st.get("sent") or st.get("posted") or "").lower()
        if sent:
            for key, out in (("demo", ("Demo: nothing sent", "muted")), ("dry run", ("Dry run: nothing sent", "muted")), ("not due", ("Already sent earlier", "muted")), ("posted", ("Sent to Teams", "ok"))):
                if key in sent:
                    return out
            return "Sent", "ok"
        had_card = bool(st["cards"] if "cards" in st else (st.get("items") or st.get("card") or st.get("messages")))
        return ("Declined", "muted") if had_card else ("Nothing to send", "muted")

    def view(self, run):
        st = run["state"]
        keep = {k: short(st[k], 1500) for k in ("report_md", "posted", "written", "sent", "plan") if k in st}
        head, tone = (st["headline"], st["tone"]) if "headline" in st else self._headline(st, run["status"])
        cards = st["cards"] if "cards" in st else self._cards(st)
        return {"id": run["id"], "agent": run["agent"], "mode": run["mode"], "status": run["status"], "events": run["events"], "pending": run["pending"],
                "started": run.get("started", ""), "by": run.get("by", ""), "posting": bool(run.get("posting")),
                "error": run["error"], "result": keep, "report_md": st.get("report_md", ""),
                "cards": cards, "problems": list(st.get("problems") or []), "notes": list(st.get("notes") or []), "headline": head, "tone": tone,
                "outcome": self._outcome(run)[0], "outcome_tone": self._outcome(run)[1]}


def make_handler(studio: Studio):
    pages = {"/": os.path.join(HERE, "ui", "agent.html"), "/builder": os.path.join(HERE, "ui", "studio.html")}     # the Compliance Agent, and the Builder for the boilerplate

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body, default=str)).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _ok(self):
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost") and secrets.compare_digest(self.headers.get("X-Studio-Token", ""), studio.token)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in pages:
                return self._send(200, open(pages[u.path], "rb").read(), "text/html")
            if not self._ok():
                return self._send(403, {"error": "missing or wrong token: open the address printed in the terminal"})
            if u.path == "/api/blueprints":
                return self._send(200, studio.list_blueprints())
            if u.path == "/api/registry":
                return self._send(200, studio.registry())
            if u.path == "/api/forge":
                return self._send(200, studio.forge_list())
            if u.path == "/api/forge/draft":
                return self._send(200, studio.forge_draft((parse_qs(u.query).get("id") or [""])[0]))
            q = parse_qs(u.query)
            if u.path == "/api/runs":
                return self._send(200, studio.runs_list())
            if u.path == "/api/audit":
                return self._send(200, studio.audit_tail(int((q.get("limit") or ["100"])[0]) if (q.get("limit") or ["100"])[0].isdigit() else 100))
            if u.path == "/api/health":
                return self._send(200, studio.health((q.get("team") or ["m5r"])[0]))
            if u.path == "/api/blueprint":
                return self._send(200, studio.blueprint_yaml((q.get("name") or [""])[0]))
            m = re.fullmatch(r"/api/run/([a-f0-9]{10})", u.path)
            if m and m.group(1) in studio.runs:
                return self._send(200, studio.view(studio.runs[m.group(1)]))
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._ok():
                return self._send(403, {"error": "missing or wrong token"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 2_000_000)) or b"{}")
                p = urlparse(self.path).path
                if p == "/api/generate":
                    return self._send(200, studio.generate(str(body.get("requirement", ""))))
                if p == "/api/forge/build":
                    return self._send(200, studio.forge_build(str(body.get("requirement", ""))))
                if p == "/api/forge/approve":
                    return self._send(200, studio.forge_approve(str(body.get("id", "")), body.get("by", ""), bool(body.get("confirm_writes"))))
                if p == "/api/forge/discard":
                    return self._send(200, studio.forge_discard(str(body.get("id", ""))))
                if p == "/api/save":
                    return self._send(200, studio.save(str(body.get("yaml", ""))))
                if p == "/api/run":
                    return self._send(200, studio.start(str(body.get("agent", "")), "live" if body.get("mode") == "live" else "demo",
                                                        body.get("inputs") or {}, body.get("options") or {}))
                if p == "/api/resume":
                    return self._send(200, studio.resume(str(body.get("run", "")), body.get("decision")))
                self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                self._send(500, {"error": f"{type(e).__name__}: {str(e)[:300]}"})
    return H


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--db", default=os.path.join(HERE, "state", "studio.sqlite"), help="SQLite file that keeps runs across restarts")
    ap.add_argument("--no-persist", action="store_true", help="keep runs in memory only (they are lost when Studio stops)")
    a = ap.parse_args(argv)
    try:                                         # the project's .env supplies the Jira, Anthropic and Teams settings
        import agent_bridge
        agent_bridge.agent()
        from agent.env import load_env
        load_env()
    except Exception as e:
        print(f"Note: the project's .env was not loaded ({type(e).__name__}). Demo runs still work.")
    studio = Studio(secrets.token_urlsafe(16), db_path=None if a.no_persist else a.db)
    print("Runs are saved in " + a.db + ": a run waiting for approval survives a restart." if studio.store else "Runs are not saved: " + studio.durable_note)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(studio))
    url = f"http://127.0.0.1:{a.port}/?t={studio.token}"
    print(f"Compliance Agent: {url}\nAgent Builder:    http://127.0.0.1:{a.port}/builder?t={studio.token}\nPress Ctrl+C to stop. It listens on this computer only.")
    if a.open:
        import webbrowser
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
