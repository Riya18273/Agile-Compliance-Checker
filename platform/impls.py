"""Node implementations. Each registry 'impl' key maps to one function here.

Signature: impl(state, params, ctx, model_role) -> dict of state updates.
Developers add a function here once; blueprint authors only reference it by type.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from graphlib import CycleError, TopologicalSorter
from typing import Any

from langgraph.types import interrupt

import tasks
from ac_impls import AC_IMPLS
from est_impls import EST_IMPLS
from release_impls import RELEASE_IMPLS
from sprint_impls import SPRINT_IMPLS


def load_pdd(state, params, ctx, role):
    return {"pdd_section": ctx.load_pdd()}


def template_check(state, params, ctx, role):
    text = state.get("pdd_section", "").lower()
    return {"missing_parts": [s for s in params["sections"] if s.lower() not in text]}


def human_gate(state, params, ctx, role):
    # Nothing before interrupt() has side effects, because the node re-runs on resume.
    key = params.get("key", "approved")
    decision = interrupt({"prompt": params["prompt"], "key": key,
                          "can_revise": bool(params.get("allow_revise"))})
    out = {key: bool(decision.get(key, decision.get("approved", False)))}
    if params.get("allow_revise"):
        feedback = str(decision.get("feedback") or "").strip()
        out[f"{key}_feedback"] = feedback
        if feedback and not out[key]:
            out[f"{key}_revisions"] = state.get(f"{key}_revisions", 0) + 1
    allowed = set(params.get("patch_fields", []))
    for field, value in (decision.get("patch") or {}).items():
        if field in allowed:
            if isinstance(value, list):
                value = list(dict.fromkeys(list(state.get(field) or []) + value))
            elif isinstance(value, dict):
                value = {**(state.get(field) or {}), **value}
            out[field] = value
    if params.get("record_by") and decision.get("by"):
        out[f"{key}_by"] = str(decision["by"])
    return out


def llm_text(state, params, ctx, role):
    """The one model node. The task fixes the question and the answer shape; the role picks the model size.
    The context makes the call with the model the role resolves to. A wrong shape fails the run, it is never patched up."""
    task = ctx.registry.tasks[params["task"]]
    inputs = {f: state.get(f) for f in params["inputs"]}
    answer = ctx.llm(role, params["task"], tasks.prepare(params["task"], inputs))
    if task["kind"] == "text" and not (isinstance(answer, str) and answer.strip()):
        raise ValueError(f"task {params['task']} must return non-empty text")
    if task["kind"] == "json" and not isinstance(answer, (dict, list)):
        raise ValueError(f"task {params['task']} must return an object or a list")
    return {params["output"]: answer}


def criteria_failures(story: dict) -> list[str]:
    fails = []
    criteria = story.get("criteria", [])
    if not story.get("persona"):
        fails.append("no persona")
    if len(criteria) < 3:
        fails.append("needs at least 3 criteria")
    if not any(c.get("tag") == "negative" for c in criteria):
        fails.append("no negative case")
    if any(not c.get("text", "").lower().startswith("given") for c in criteria):
        fails.append("criterion not in Given/When/Then form")
    if story.get("points", 0) > 5:
        fails.append("above 5 points, must be split")
    return fails


def story_checks(state, params, ctx, role):
    failures = [f"{s['id']}: {m}" for s in state.get("stories", []) for m in criteria_failures(s)]
    update = {"check_failures": failures}
    if failures:
        update["rewrites"] = state.get("rewrites", 0) + 1
    return update


def rank_dependencies(state, params, ctx, role):
    graph = {s["id"]: s.get("depends", []) for s in state.get("stories", [])}
    try:
        return {"ranked_ids": list(TopologicalSorter(graph).static_order())}
    except CycleError as exc:
        raise ValueError(f"dependency cycle: {exc.args[1]}") from exc


def publish_jira(state, params, ctx, role):
    return {"jira_keys": {sid: ctx.publish(sid) for sid in state.get("ranked_ids", [])}}


def call_tool(state, params, ctx, role):
    """Runs one registered tool through the run's ToolRunner. Demo runs never touch the network; a live outside change needs the person's box ticked."""
    runner = getattr(ctx, "tool_runner", None)
    if runner is None:
        raise RuntimeError("no tool runner is configured for this run")
    args = {f: state.get(f) for f in params.get("inputs", [])}
    args.update(params.get("constants") or {})
    return {params["output"]: runner.call(params["tool"], args)}


IMPLS = {
    "call_tool": call_tool,
    "load_pdd": load_pdd,
    "template_check": template_check,
    "human_gate": human_gate,
    "llm_text": llm_text,
    "story_checks": story_checks,
    "rank_dependencies": rank_dependencies,
    "publish_jira": publish_jira,
}
IMPLS.update(RELEASE_IMPLS)
IMPLS.update(SPRINT_IMPLS)
IMPLS.update(AC_IMPLS)
IMPLS.update(EST_IMPLS)
from rel_impls import REL_IMPLS  # noqa: E402
IMPLS.update(REL_IMPLS)
from ops_impls import OPS_IMPLS  # noqa: E402
IMPLS.update(OPS_IMPLS)
from qa_impls import QA_IMPLS  # noqa: E402
IMPLS.update(QA_IMPLS)


class Context:
    """Runtime services the impls need. Tests inject fakes; production wires real clients."""

    def __init__(self, pdd_text: str = "", draft_fn=None, publish_fn=None, registry=None,
                 settings=None, collect_fn=None, send_fn=None, llm_fn=None,
                 jira_release_fn=None, now_fn=None, rules_path=None, fetch_sprint_fn=None,
                 today_fn=None, fetch_backlog_fn=None, read_story_fn=None, jira_append_fn=None,
                 fetch_history_fn=None, send_card_fn=None,
                 fetch_versions_fn=None, fetch_index_fn=None, page_chars_fn=None, index_url_fn=None,
                 notice_state_fn=None, save_notice_state_fn=None, send_notice_fn=None, reports_dir=None,
                 fetch_sprint_set_fn=None, fetch_minutes_fn=None, user_namer=None, fetch_service_desk_fn=None, dismissed_fn=None, post_items_fn=None):
        self._pdd = pdd_text
        self._llm = llm_fn
        self._publish = publish_fn or (lambda sid: f"JIRA-{sid}")
        self.registry = registry
        self.settings = settings or {}
        self._collect, self._send = collect_fn, send_fn
        self._jira_release = jira_release_fn
        self._now = now_fn or (lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.rules_path = rules_path
        self._fetch_sprint = fetch_sprint_fn
        self._fetch_backlog, self._read_story, self._jira_append = fetch_backlog_fn, read_story_fn, jira_append_fn
        self._fetch_history, self._send_card = fetch_history_fn, send_card_fn
        self._today = today_fn or date.today
        self._fetch_versions, self._fetch_index, self.page_chars = fetch_versions_fn, fetch_index_fn, page_chars_fn
        self._index_url, self._notice_state, self._save_notice, self._send_notice = index_url_fn, notice_state_fn, save_notice_state_fn, send_notice_fn
        self._notice_mem = {}
        self.reports_dir = reports_dir
        self._fetch_sprint_set, self._fetch_minutes, self._user_namer = fetch_sprint_set_fn, fetch_minutes_fn, user_namer
        self._fetch_desk, self._dismissed, self._post_items = fetch_service_desk_fn, dismissed_fn, post_items_fn

    def load_pdd(self) -> str:
        return self._pdd

    def model(self, role: str) -> str:
        return self.registry.model_for(role) if self.registry else role

    def llm(self, role: str, task: str, payload: Any) -> Any:
        """One model call: llm_fn(model_name, task, payload). Tests inject a fake; production uses llm_live.make_anthropic_llm()."""
        return self._llm(self.model(role), task, payload)

    def publish(self, sid: str) -> str:
        return self._publish(sid)

    def collect_stories(self, state):
        return self._collect(state)

    def send_teams(self, payload: str, revision: int, body: dict) -> dict:
        return self._send(payload, revision, body)

    def jira_create(self, release: dict, sprint_plan: dict) -> dict:
        return self._jira_release(release, sprint_plan)

    def now(self) -> str:
        return self._now()

    def today(self) -> date:
        return self._today()

    def fetch_sprint(self, state):
        return self._fetch_sprint(state)

    def fetch_backlog(self, state):
        return self._fetch_backlog(state)

    def read_story(self, key, jira_cfg):
        return self._read_story(key, jira_cfg)

    def jira_append(self, key, text, fingerprint):
        if self._jira_append is None:
            raise RuntimeError("no Jira writer is configured: the append step cannot run")
        return self._jira_append(key, text, fingerprint)

    def fetch_history(self, state, n):
        return self._fetch_history(state, n)

    def fetch_versions(self, project):
        if self._fetch_versions is None:
            raise RuntimeError("no Jira versions reader is configured")
        return self._fetch_versions(project)

    def fetch_index(self, rules):
        if self._fetch_index is None:
            raise RuntimeError("no Confluence index reader is configured")
        return self._fetch_index(rules)

    def index_url(self, rules):
        return self._index_url(rules) if self._index_url else ""

    def notice_state(self, name):
        return self._notice_state(name) if self._notice_state else self._notice_mem.setdefault(name, {})

    def save_notice_state(self, name, state):
        if self._save_notice:
            self._save_notice(name, state)
        else:
            self._notice_mem[name] = state

    def send_notice(self, kind, message, roles, attachment=None):
        if self._send_notice is None:
            raise RuntimeError("no notice sender is configured: the send step cannot run")
        return self._send_notice(kind, message, roles, attachment)

    def send_card(self, key, card):
        if self._send_card is None:
            raise RuntimeError("no card sender is configured: the post step cannot run")
        return self._send_card(key, card)

    # ---- operations skills (sprint metrics, minutes of meeting, retro, service desk)
    def fetch_sprint_set(self, state, with_issues=True):
        if self._fetch_sprint_set is None:
            raise RuntimeError("no sprint reader is configured")
        return self._fetch_sprint_set(state, with_issues)

    def fetch_minutes(self, rules, preview, only):
        if self._fetch_minutes is None:
            raise RuntimeError("no minutes-of-meeting reader is configured")
        return self._fetch_minutes(rules, self.today(), preview, only)

    def user_namer(self):
        """A function from a Confluence account id to a display name, or None to let the project's own code look it up."""
        return self._user_namer

    def fetch_service_desk(self, state):
        if self._fetch_desk is None:
            raise RuntimeError("no service desk reader is configured")
        return self._fetch_desk(state)

    def dismissed(self):
        """The dismissed reminders, or None to let the project's own code read runs/dismissed.json."""
        return self._dismissed() if self._dismissed else None

    def post_items(self, items, rules):
        if self._post_items is None:
            raise RuntimeError("no Teams sender is configured: the post step cannot run")
        return self._post_items(items, rules)
