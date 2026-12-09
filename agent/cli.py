"""CLI + simple supervisor router.
  python -m agent.cli planning --team T --board 12 [--sprint-state future|active]
  python -m agent.cli daily    --team T --board 12
  python -m agent.cli route "is the next sprint ready for planning?" --team T --board 12
  python -m agent.cli docs     --team T --project KEY [--send]   (release documents; dry run unless --send)
  python -m agent.cli run --team T --board 12 --project KEY [--jobs a,b] [--preview] [--apply]   (real messages from live Jira; dry run unless --apply)
  python -m agent.cli heartbeat --team T [--apply]   (alert the Escalation channel when no run is recorded today)
  python -m agent.cli teams-send --team T --items FILE [--apply] [--date YYYY-MM-DD] [--show-card]   (dry run unless --apply)
  python -m agent.cli teams-status --team T                                   (per skill and channel: posted or not)
  python -m agent.cli teams-test   --team T [--channel KEY] [--apply]        (a harmless test card per channel; dry run unless --apply)
  python -m agent.cli confluence-publish --team T --bundle DIR [--space KEY] [--create-space] [--apply]   (dry run unless --apply)
Add --explain to get a short LLM summary (small tier). Reports go to reports/, audit JSON to runs/."""
from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime
from pathlib import Path

from . import audit, checks, confluence_writer, dismiss, env, heartbeat, notify, plan_job, release_docs, runner, teams_sender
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


def team_rules(team: str, apply: bool = False):
    """The team's rules. If there is no rules/<team>.yaml, load_rules falls back to the example file or the built-in defaults. That is fine to look at,
    but a real run must never use another team's settings: with --apply it stops, otherwise it prints a clear warning."""
    rules, ver, src = load_rules(team)
    if src.endswith("team-rules.example.yaml") or src == "built-in defaults":
        msg = (f"There is no rules/{team}.yaml, so the {'example file' if src.endswith('.yaml') else 'built-in defaults'} would be used. "
               f"Check the team name (for example --team m5r).")
        if apply:
            raise SystemExit("STOPPED: " + msg + " Nothing was posted or written.")
        print("WARNING: " + msg + chr(10))
    return rules, ver, src


def run_planning(a) -> None:
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    jira = JiraClient()
    cands = jira.sprints(a.board, a.sprint_state)
    if not cands:
        raise SystemExit(f"No {a.sprint_state} sprint on board {a.board}")
    sprint = cands[0]
    issues = jira.sprint_issues(sprint.id, rules["jira"])
    history = checks.velocity_history([jira.sprint_issues(s.id, rules["jira"]) for s in jira.sprints(a.board, "closed")[-rules["velocity"]["window_sprints"]:]])
    vel = checks.velocity_average(history, rules["velocity"]["window_sprints"])
    findings = checks.check_planning(sprint, issues, vel, rules, datetime.now().date())
    meta = {"Team": a.team, "Sprint": f"{sprint.name} ({sprint.state})", "Rules": f"{src} @ {ver}",
            "Issues checked": len(issues), "Average velocity": f"{vel:.1f}" if vel is not None else "n/a",
            "Note": "Velocity = points completed per closed sprint; a finished item is counted once, in the newest sprint it belongs to"}
    text = render("Sprint Planning Compliance", meta, findings)
    if a.explain:
        text = render("Sprint Planning Compliance", meta, findings, _explain(text))
    rp, ap = _save("planning", a.team, (rules, ver, src), {"board": a.board, "sprint": sprint.id}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def run_daily(a) -> None:
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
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
    text = render("Daily Scrum Updates", meta, shown)
    if hidden:
        text += f"\n{hidden} lower-priority findings not shown (max_items_reported={cap}); see the audit JSON.\n"
    if a.explain:
        text = render("Daily Scrum Updates", meta, shown, _explain(text))
    rp, ap = _save("daily", a.team, (rules, ver, src), {"board": a.board, "sprint": sprint.id}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def run_releases(a) -> None:
    """Overdue releases: past release date and not marked released. Dry run unless --send."""
    if a.send and not notify.webhook_url():
        raise SystemExit(f"--send needs the {notify.ENV_URL} environment variable (a Teams/Slack/Power Automate webhook)")
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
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
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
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


def run_confluence_publish(a) -> None:
    """Publish a bundle of pages and attachments to an allowed Confluence space. Dry run unless --apply: a dry run makes no network call."""
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    cfg = rules.get("confluence_writes") or {}
    allowed = cfg.get("allowed_spaces") or []
    space = a.space or cfg.get("space") or ""
    meta = {"Team": a.team, "Space": space, "Rules": f"{src} @ {ver}", "Mode": "APPLY" if a.apply else "dry run"}
    findings: list = []
    try:
        bundle = confluence_writer.load_bundle(Path(a.bundle))
        acts = confluence_writer.plan(bundle, space, a.create_space)
        confluence_writer.check_allowed(space, allowed)
        if a.apply and getattr(a, "refresh", False):
            acts = confluence_writer.ConfluenceWriter.from_env().refresh(bundle, space, allowed, cfg.get("refresh_pages") or [])
        elif a.apply:
            acts = confluence_writer.ConfluenceWriter.from_env().publish(bundle, space, allowed, cfg.get("parent_page_id") or None, a.create_space)
    except confluence_writer.PublishError as e:
        findings.append(checks.Finding("confluence_publish", "fail", None, str(e), "Fix the setting named in the message and run again"))
        acts = []
    lines = [x.line() for x in acts]
    text = render("Confluence Publish", meta, findings) + "\n" + "\n".join(lines) + ("\n\nDry run: nothing was written. Add --apply to write.\n" if not a.apply and not findings else "\n")
    rp, ap = _save("confluence-publish", a.team, (rules, ver, src), {"space": space, "apply": a.apply, "actions": lines}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")
    if findings:
        raise SystemExit(1)


def run_teams_send(a) -> None:
    """Post due messages to the Teams channels from schedule.jobs. Dry run unless --apply: planning makes no network call."""
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    today = date.fromisoformat(a.date) if a.date else datetime.now().date()
    state = teams_sender.load_state()
    meta = {"Team": a.team, "Day": today.isoformat(), "Rules": f"{src} @ {ver}", "Mode": "APPLY" if a.apply else "dry run"}
    findings: list = []
    lines: list = []
    posts: list = []
    try:
        items = json.loads(Path(a.items).read_text(encoding="utf-8"))
        posts = teams_sender.plan_posts(items, rules, state, today)
        lines = teams_sender.describe(posts, rules)
        if a.apply:
            try:
                teams_sender.send_posts(posts, rules, state, today)
            finally:
                teams_sender.save_state(state)
            lines = teams_sender.describe(posts, rules)
    except (teams_sender.SenderError, OSError, ValueError, KeyError) as e:
        findings.append(checks.Finding("teams_send", "fail", None, f"{type(e).__name__}: {e}", "Fix the setting or the items file named in the message"))
        lines = teams_sender.describe(posts, rules) if posts else lines
    if not posts and not findings:
        lines = ["Nothing is due today (not a working day, a limit was reached, or no items)."]
    text = render("Teams Send", meta, findings) + "\n" + "\n".join(lines) + ("\n\nDry run: nothing was posted. Add --apply to post.\n" if not a.apply and not findings else "\n")
    if a.show_card:
        text += "\n" + "\n".join(json.dumps(p.card, indent=1) for p in posts) + "\n"
    rp, ap = _save("teams-send", a.team, (rules, ver, src), {"apply": a.apply, "day": today.isoformat(), "posts": lines}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")
    if findings:
        raise SystemExit(1)


def run_teams_status(a) -> None:
    """For every skill and channel: have messages been posted? Reads our own send records, makes no network call."""
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    state = teams_sender.load_state()
    rows = teams_sender.status_rows(rules, state)
    findings: list = []
    lines = [f"{'Skill':<28} {'Channel':<22} {'Posts':>5} {'Items':>5}  {'Last post':<11} Webhook variable"]
    for r in rows:
        lines.append(f"{r['skill']:<28} {r['channel_name']:<22} {r['posts']:>5} {r['items']:>5}  {r['last'] or '-':<11} {r['env']}: {'set' if r['env_set'] else 'NOT SET'}")
        if not r["known"]:
            findings.append(checks.Finding("teams_channel", "fail", None, f"{r['skill']} posts to '{r['channel']}', which is not in notifications.channels", "Add the channel to the rules"))
        elif not r["env_set"]:
            findings.append(checks.Finding("teams_channel", "warn", None, f"{r['skill']} to {r['channel_name']}: {r['env']} is not set, so it cannot post", f"Create the workflow for {r['channel_name']} and put its address in .env"))
        if r["posts"] == 0:
            findings.append(checks.Finding("teams_posted", "warn", None, f"{r['skill']} has never posted to {r['channel_name']}", "Expected until its messages are produced and sent"))
    for x, y in teams_sender.duplicate_webhooks(rules):
        findings.append(checks.Finding("teams_duplicate_webhook", "fail", None, f"The {x} and {y} channels use the same webhook address, so one of them posts into the other",
                                       "Give each channel its own workflow and address in .env"))
    for n in env.shadowed():
        findings.append(checks.Finding("env_shadowed", "warn", None, f"{n} is set in this PowerShell window with a different value than .env, so the window's value is used",
                                       f"Run: Remove-Item Env:{n}   (or close and reopen PowerShell)"))
    meta = {"Team": a.team, "Rules": f"{src} @ {ver}", "Records": str(teams_sender.STATE_FILE.name)}
    text = render("Teams Post Status", meta, findings) + "\n" + "\n".join(lines) + "\n\nThis shows what we sent and the workflow accepted. It cannot see Teams: if a post is missing in a channel, open the workflow's run history in Power Automate.\n"
    rp, ap = _save("teams-status", a.team, (rules, ver, src), {"rows": rows}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")


def run_teams_test(a) -> None:
    """Post a harmless test card to each channel (dry run unless --apply). Counters are not touched."""
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    findings: list = []
    try:
        results = teams_sender.send_tests(rules, a.channel, a.apply, datetime.now().strftime("%d %b %Y %H:%M"))
    except teams_sender.SenderError as e:
        findings.append(checks.Finding("teams_test", "fail", None, str(e), "Use a channel from notifications.channels"))
        results = []
    lines = []
    for r in results:
        lines.append(f"[{r['status']}] {r['name']} (env {r['env']}: {'set' if r['env_set'] else 'NOT SET'})" + (f": {r['detail']}" if r["detail"] else ""))
        if r["status"] in ("failed", "sent") or a.shape:
            lines.append(f"    address shape: {teams_sender.webhook_shape(os.environ.get(r['env'] or '-', ''))}")
        if r["status"] in ("failed", "skipped"):
            findings.append(checks.Finding("teams_test", "fail" if r["status"] == "failed" else "warn", None, f"{r['name']}: {r['detail']}", "Check the workflow and the variable in .env"))
    for x, y in teams_sender.duplicate_webhooks(rules):
        findings.append(checks.Finding("teams_duplicate_webhook", "fail", None, f"The {x} and {y} channels use the same webhook address, so one of them posts into the other",
                                       "Give each channel its own workflow and address in .env"))
    for n in env.shadowed():
        findings.append(checks.Finding("env_shadowed", "warn", None, f"{n} is set in this PowerShell window with a different value than .env, so the window's value is used",
                                       f"Run: Remove-Item Env:{n}   (or close and reopen PowerShell)"))
    for n in env.duplicates():
        findings.append(checks.Finding("env_duplicate", "warn", None, f"{n} is defined on more than one line of .env: only the last line is used",
                                       "Keep one line for it and delete the others"))
    meta = {"Team": a.team, "Rules": f"{src} @ {ver}", "Mode": "APPLY" if a.apply else "dry run"}
    tail = "\n\nNow look in each channel for the test card.\n" if a.apply else "\n\nDry run: nothing was posted. Add --apply to post a test card to each channel.\n"
    text = render("Teams Channel Test", meta, findings) + "\n" + "\n".join(lines) + tail
    rp, ap = _save("teams-test", a.team, (rules, ver, src), {"apply": a.apply, "results": results}, findings, text)
    print(text, f"\nReport: {rp}\nAudit:  {ap}")
    if any(f.severity == "fail" for f in findings):
        raise SystemExit(1)


def run_runner(a) -> None:
    """Read live Jira, build each skill's real messages and post them to their channels. Dry run unless --apply.
    --preview posts each skill's real content once, marked as a preview, ignoring the schedule and without touching the counters."""
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    now = datetime.now()
    today = date.fromisoformat(a.date) if a.date else now.date()
    # No --jobs: every built job except those switched off in the rules (schedule.jobs.<job>.enabled: false). Naming a job with --jobs always runs it.
    jobs_cfg = rules.get("schedule", {}).get("jobs", {}) or {}
    wanted = [j.strip() for j in a.jobs.split(",")] if a.jobs else [j for j in runner.SUPPORTED if (jobs_cfg.get(j) or {}).get("enabled", True)]
    findings: list = []
    items: list = []
    failures: list = []
    unbuilt = [j for j in wanted if j in runner.NOT_BUILT]
    ctx = runner.Context(JiraClient(), rules, a.board, a.project, today, now)
    ctx.preview = a.preview
    ctx.team = a.team
    ctx.only_key = getattr(a, "key", None)
    ctx.state = teams_sender.load_state() if not a.preview else {}
    for job in [j for j in wanted if j not in runner.NOT_BUILT]:
        try:
            items += runner.build_items(job, ctx)
        except Exception as e:  # noqa: BLE001  one failing job must not stop the others
            failures.append((job, type(e).__name__))
            findings.append(checks.Finding("runner_job", "fail", None, f"{job} failed: {runner.safe_error(e)}", "Run python -m agent.doctor to check access"))
    snap_lines: list = []
    over = [i for i in items if i["job"] == "overdue_release"]
    if "overdue_release" in wanted and "overdue_release" not in [f for f, _ in failures]:
        snap_lines, snap_ok, snap_problem = runner.refresh_overdue_snapshot(rules, over, a.project, now, a.apply, a.preview, REPORTS / "snapshots" / "overdue")
        if not snap_ok:
            failures.append(("overdue_release (download page)", "RefreshError"))
            findings.append(checks.Finding("snapshot_refresh", "warn", None, snap_problem, "Check CONFLUENCE_WRITE_TOKEN in .env and confluence_writes in the rules"))
            for i in over:
                i["download_url"] = ""
                i["text"] = "The download page could not be refreshed today, so no download link is shown."
    plan_lines: list = []
    if ctx.plan_info is not None:
        plan_lines, plan_ok, plan_problem, plan_url = plan_job.publish_plan_page(rules, ctx.plan_info, now, a.apply, a.preview, REPORTS / "snapshots" / "release_plan")
        note = next((i for i in items if i["job"] == "release_plan"), None)
        if note is not None and plan_url and plan_ok:
            note["actions"] = [{"title": "Open the plan page", "url": plan_url}] + note.get("actions", [])
        if not plan_ok:
            failures.append(("release_plan (plan page)", "PublishError"))
            findings.append(checks.Finding("plan_page", "warn", None, plan_problem, "Check CONFLUENCE_WRITE_TOKEN in .env and confluence_writes in the rules"))
            if note is not None:
                note["text"] += " The plan page could not be updated today."
    for problem in ctx.problems:     # a part of a message could not be read: say so, never stay silent
        failures.append(("weekly_summary (" + problem.split(":")[0] + ")", "ReadError"))
        findings.append(checks.Finding("runner_part", "warn", None, problem, "Run python -m agent.doctor to check Confluence access"))
    for note in ctx.notes:           # facts for the report that are not in the card (for example how to dismiss a reminder)
        findings.append(checks.Finding("runner_note", "info", None, note, ""))
    state = teams_sender.load_state() if not a.preview else {}
    lines: list = []
    posts: list = []
    try:
        posts = teams_sender.plan_posts(items, rules, state, today, force=a.preview)
        lines = teams_sender.describe(posts, rules)
        if a.apply:
            try:
                teams_sender.send_posts(posts, rules, state, today)
            finally:
                if not a.preview:
                    teams_sender.save_state(state)
            lines = teams_sender.describe(posts, rules)
    except teams_sender.SenderError as e:
        findings.append(checks.Finding("teams_send", "fail", None, str(e), "Fix the setting named in the message"))
    if failures:
        alert = teams_sender.alert_post(rules, [j for j, _ in failures], today)
        lines.append(f"[{'sent' if a.apply else 'planned'}] escalation alert: {len(failures)} job(s) failed: " + ", ".join(j for j, _ in failures))
        if a.apply:
            try:
                teams_sender.send_posts([alert], rules, {}, today)
            except teams_sender.SenderError as e:
                findings.append(checks.Finding("teams_alert", "fail", None, str(e), "Check TEAMS_WEBHOOK_ESCALATION"))
    if a.apply and not a.preview and not any(f.rule == "teams_send" for f in findings):
        hb = heartbeat.load()
        heartbeat.record(hb, today, [j for j in wanted if j not in runner.NOT_BUILT], [j for j, _ in failures])
        heartbeat.save(hb)
        lines.append("Run recorded for the heartbeat check.")
    lines += snap_lines + plan_lines
    if unbuilt:
        lines.append("Not built yet, skipped: " + ", ".join(unbuilt))
    if not posts and not failures:
        lines.append("Nothing is due today (not a working day, a limit was reached, or nothing to report).")
    meta = {"Team": a.team, "Day": today.isoformat(), "Rules": f"{src} @ {ver}", "Mode": ("APPLY" if a.apply else "dry run") + (", PREVIEW" if a.preview else "")}
    text = render("Compliance Run", meta, findings) + chr(10) + chr(10).join(lines)
    if posts:
        text += chr(10) + chr(10) + "What the messages say:" + chr(10) + (chr(10) + chr(10)).join(teams_sender.readable(p) for p in posts)
    text += (chr(10) + chr(10) + "Dry run: nothing was posted. Add --apply to post." + chr(10)) if not a.apply else chr(10)
    rp, ap = _save("run", a.team, (rules, ver, src), {"jobs": wanted, "apply": a.apply, "preview": a.preview, "posts": lines}, findings, text)
    print(text, f"{chr(10)}Report: {rp}{chr(10)}Audit:  {ap}")
    if any(f.severity == "fail" for f in findings):
        raise SystemExit(1)


def run_dismiss(a) -> None:
    """Dismiss (or restore, or list) a reminder such as retro_pending:5. A local record only: nothing is posted, sent or written to Jira or Confluence."""
    rules, ver, src = team_rules(a.team, False)
    today = datetime.now().date()
    state = dismiss.load()
    findings: list = []
    if a.list:
        lines = [f"{k}: dismissed {v.get('date', '?')}" + (f" ({v['reason']})" if v.get("reason") else "") for k, v in sorted((state.get("items") or {}).items())] or ["No reminder is dismissed."]
    elif not a.key:
        raise SystemExit("Give the reminder key with --key (for example retro_pending:5), or use --list.")
    elif a.undo:
        lines = [f"[restored] {a.key}" if dismiss.remove(state, a.key) else f"[not dismissed] {a.key} was not on the list"]
        dismiss.save(state)
    else:
        dismiss.add(state, a.key, today, a.reason or "")
        dismiss.save(state)
        lines = [f"[dismissed] {a.key}: it will not be posted again. Undo with: python -m agent.cli dismiss --team {a.team} --key {a.key} --undo"]
    meta = {"Team": a.team, "Day": today.isoformat(), "Rules": f"{src} @ {ver}"}
    text = render("Dismissed Reminders", meta, findings) + chr(10) + chr(10).join(lines) + chr(10)
    rp, ap = _save("dismiss", a.team, (rules, ver, src), {"key": a.key, "undo": a.undo, "list": a.list}, findings, text)
    print(text, f"{chr(10)}Report: {rp}{chr(10)}Audit:  {ap}")


def run_heartbeat(a) -> None:
    """Check that a real run was recorded today and alert the Escalation channel if not. Dry run unless --apply."""
    rules, ver, src = team_rules(a.team, getattr(a, "apply", False) or getattr(a, "send", False))
    today = date.fromisoformat(a.date) if a.date else datetime.now().date()
    sched = rules.get("schedule") or {}
    status, detail = heartbeat.check(heartbeat.load(), today, sched.get("working_days") or teams_sender.DAYS[:5])
    findings: list = []
    lines = [f"[{status}] {detail}"]
    if status == "missing":
        channel = (sched.get("heartbeat") or {}).get("channel", "escalation")
        try:
            post = teams_sender.notice_post(rules, channel, "heartbeat", "Compliance helper: no run today",
                                            f"{today.isoformat()}: {detail}. Nothing was checked or reported today: do not read the silence as compliant. "
                                            "Check that the computer is on, the scheduled task ran, and the tokens are valid (python -m agent.doctor).")
            lines.append(f"[{'sent' if a.apply else 'planned'}] alert to the {channel} channel")
            if a.apply:
                teams_sender.send_posts([post], rules, {}, today)
        except teams_sender.SenderError as e:
            findings.append(checks.Finding("heartbeat", "fail", None, str(e), "Check TEAMS_WEBHOOK_ESCALATION and the channel in the rules"))
    meta = {"Team": a.team, "Day": today.isoformat(), "Rules": f"{src} @ {ver}", "Mode": "APPLY" if a.apply else "dry run"}
    text = render("Run Heartbeat", meta, findings) + chr(10) + chr(10).join(lines) + chr(10)
    rp, ap = _save("heartbeat", a.team, (rules, ver, src), {"status": status, "apply": a.apply}, findings, text)
    print(text, f"{chr(10)}Report: {rp}{chr(10)}Audit:  {ap}")
    if findings or (status == "missing" and not a.apply):
        raise SystemExit(1 if findings else 0)


def main() -> None:
    env.load_env()   # values from the local .env file; real environment variables win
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
    cp = sub.add_parser("confluence-publish", help="publish a bundle of pages and attachments to an allowed Confluence space")
    cp.add_argument("--team", required=True)
    cp.add_argument("--bundle", required=True, help="folder made by agent/confluence_pages.py")
    cp.add_argument("--space", help="space key; default confluence_writes.space")
    cp.add_argument("--create-space", action="store_true", help="create the space first, as a private space")
    cp.add_argument("--refresh", action="store_true", help="update pages and attachments that already exist (only titles on confluence_writes.refresh_pages)")
    cp.add_argument("--apply", action="store_true", help="really write (default: dry run)")
    ts = sub.add_parser("teams-send", help="post due messages to the Teams channels (dry run unless --apply)")
    ts.add_argument("--team", required=True)
    ts.add_argument("--items", required=True, help="JSON list of items: job, key, title, columns, row, text, download_url")
    ts.add_argument("--date", help="treat this day as today (YYYY-MM-DD), for checking a schedule")
    ts.add_argument("--show-card", action="store_true", help="print the card JSON of each planned post")
    ts.add_argument("--apply", action="store_true", help="really post (default: dry run)")
    tt = sub.add_parser("teams-status", help="for every skill and channel: have messages been posted?")
    tt.add_argument("--team", required=True)
    tc = sub.add_parser("teams-test", help="post a harmless test card to each channel (dry run unless --apply)")
    tc.add_argument("--team", required=True)
    tc.add_argument("--channel", help="only this channel key: daily, weekly, release or escalation")
    tc.add_argument("--apply", action="store_true", help="really post (default: dry run)")
    tc.add_argument("--shape", action="store_true", help="show the safe shape of each channel's address, including the start of its workflow id")
    rn = sub.add_parser("run", help="read live Jira, build each skill's real messages and post them (dry run unless --apply)")
    rn.add_argument("--team", required=True)
    rn.add_argument("--board", type=int, required=True)
    rn.add_argument("--project", required=True, help="Jira project key")
    rn.add_argument("--jobs", help="comma list; default: every built job")
    rn.add_argument("--date", help="treat this day as today (YYYY-MM-DD)")
    rn.add_argument("--key", help="limit the story review to one issue (testing one story at a time)")
    rn.add_argument("--preview", action="store_true", help="post each skill's real content once, marked as a preview, without touching the counters")
    rn.add_argument("--apply", action="store_true", help="really post (default: dry run)")
    hb = sub.add_parser("heartbeat", help="alert the Escalation channel if no run is recorded today (dry run unless --apply)")
    hb.add_argument("--team", required=True)
    hb.add_argument("--date", help="treat this day as today (YYYY-MM-DD)")
    hb.add_argument("--apply", action="store_true", help="really post the alert (default: dry run)")
    dm = sub.add_parser("dismiss", help="dismiss a reminder such as retro_pending:5 so it is not posted again (a local record)")
    dm.add_argument("--team", required=True)
    dm.add_argument("--key", help="the reminder key shown in the message, for example retro_pending:5")
    dm.add_argument("--reason", help="why it is dismissed (short)")
    dm.add_argument("--undo", action="store_true", help="restore a dismissed reminder")
    dm.add_argument("--list", action="store_true", help="list the dismissed reminders")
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
    elif cmd == "heartbeat":
        run_heartbeat(a)
    elif cmd == "dismiss":
        run_dismiss(a)
    elif cmd == "run":
        run_runner(a)
    elif cmd == "teams-send":
        run_teams_send(a)
    elif cmd == "teams-status":
        run_teams_status(a)
    elif cmd == "teams-test":
        run_teams_test(a)
    elif cmd == "confluence-publish":
        run_confluence_publish(a)
    elif cmd == "frs":
        print("Use: python run.py --title '<FRS title>'  (PRD/PPD to Story graph)")
    elif cmd in NOT_BUILT:
        print(f"The '{cmd}' agent is designed (see .claude/skills/) but not built yet.")
    else:
        print("Could not route that request. Try: planning, daily, FRS, refinement, retro, metrics, report.")


if __name__ == "__main__":
    main()
