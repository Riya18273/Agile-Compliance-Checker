"""CLI + simple supervisor router.
  python -m agent.cli planning --team T --board 12 [--sprint-state future|active]
  python -m agent.cli daily    --team T --board 12
  python -m agent.cli route "is the next sprint ready for planning?" --team T --board 12
  python -m agent.cli docs     --team T --project KEY [--send]   (release documents; dry run unless --send)
Add --explain to get a short LLM summary (small tier). Reports go to reports/, audit JSON to runs/."""
from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path

from . import audit, checks, notify, release_docs
from .jira import JiraClient
from .rules import load_rules

REPORTS = Path(__file__).resolve().parent.parent / "reports"

ROUTES = [  # (keywords, agent). First match wins; order mirrors the supervisor skill.
    (("frs", "requirement", "write stories"), "frs"),
    (("release",), "releases"),  # before the "ready" / "review" keywords below
    (("refinement", "backlog"), "refinement"),  # before planning: "is the backlog ready" must not match "ready"
    (("planning", "ready", "dor", "capacity", "commit"), "planning"),
    (("stuck", "blocker", "blocked", "stand-up", "standup", "daily", "stale"), "daily"),
    (("retro", "review"), "retro"),
    (("velocity", "cycle time", "metrics"), "metrics"),
    (("report", "roll-up", "trend"), "report"),
]
NOT_BUILT = {"refinement", "retro", "metrics", "report"}


def route(text: str) -> str | None:
    t = text.lower()
    return next((agent for kws, agent in ROUTES if any(k in t for k in kws)), None)


def render(title: str, meta: dict, findings: list[checks.Finding], summary: str = "") -> str:
    live = [f for f in findings if not f.waived]
    waived = [f for f in findings if f.waived]
    n = lambda s: sum(1 for f in live if f.severity == s)  # noqa: E731
    verdict = "FAIL" if n("fail") else ("PASS WITH WARNINGS" if n("warn") else "PASS")
    lines = [f"# {title}", "", *[f"- {k}: {v}" for k, v in meta.items()], "",
             f"**Result: {verdict}** ({n('fail')} fail, {n('warn')} warn, {len(waived)} waived)", ""]
    if summary:
        lines += [summary, ""]
    if live:
        lines += ["| Severity | Rule | Issue | Evidence | Suggested fix |", "|---|---|---|---|---|"]
        lines += [f"| {f.severity} | {f.rule} | {f.issue_key or '-'} | {f.evidence} | {f.suggestion} |" for f in live]
    if waived:
        lines += ["", "## Waived", *[f"- {f.rule} {f.issue_key or ''}: {f.evidence} (waiver: {f.waived})" for f in waived]]
    return "\n".join(lines) + "\n"


def _explain(report: str) -> str:
    from .models import complete

    return complete("small",
                    "You help a Scrum coach. In 3 to 5 sentences summarise this compliance report: the main "
                    "pattern, the most important items (cite issue keys) and one question to ask the team. "
                    "Use only facts in the report.", report)


def _save(agent: str, team: str, rules_meta: tuple, inputs: dict, findings: list, text: str) -> tuple[Path, Path]:
    REPORTS.mkdir(exist_ok=True)
    rp = REPORTS / f"{datetime.now():%Y%m%d_%H%M}_{agent}_{team}.md"
    rp.write_text(text, encoding="utf-8")
    ap = audit.record_run(agent, team, rules_meta[1], rules_meta[2], inputs, [f.to_dict() for f in findings], str(rp))
    return rp, ap


def run_planning(a) -> None:
    rules, ver, src = load_rules(a.team)
    jira = JiraClient()
    cands = jira.sprints(a.board, a.sprint_state)
    if not cands:
        raise SystemExit(f"No {a.sprint_state} sprint on board {a.board}")
    sprint = cands[0]
    issues = jira.sprint_issues(sprint.id, rules["jira"])
    history = [sum(i.points or 0 for i in jira.sprint_issues(s.id, rules["jira"]) if i.status_category == "done")
               for s in jira.sprints(a.board, "closed")[-rules["velocity"]["window_sprints"]:]]
    vel = checks.velocity_average(history, rules["velocity"]["window_sprints"])
    findings = checks.check_planning(sprint, issues, vel, rules, datetime.now().date())
    meta = {"Team": a.team, "Sprint": f"{sprint.name} ({sprint.state})", "Rules": f"{src} @ {ver}",
            "Issues checked": len(issues), "Average velocity": f"{vel:.1f}" if vel is not None else "n/a",
            "Note": "Velocity = points of done issues currently in each closed sprint"}
    text = render("Sprint Planning Compliance", meta, findings)
    if a.explain:
        text = render("Sprint Planning Compliance", meta, findings, _explain(text))
    rp, ap = _save("planning", a.team, (rules, ver, src), {"board": a.board, "sprint": sprint.id}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def run_daily(a) -> None:
    rules, ver, src = load_rules(a.team)
    jira = JiraClient()
    cands = jira.sprints(a.board, "active")
    if not cands:
        raise SystemExit(f"No active sprint on board {a.board}")
    sprint = cands[0]
    issues = jira.sprint_issues(sprint.id, rules["jira"])
    findings = checks.check_daily(sprint, issues, rules, datetime.now())
    cap = rules["daily"]["max_items_reported"]
    shown, hidden = findings[:cap], max(0, len(findings) - cap)
    meta = {"Team": a.team, "Sprint": sprint.name, "Rules": f"{src} @ {ver}", "Issues checked": len(issues),
            "Calendar": "Weekends excluded; holidays and leave not modelled"}
    text = render("Daily Scrum Health", meta, shown)
    if hidden:
        text += f"\n{hidden} lower-priority findings not shown (max_items_reported={cap}); see the audit JSON.\n"
    if a.explain:
        text = render("Daily Scrum Health", meta, shown, _explain(text))
    rp, ap = _save("daily", a.team, (rules, ver, src), {"board": a.board, "sprint": sprint.id}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def run_releases(a) -> None:
    """Overdue releases: past release date and not marked released. Dry run unless --send."""
    if a.send and not notify.webhook_url():
        raise SystemExit(f"--send needs the {notify.ENV_URL} environment variable (a Teams/Slack/Power Automate webhook)")
    rules, ver, src = load_rules(a.team)
    today = datetime.now().date()
    findings = checks.check_releases(JiraClient().versions(a.project), rules, today)
    state = notify.load_state()
    due = notify.select_due(findings, state, rules, today)
    meta = {"Team": a.team, "Project": a.project, "Rules": f"{src} @ {ver}", "Today": today.isoformat()}
    text = render("Overdue Releases", meta, findings)
    sent = False
    if due:
        payload = notify.build_message(a.team, a.project, due, rules["release"]["scrum_master"], today)
        if a.send:
            notify.send(payload)
            notify.mark_sent(state, due, today)
            notify.save_state(state)
            sent = True
            text += f"\nNotified the Scrum Master about {len(due)} release(s).\n"
        else:
            text += (f"\nDry run: {len(due)} release(s) due a notification. Message:\n\n{payload['text']}\n\n"
                     f"Add --send (and set {notify.ENV_URL}) to send it.\n")
    elif findings:
        text += "\nNo notification due: waived, or already notified within remind_every_days.\n"
    rp, ap = _save("releases", a.team, (rules, ver, src),
                   {"project": a.project, "notified": sent, "notification_due": [f.issue_key for f in due]},
                   findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def _index_url(cfg: dict) -> str:
    base = os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/")
    kind = "folder" if cfg.get("index_root_type", "folder") == "folder" else "pages"
    return f"{base}/spaces/{cfg['index_space']}/{kind}/{cfg['index_root_id']}" if base and cfg.get("index_space") else ""


def run_docs(a) -> None:
    """Release documents: for each recently released version, are the required documents in the index? Dry run unless --send."""
    from . import confluence  # imported here: it needs bs4, which the other commands do not
    if a.send and not notify.webhook_url():
        raise SystemExit(f"--send needs the {notify.ENV_URL} environment variable (a Teams/Slack/Power Automate webhook)")
    rules, ver, src = load_rules(a.team)
    cfg = rules["release_documents"]
    today = datetime.now().date()
    meta = {"Team": a.team, "Project": a.project, "Rules": f"{src} @ {ver}", "Today": today.isoformat()}
    if not cfg["index_root_id"] or not cfg["index_space"]:
        f = checks.Finding("release_documents_index", "fail", None, "index_space and index_root_id are not set in the team rules",
                           "Set them in the release_documents block of the team rules file")
        text = render("Release Documents", meta, [f])
        rp, ap = _save("docs", a.team, (rules, ver, src), {"project": a.project, "checked": []}, [f], text)
        print(text, f"\nReport: {rp}\nAudit:  {ap}")
        return
    due_versions = release_docs.releases_to_check(JiraClient().versions(a.project), rules, today)
    findings: list = []
    checked: list = []
    actions: dict = {}
    state = release_docs.load_state()
    if due_versions:
        raw = confluence.descendants(cfg["index_root_id"], cfg.get("index_root_type", "folder"))
        pages = [release_docs.DocPage(str(r["id"]), r.get("title", ""), r.get("type", "page"), str(r["parentId"]) if r.get("parentId") else None,
                                      int(r.get("depth", 1))) for r in raw]
        if not any(p.parent_id == cfg["index_root_id"] for p in pages):
            f = checks.Finding("release_documents_index", "fail", None,
                               f"Nothing found under the index root {cfg['index_root_id']} in space {cfg['index_space']}",
                               "Check index_root_id and the Confluence access of the API user. The documents are not reported as missing")
            text = render("Release Documents", meta, [f])
            rp, ap = _save("docs", a.team, (rules, ver, src), {"project": a.project, "checked": []}, [f], text)
            print(text, f"\nReport: {rp}\nAudit:  {ap}")
            return
        cache: dict = {}

        def chars(pid: str):
            if pid not in cache:
                try:
                    cache[pid] = confluence.page_text_length(pid)
                except Exception:
                    cache[pid] = None  # not readable: counted as present, and the evidence says so
            return cache[pid]

        checked = [release_docs.check_release_docs(v, pages, rules, today, chars) for v in due_versions]
        findings = release_docs.findings(checked, a.project, rules, today)
        waived = {f.issue_key for f in findings if f.waived}
        for d in checked:
            key = f"{a.project}:{d.version}"
            actions[key] = "none" if key in waived else release_docs.decide(d.days, len(d.missing), cfg, state.get(key))
    index_url = _index_url(cfg)
    text = render("Release Documents", meta, findings)
    if not due_versions:
        text += f"\nNo release of {a.project} falls in the last {cfg['lookback_days']} days (and matches the name pattern): nothing to check.\n"
    out_msgs, excel = [], None
    sm = (cfg["recipients"] or {}).get("scrum_master", "")
    for d in checked:
        key, act = f"{a.project}:{d.version}", actions[f"{a.project}:{d.version}"]
        if act.startswith("reminder:"):
            out_msgs.append((key, act, "Scrum Master", release_docs.reminder_message(a.team, a.project, d, sm, index_url)))
        elif act == "escalate":
            if excel is None:
                excel = release_docs.build_workbook([x for x in checked if x.missing], a.project, index_url,
                                                    REPORTS / f"{datetime.now():%Y%m%d_%H%M}_release_documents_{a.team}.xlsx")
            out_msgs.append((key, act, "Compliance Officer and Development Lead", release_docs.escalation_message(a.team, a.project, d, excel.name)))
    sent = False
    for key, act, who, payload in out_msgs:
        text += f"\n{'Sent' if a.send else 'Dry run'}: {act} for {key} to the {who}:\n\n{payload['text']}\n"
        if a.send:
            notify.send(payload)
            release_docs.mark_sent(state, key, act, cfg, today)
            sent = True
    if sent:
        release_docs.save_state(state)
    if excel:
        text += f"\nWorkbook: {excel}\n(The webhook sends text only: attach the workbook when forwarding it.)\n"
    if out_msgs and not a.send:
        text += f"\nAdd --send (and set {notify.ENV_URL}) to send.\n"
    rp, ap = _save("docs", a.team, (rules, ver, src),
                   {"project": a.project, "checked": [d.version for d in checked], "actions": actions, "sent": sent}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="agent.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("planning", "daily", "route"):
        p = sub.add_parser(name)
        if name == "route":
            p.add_argument("text")
        p.add_argument("--team", required=True)
        p.add_argument("--board", type=int, required=True)
        p.add_argument("--sprint-state", default="future", choices=["future", "active"])
        p.add_argument("--explain", action="store_true")
    rel = sub.add_parser("releases", help="releases past their date and not marked released")
    rel.add_argument("--team", required=True)
    rel.add_argument("--project", required=True, help="Jira project key")
    rel.add_argument("--send", action="store_true", help="really send the notification (default: dry run)")
    dc = sub.add_parser("docs", help="required release documents present in the Confluence index")
    dc.add_argument("--team", required=True)
    dc.add_argument("--project", required=True, help="Jira project key")
    dc.add_argument("--send", action="store_true", help="really send the messages (default: dry run)")
    a = ap.parse_args()
    cmd = route(a.text) if a.cmd == "route" else a.cmd
    if cmd == "planning":
        run_planning(a)
    elif cmd == "daily":
        run_daily(a)
    elif cmd == "releases":
        if a.cmd == "releases":
            run_releases(a)
        else:
            print("Use: python -m agent.cli releases --team <team> --project <KEY> [--send]")
    elif cmd == "docs":
        run_docs(a)
    elif cmd == "frs":
        print("Use: python run.py --title '<FRS title>'  (FRS-to-Stories graph)")
    elif cmd in NOT_BUILT:
        print(f"The '{cmd}' agent is designed (see .claude/skills/) but not built yet.")
    else:
        print("Could not route that request. Try: planning, daily, FRS, refinement, retro, metrics, report.")


if __name__ == "__main__":
    main()
