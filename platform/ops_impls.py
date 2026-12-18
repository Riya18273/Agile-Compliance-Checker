"""Node implementations for the operations skills: sprint metrics, MoM action tracker, retro pending, and SLA and linked-ticket watch.

The numbers, the owners and due dates, the SLA clocks and the card text all come from the project's own code: agent/metrics.py,
agent/mom_tracker.py, agent/service_desk.py, and the item builders in agent/runner.py (metrics_items, mom_items, retro_items, sla_items,
closed_link_items). This module reads the data into the graph, hands it to that code through a stand-in for the project's Jira client
(it answers from data the graph already read, so nothing is fetched twice), and posts after a person approves. No model is used: the
project's skills say these are all code.

Posting goes through the project's own Teams sender, so the channel, the ladder and the counters (runs/teams_posts.json) are the same
as when the project runs the job itself. A card the project has already posted is not posted again.
"""
from __future__ import annotations

import dataclasses
from datetime import date, datetime

import agent_bridge
from sprint_impls import _dt, _iso, issue_from_dict, issue_to_dict, sprint_from_dict, sprint_to_dict


# ---------------------------------------------------------------- conversions (state holds plain data)
def ticket_to_dict(t) -> dict:
    return _iso(dataclasses.asdict(t))


def ticket_from_dict(d: dict):
    sd = agent_bridge.module("service_desk")
    d = dict(d)
    d["created"], d["closed"] = _dt(d.get("created")), _dt(d.get("closed"))
    d["slas"] = [sd.Sla(**{**s, "breach_time": _dt(s.get("breach_time"))}) for s in d.get("slas") or []]
    return sd.Ticket(**d)


def page_to_dict(p: dict) -> dict:
    return {**p, "dated": p["dated"].isoformat() if p.get("dated") else None, "when": p["when"].isoformat() if p.get("when") else None}


def page_from_dict(d: dict) -> dict:
    day = lambda s: date.fromisoformat(s) if s else None      # noqa: E731
    return {**d, "dated": day(d.get("dated")), "when": day(d.get("when"))}


class DataJira:
    """Stands in for the project's JiraClient inside the project's runner.Context. It answers from the sprints and issues the graph already read,
    so the project's own item builders run unchanged and nothing is fetched twice. A sprint whose issues could not be read raises the recorded
    error, which the project's code reports as a problem, as it does when it reads Jira itself."""

    def __init__(self, sprint_set: dict):
        self.closed = [self._unpack(x) for x in sprint_set.get("closed") or []]
        self.active = self._unpack(sprint_set["active"]) if sprint_set.get("active") else None

    @staticmethod
    def _unpack(x):
        return sprint_from_dict(x["sprint"]), [issue_from_dict(i) for i in x["issues"]], x.get("error") or ""

    def sprints(self, board, state):
        if state == "closed":
            return [s for s, _, _ in self.closed]
        if state == "active":
            return [self.active[0]] if self.active else []
        return []

    def sprint_issues(self, sprint_id, jira_cfg):
        for s, issues, err in self.closed + ([self.active] if self.active else []):
            if s.id == sprint_id:
                if err:
                    raise RuntimeError(err)
                return issues
        raise RuntimeError(f"sprint {sprint_id} was not read")


def _plain(e: Exception) -> str:
    """A short, plain reason for a failed read. A missing setting is named (the .env variable), never shown as a KeyError."""
    name = str(e).strip("'\"")
    if isinstance(e, KeyError) and name.isupper() and "_" in name:
        return f"the setting {name} is not set (it should come from the project's .env file)"
    return f"{type(e).__name__}: {str(e)[:200]}"


def _runner_ctx(state, ctx, jira=None):
    runner = agent_bridge.module("runner")
    now = datetime.fromisoformat(ctx.now())
    rc = runner.Context(jira, state["rules"], int(state.get("board") or 0), state.get("project") or "", ctx.today(), now)
    rc.team, rc.preview = state.get("team", ""), bool(state.get("preview"))
    rc.dismissed = ctx.dismissed()
    return rc


def _built(items, rc, state, extra_notes=()):
    return {"items": _iso(items), "notes": list(state.get("notes") or []) + list(extra_notes) + list(rc.notes),
            "problems": list(state.get("problems") or []) + list(rc.problems)}


# ---------------------------------------------------------------- sprint metrics
def jira_fetch_sprint_set(state, params, ctx, role):
    if params.get("with_issues", True) and not state.get("board"):
        raise ValueError("board is required: the Jira board id")
    data = ctx.fetch_sprint_set(state, with_issues=bool(params.get("with_issues", True)))
    pack = lambda x: {"sprint": sprint_to_dict(x["sprint"]), "issues": [issue_to_dict(i) for i in x["issues"]], "error": x.get("error", "")}   # noqa: E731
    return {"sprint_set": {"closed": [pack(x) for x in data["closed"]], "active": pack(data["active"]) if data.get("active") else None}}


def build_metrics_item(state, params, ctx, role):
    runner = agent_bridge.module("runner")
    rc = _runner_ctx(state, ctx, DataJira(state["sprint_set"]))
    items = runner.metrics_items(rc)
    notes = []
    if not items and not rc.problems:
        if not state["rules"].get("metrics"):
            notes.append("The team rules have no 'metrics' block, so no scorecard is built.")
        else:
            win = (state["rules"]["schedule"]["jobs"].get("sprint_metrics") or {}).get("trigger_window_days", 7)
            notes.append(f"No sprint was completed in the last {win} days, so no scorecard is due. Tick 'Ignore the trigger window' to see the latest closed sprint.")
    return _built(items, rc, state, notes)


# ---------------------------------------------------------------- minutes of meeting: action items and retro pending
def confluence_fetch_minutes(state, params, ctx, role):
    cfg = state["rules"].get("mom_tracker") or {}
    only = (cfg.get("retro_category") or "Retro") if params.get("retro_only") else None
    try:
        pages = ctx.fetch_minutes(state["rules"], bool(state.get("preview")), only)
    except Exception as e:                        # the project's code reports an unreadable folder as a problem and sends nothing: keep that
        return {"minutes": [], "minutes_error": _plain(e)}
    return {"minutes": [page_to_dict(p) for p in pages], "minutes_error": ""}


def _minutes_source(state):
    def source():
        if state.get("minutes_error"):
            raise RuntimeError(state["minutes_error"])
        return [page_from_dict(p) for p in state["minutes"]]
    return source


def build_mom_item(state, params, ctx, role):
    runner = agent_bridge.module("runner")
    rc = _runner_ctx(state, ctx)
    rc.mom_source, rc.user_name = _minutes_source(state), ctx.user_namer()
    items = runner.mom_items(rc)
    notes = []
    if not items and not rc.problems:
        notes.append("No open action item was found in the minutes, so nothing is posted. "
                     "(The lookback is mom_tracker.lookback_days; a preview ignores it.)")
    return _built(items, rc, state, notes)


def build_retro_item(state, params, ctx, role):
    runner = agent_bridge.module("runner")
    rc = _runner_ctx(state, ctx, DataJira(state["sprint_set"]))
    rc.mom_source = _minutes_source(state)
    items = runner.retro_items(rc)
    notes = []
    if not items and not rc.problems:
        if not (state["rules"].get("retro") or {}).get("evidence_required"):
            notes.append("The team rules do not ask for retro evidence (retro.evidence_required), so nothing is checked.")
        else:
            notes.append("No reminder: no sprint was completed in the retro window, or its retro page exists, or the reminder was dismissed.")
    return _built(items, rc, state, notes)


# ---------------------------------------------------------------- service desk: SLA and linked tickets
def jira_fetch_service_desk(state, params, ctx, role):
    try:
        data = ctx.fetch_service_desk(state)
    except Exception as e:                        # never report an unreadable desk as "no breaches"
        return {"desk": {"open": [], "closed": []}, "desk_error": _plain(e)}
    return {"desk": {"open": [ticket_to_dict(t) for t in data["open"]], "closed": [ticket_to_dict(t) for t in data["closed"]]}, "desk_error": ""}


def _desk_ctx(state, ctx):
    rc = _runner_ctx(state, ctx)
    rc.only_key = state.get("ticket_key") or None
    rc._sd = {False: [ticket_from_dict(t) for t in state["desk"]["open"]], True: [ticket_from_dict(t) for t in state["desk"]["closed"]]}
    return rc


def _desk_unreadable(state):
    return {"items": list(state.get("items") or []), "notes": list(state.get("notes") or []) + [
        f"The service desk could not be read: {state['desk_error']}. No ticket was judged breached or clean."]} if state.get("desk_error") else None


def build_sla_items(state, params, ctx, role):
    if (bad := _desk_unreadable(state)):
        return bad
    runner = agent_bridge.module("runner")
    rc = _desk_ctx(state, ctx)
    return _built(runner.sla_items(rc), rc, state)


def build_closed_link_items(state, params, ctx, role):
    if state.get("desk_error"):
        return {"items": list(state.get("items") or []), "notes": list(state.get("notes") or [])}
    runner = agent_bridge.module("runner")
    rc = _desk_ctx(state, ctx)
    built = _built(runner.closed_link_items(rc), rc, state)
    built["items"] = list(state.get("items") or []) + built["items"]
    return built


# ---------------------------------------------------------------- report and post
def _md_table(columns, rows):
    clean = lambda c: str(c).replace("!!", "").replace("|", "/").replace("\n", " ")     # noqa: E731  ('!!' marks a highlighted cell in the card)
    return ["| " + " | ".join(clean(c) for c in columns) + " |", "|" + "---|" * len(columns), *["| " + " | ".join(clean(c) for c in r) + " |" for r in rows]]


def render_ops_report(state, params, ctx, role):
    lines = [f"## {params.get('heading', 'Report')}", ""]
    items = state.get("items") or []
    if not items:
        lines.append("Nothing is due: no card would be posted.")
    grouped: dict[tuple, dict] = {}
    for it in items:
        g = grouped.setdefault((it["job"], it["title"]), {"it": it, "rows": []})
        if it.get("row") is not None:
            g["rows"].append(it["row"])
    for (job, title), g in grouped.items():
        it = g["it"]
        lines += [f"### {title}", ""]
        if it.get("text"):
            lines += [it["text"], ""]
        main = g["rows"] or it.get("rows_table") or []
        if it.get("columns") and main:
            lines += _md_table(it["columns"], main) + [""]
        for t in it.get("tables") or []:
            lines += [f"**{t['heading']}**", "", *_md_table(t["columns"], t["rows"]), ""]
        lines.append(f"_Job `{job}`: the project's own sender decides the channel and whether it is due._")
        lines.append("")
    for n in state.get("notes") or []:
        lines += [f"_{n}_", ""]
    for p in state.get("problems") or []:
        lines += [f"**Could not read:** {p}", ""]
    if items:
        lines += [f"### {len(grouped)} card(s) ready to post, after your approval"]
    return {"report_md": "\n".join(lines).rstrip(), "ready_to_send": bool(items)}


def post_project_items(state, params, ctx, role):
    """The only outbound action. The project's sender checks the ladder and its counters: a card it has already posted is not posted again."""
    return {"sent": ctx.post_items(state["items"], state["rules"])}


OPS_IMPLS = {"jira_fetch_sprint_set": jira_fetch_sprint_set, "build_metrics_item": build_metrics_item,
             "confluence_fetch_minutes": confluence_fetch_minutes, "build_mom_item": build_mom_item, "build_retro_item": build_retro_item,
             "jira_fetch_service_desk": jira_fetch_service_desk, "build_sla_items": build_sla_items, "build_closed_link_items": build_closed_link_items,
             "render_ops_report": render_ops_report, "post_project_items": post_project_items}
