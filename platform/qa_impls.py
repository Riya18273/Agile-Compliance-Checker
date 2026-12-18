"""Node implementations for the QA compliance checker.

qa_compliance_checks  runs the QA checks (qa_checks.py) on one sprint that the graph already read.
build_qa_items        turns the result into the card the project's Teams sender posts (job qa_compliance).
render_qa_report      the report: the card, then every finding, then what is exempt.

Read-only, no model. Posting is the generic post_project_items node, behind a human gate. An unreadable sprint is reported as a problem and never
as "no findings".
"""
from __future__ import annotations

import qa_checks
from ops_impls import _md_table, _plain, render_ops_report
from sprint_impls import issue_from_dict, sprint_from_dict


def _pick(sprint_set: dict, scope: str):
    """(entry or None, plain reason when there is none)."""
    if scope == "active":
        act = sprint_set.get("active")
        return (act, "") if act else (None, "no active sprint was read")
    closed = [x for x in sprint_set.get("closed") or [] if (x["sprint"].get("complete"))]
    if not closed:
        return None, "no closed sprint was read"
    return max(closed, key=lambda x: x["sprint"]["complete"]), ""


def qa_compliance_checks(state, params, ctx, role):
    rules = state["rules"]
    scope = qa_checks.config(rules)["scope"]
    if scope not in ("last_closed", "active"):
        raise ValueError(f"qa.scope must be last_closed or active, not {scope!r}")
    entry, why = _pick(state.get("sprint_set") or {}, scope)
    notes, problems = list(state.get("notes") or []), list(state.get("problems") or [])
    if entry is None:
        notes.append(f"QA compliance was not checked: {why}.")
        return {"qa": {"scope": scope, "sprint": None, "ran": False}, "notes": notes, "problems": problems}
    sp = sprint_from_dict(entry["sprint"])
    if entry.get("error"):                               # an unreadable sprint is a problem, never "no findings"
        problems.append(f"QA compliance: {sp.name} could not be read: {entry['error']}. Nothing was judged compliant or not.")
        return {"qa": {"scope": scope, "sprint": {"id": sp.id, "name": sp.name}, "ran": False}, "notes": notes, "problems": problems}
    issues = [issue_from_dict(d) for d in entry["issues"]]
    res = qa_checks.run_checks(sp, issues, rules, ctx.today(), scope)
    if not issues:
        notes.append(f"{sp.name} has no items, so there was nothing to check.")
    return {"qa": {"scope": scope, "ran": True, "sprint": {"id": sp.id, "name": sp.name, "end": sp.end.date().isoformat() if sp.end else None}, **res},
            "notes": notes, "problems": problems}


def build_qa_items(state, params, ctx, role):
    qa, rules = state["qa"], state["rules"]
    notes = list(state.get("notes") or [])
    base = {"items": [], "notes": notes}
    if not qa.get("ran"):
        return base
    cfg = qa_checks.config(rules)
    sp, c = qa["sprint"], qa["counts"]
    if "qa_compliance" not in ((rules.get("schedule") or {}).get("jobs") or {}):
        notes.append("Posting is not set up: add schedule.jobs.qa_compliance (and a channel) to the team rules. The report is complete; nothing can be posted until then.")
        return base
    live = [f for f in qa["findings"] if not f["waived"] and f["severity"] in ("fail", "warn")]
    if not live and cfg["post_when"] != "always" and not state.get("preview"):
        notes.append(f"QA compliance for {sp['name']}: {qa['verdict']}. No card is posted when nothing is found (qa.post_when: always, or a preview, posts it anyway).")
        return base
    cell = lambda n: f"!!{n}" if n else "0"          # noqa: E731  ('!!' highlights a cell in the card)
    summary = [[s["label"], str(s["checked"]), cell(s["fail"]), str(s["warn"]), str(s["waived"])] for s in qa["summary"] if s["checked"] or s["fail"] or s["warn"]]
    cap = int(cfg["max_rows"])
    rows = [[f["issue_key"] or "-", f["evidence"], f["suggestion"]] for f in live[:cap]]
    more = f" Showing the first {cap} of {len(live)} findings; the full list is in the report." if len(live) > cap else ""
    text = (f"Verdict: {qa['verdict'].upper()}. {c['fail']} fail, {c['warn']} warnings, {c['waived']} waived, {len(qa['cannot_check'])} could not be checked. "
            f"{c['stories']} stories ({c['exempt']} exempt from QA), {c['defects']} defects, {c['test_subtasks']} test sub-tasks.{more}")
    title = f"QA compliance: {sp['name']}" + (" (in progress)" if qa["scope"] == "active" else "")
    item = {"job": "qa_compliance", "key": str(sp["id"]), "title": title, "text": text, "row": None,
            "columns": ["Check", "Checked", "Fail", "Warn", "Waived"], "rows_table": summary, "widths": [6, 1, 1, 1, 1],
            "tables": [{"heading": "Findings", "columns": ["Item", "Finding", "Fix"], "rows": rows, "widths": [2, 6, 4]}] if rows else [], "actions": []}
    return {"items": [item], "notes": notes}


def render_qa_report(state, params, ctx, role):
    out = render_ops_report(state, {"heading": params.get("heading", "QA compliance")}, ctx, role)
    qa = state.get("qa") or {}
    if not qa.get("ran"):
        return out
    lines = [out["report_md"], ""]
    sp, c = qa["sprint"], qa["counts"]
    lines += [f"### Result for {sp['name']}", "",
              f"**{qa['verdict'].upper()}** - {c['fail']} fail, {c['warn']} warnings, {c['waived']} waived. "
              f"{c['stories']} stories ({c['exempt']} exempt from QA), {c['defects']} defects, {c['test_subtasks']} test sub-tasks checked.", ""]
    lines += _md_table(["Check", "Checked", "Fail", "Warn", "Waived"], [[s["label"], f"{s['checked']} {s['unit']}", s["fail"], s["warn"], s["waived"]] for s in qa["summary"]]) + [""]
    if qa["findings"]:
        lines += ["**All findings**", ""] + _md_table(["Item", "Severity", "Rule", "Finding", "Fix", "Status"],
              [[f["issue_key"] or "-", f["severity"], f["rule"], f["evidence"], f["suggestion"], ("waived: " + f["waived"]) if f["waived"] else "open"] for f in qa["findings"]]) + [""]
    if qa["exempt"]:
        lines += [f"**Exempt from QA (NO-QA):** {', '.join(qa['exempt'])}", ""]
    if qa["cannot_check"]:
        lines += [f"**Could not be checked:** {', '.join(qa['cannot_check'])} (a test sub-task was not read)", ""]
    return {"report_md": "\n".join(lines).rstrip(), "ready_to_send": out["ready_to_send"]}


QA_IMPLS = {"qa_compliance_checks": qa_compliance_checks, "build_qa_items": build_qa_items, "render_qa_report": render_qa_report}
