"""Node implementations for the release skills: release documentation compliance and release overdue watch.

All checks, timelines, messages and the Excel come from the project's own code (agent/release_docs.py, agent/checks.py, agent/notify.py).
This module only reads the data into the graph, calls that code, and sends after a person approves. No model is used: the project's skills
say the check and the timeline are code and the messages are fixed text.
"""
from __future__ import annotations

import dataclasses
import os
from datetime import date
from pathlib import Path

import agent_bridge


# ---------------------------------------------------------------- conversions (state holds plain data)
def version_to_dict(v) -> dict:
    return {"id": v.id, "name": v.name, "project": v.project, "released": bool(v.released), "archived": bool(v.archived),
            "release_date": v.release_date.isoformat() if v.release_date else None}


def version_from_dict(d: dict):
    jira = agent_bridge.agent()[2]
    return jira.Version(d["id"], d["name"], d["project"], d["released"], d["archived"], date.fromisoformat(d["release_date"]) if d["release_date"] else None)


def docs_to_dict(d) -> dict:
    return {"version": d.version, "release_date": d.release_date.isoformat(), "days": d.days, "results": [dataclasses.asdict(r) for r in d.results]}


def docs_from_dict(d: dict):
    rd = agent_bridge.module("release_docs")
    return rd.ReleaseDocs(d["version"], date.fromisoformat(d["release_date"]), d["days"], [rd.DocResult(**r) for r in d["results"]])


# ---------------------------------------------------------------- shared reads
def jira_fetch_versions(state, params, ctx, role):
    if not state.get("project"):
        raise ValueError("project is required: the Jira project key whose versions are read")
    return {"versions": [version_to_dict(v) for v in ctx.fetch_versions(state["project"])]}


# ---------------------------------------------------------------- release documentation compliance
def select_released_versions(state, params, ctx, role):
    rd = agent_bridge.module("release_docs")
    picked = rd.releases_to_check([version_from_dict(d) for d in state["versions"]], state["rules"], ctx.today())
    return {"releases": [version_to_dict(v) for v in picked]}


def confluence_fetch_index(state, params, ctx, role):
    rd = agent_bridge.module("release_docs")
    notes = list(state.get("notes") or [])
    try:
        pages = ctx.fetch_index(state["rules"])
    except Exception as e:                       # report it as a finding; never report all documents as missing
        notes.append(f"The document index could not be read ({type(e).__name__}: {str(e)[:200]}). No document was judged missing.")
        return {"index_pages": [], "index_ok": False, "notes": notes}
    if not pages:
        notes.append("The document index is empty or was not found. No document was judged missing: check release_documents.index_root_id.")
        return {"index_pages": [], "index_ok": False, "notes": notes}
    return {"index_pages": [dataclasses.asdict(p) if not isinstance(p, dict) else p for p in pages], "index_ok": True, "notes": notes}


def check_release_docs(state, params, ctx, role):
    rd = agent_bridge.module("release_docs")
    pages = [rd.DocPage(str(p["id"]), p["title"], p["type"], p.get("parent_id"), int(p.get("depth", 1))) for p in state["index_pages"]]
    chars = ctx.page_chars or (lambda _id: None)
    out = [rd.check_release_docs(version_from_dict(v), pages, state["rules"], ctx.today(), chars) for v in state["releases"]]
    return {"docs": [docs_to_dict(d) for d in out]}


def decide_doc_actions(state, params, ctx, role):
    rd = agent_bridge.module("release_docs")
    docs = [docs_from_dict(d) for d in state["docs"]]
    cfg, project, today = state["rules"]["release_documents"], state["project"], ctx.today()
    sent = {} if ctx.settings.get("manual_send") else ctx.notice_state("release_documents")      # a manual send overrides the reminder interval
    found = rd.findings(docs, project, state["rules"], today)
    waived = {f.issue_key: f.waived for f in found if f.waived}
    actions = []
    for d in docs:
        key = f"{project}:{d.version}"
        action = rd.decide(d.days, len(d.missing), cfg, sent.get(key))
        if key in waived and action not in ("compliant", "none"):
            action = "waived"
        actions.append({"key": key, "version": d.version, "days": d.days, "missing": len(d.missing), "total": len(d.results), "action": action,
                        "waived": waived.get(key)})
    return {"actions": actions, "findings": [f.to_dict() for f in found]}


def draft_doc_messages(state, params, ctx, role):
    rd = agent_bridge.module("release_docs")
    docs = {d["version"]: docs_from_dict(d) for d in state["docs"]}
    team, project, today = state["team"], state["project"], ctx.today()
    index_url = ctx.index_url(state["rules"])
    excel = f"release_documents_{project}_{today.isoformat()}.xlsx"
    msgs = []
    for a in state["actions"]:
        d = docs[a["version"]]
        if a["action"].startswith("reminder:"):
            m = rd.reminder_message(team, project, d, "", index_url)
            roles = ["scrum_master"]
        elif a["action"] == "escalate":
            m = rd.escalation_message(team, project, d, excel)
            roles = ["compliance_officer", "development_lead"]
        else:
            continue
        msgs.append({"key": a["key"], "version": a["version"], "action": a["action"], "roles": roles, "title": m["title"], "text": m["text"]})
    return {"messages": msgs}


def build_docs_workbook(state, params, ctx, role):
    rd = agent_bridge.module("release_docs")
    esc = {a["version"] for a in state["actions"] if a["action"] == "escalate"}
    if not esc:
        return {"workbook": ""}
    docs = [docs_from_dict(d) for d in state["docs"] if d["version"] in esc]
    base = ctx.reports_dir or os.path.join(agent_bridge.project_root(), "reports")
    path = Path(base) / f"release_documents_{state['project']}_{ctx.today().isoformat()}.xlsx"
    notes = list(state.get("notes") or [])
    try:
        rd.build_workbook(docs, state["project"], ctx.index_url(state["rules"]), path)
    except ImportError:
        notes.append("The Excel was not built: the openpyxl package is not installed (pip install openpyxl).")
        return {"workbook": "", "notes": notes}
    return {"workbook": str(path)}


def render_docs_report(state, params, ctx, role):
    project, today = state["project"], ctx.today()
    lines = [f"## Release documentation compliance: {project}", ""]
    if not state.get("versions") and not state.get("releases"):
        lines.append("No Jira versions were found.")
    elif not state.get("releases"):
        lines.append("No released version is inside the lookback window and matches the release name pattern, so nothing needs checking.")
    elif not state.get("index_ok"):
        lines.append("The releases below were not checked because the document index could not be read:")
        lines += [f"- {v['name']} (released {v['release_date']})" for v in state["releases"]]
    else:
        acts = {a["version"]: a for a in state.get("actions") or []}
        lines += ["| Release | Released | Days | Documents present | Missing | Action |", "|---|---|---|---|---|---|"]
        for d in state["docs"]:
            a = acts[d["version"]]
            miss = [r for r in d["results"] if r["status"] != "present"]
            what = {"none": "nothing yet (grace period or already sent)", "compliant": "compliant", "waived": f"waived: {a['waived']}",
                    "escalate": "escalate to the Compliance Officer and Development Lead, with the Excel"}.get(a["action"], "")
            if a["action"].startswith("reminder:"):
                what = f"reminder to the Scrum Master (day {a['action'].split(':')[1]} mark)"
            lines.append(f"| {d['version']} | {d['release_date']} | {d['days']} | {a['total'] - a['missing']} of {a['total']} | "
                         f"{', '.join(r['name'] + ' (' + r['status'] + ')' for r in miss) or '-'} | {what} |")
        lines += ["", "The clock starts on the Jira release date. Reminders go out once per mark; the Excel goes out once, from day "
                  f"{state['rules']['release_documents']['escalate_after_days']}."]
    for n in state.get("notes") or []:
        lines += ["", f"_{n}_"]
    msgs = state.get("messages") or []
    if msgs:
        lines += ["", f"### {len(msgs)} message(s) ready to send, after your approval", ""]
        for m in msgs:
            lines.append(f"- **{m['title']}** to {', '.join(m['roles'])}")
        if state.get("workbook"):
            lines.append(f"- Excel written to `{state['workbook']}`. The webhook cannot carry it: attach it when forwarding.")
    return {"report_md": "\n".join(lines), "ready_to_send": bool(msgs)}


def send_doc_notices(state, params, ctx, role):
    """The only outbound action. Counters are saved after every message, so a failure part-way keeps them exact."""
    rd = agent_bridge.module("release_docs")
    cfg, today, sent = state["rules"]["release_documents"], ctx.today(), ctx.notice_state("release_documents")
    out = []
    for m in state["messages"]:
        attach = (state.get("workbook") or None) if m["action"] == "escalate" else None      # only the escalation carries the Excel
        res = ctx.send_notice("release_documents", m, m["roles"], attach)
        if not str(res).startswith("dry run"):                  # a dry run sends nothing, so it must not count as a reminder
            rd.mark_sent(sent, m["key"], m["action"], cfg, today)
            ctx.save_notice_state("release_documents", sent)
        out.append({"key": m["key"], "action": m["action"], "result": res})
    return {"sent": out}


# ---------------------------------------------------------------- release overdue watch
def check_overdue_releases(state, params, ctx, role):
    checks, _, _ = agent_bridge.agent()
    found = checks.check_releases([version_from_dict(d) for d in state["versions"]], state["rules"], ctx.today())
    return {"findings": [f.to_dict() for f in found]}


def select_due_overdue(state, params, ctx, role):
    checks = agent_bridge.agent()[0]
    notify = agent_bridge.module("notify")
    found = [checks.Finding(**d) for d in state["findings"]]
    history = {} if ctx.settings.get("manual_send") else ctx.notice_state("release_overdue")      # a manual send overrides the reminder interval
    due = notify.select_due(found, history, state["rules"], ctx.today())
    due_keys = {f.issue_key for f in due}
    return {"due": [f.to_dict() for f in due],
            "waived": [f.to_dict() for f in found if f.waived],
            "recently_notified": [f.to_dict() for f in found if not f.waived and f.issue_key not in due_keys]}


def draft_overdue_message(state, params, ctx, role):
    checks = agent_bridge.agent()[0]
    notify = agent_bridge.module("notify")
    due = [checks.Finding(**d) for d in state["due"]]
    lines = [f"## Release overdue watch: {state['project']}", ""]
    if not state.get("findings"):
        lines.append("No release is past its release date without being marked as released.")
    else:
        lines += ["| Release | Severity | Status |", "|---|---|---|"]
        for d in state["findings"]:
            status = ("waived: " + d["waived"]) if d["waived"] else ("notify now" if d in state["due"] else "reminded recently")
            lines.append(f"| {d['issue_key']} | {d['severity']} | {status} |")
        lines += ["", *[f"- {d['evidence']}" for d in state["findings"]]]
    if not due:
        return {"message": {}, "report_md": "\n".join(lines), "ready_to_send": False}
    sm = (state["rules"].get("release") or {}).get("scrum_master", "")
    msg = notify.build_message(state["team"], state["project"], due, sm, ctx.today())
    lines += ["", f"### Message ready to send to the Scrum Master channel, after your approval", "", f"**{msg['title']}**"]
    return {"message": msg, "report_md": "\n".join(lines), "ready_to_send": True}


def send_overdue_notice(state, params, ctx, role):
    checks = agent_bridge.agent()[0]
    notify = agent_bridge.module("notify")
    due = [checks.Finding(**d) for d in state["due"]]
    res = ctx.send_notice("release_overdue", state["message"], ["scrum_master"], None)
    if not str(res).startswith("dry run"):                      # a dry run sends nothing, so it must not count as a reminder
        st = ctx.notice_state("release_overdue")
        notify.mark_sent(st, due, ctx.today())
        ctx.save_notice_state("release_overdue", st)
    return {"sent": [{"key": f.issue_key, "action": "overdue reminder", "result": res} for f in due]}


REL_IMPLS = {"jira_fetch_versions": jira_fetch_versions, "select_released_versions": select_released_versions,
             "confluence_fetch_index": confluence_fetch_index, "check_release_docs": check_release_docs, "decide_doc_actions": decide_doc_actions,
             "draft_doc_messages": draft_doc_messages, "build_docs_workbook": build_docs_workbook, "render_docs_report": render_docs_report,
             "send_doc_notices": send_doc_notices, "check_overdue_releases": check_overdue_releases, "select_due_overdue": select_due_overdue,
             "draft_overdue_message": draft_overdue_message, "send_overdue_notice": send_overdue_notice}
