"""The runner: read live Jira (and Confluence for the document summary), build each skill's message items, plan the posts and send them
(dry run unless apply). It reuses the checks in agent/checks.py and the sender in agent/teams_sender.py; nothing here decides compliance.
Built jobs: daily_scrum_updates, sprint_planning_compliance, overdue_release, weekly_summary.
Not built yet (they need a sprint-completed trigger or write steps): release_documents (the weekly summary shows the status), prd_to_story, release_plan."""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta

from . import checks
from .confluence_pages import jira_releases_url, jira_search_url, jira_url, jira_version_url

SUPPORTED = ["hygiene_watch", "sla_breach_watch", "closed_ticket_open_link", "estimate_review", "retro_pending", "mom_action_tracker", "sprint_start_summary", "worklog_vs_capacity", "sprint_metrics", "daily_scrum_updates", "sprint_planning_compliance", "sprint_closure_watch", "overdue_release", "release_documents", "release_plan", "weekly_summary", "data_quality"]
NOT_BUILT = ["prd_to_story"]
GROUPS = [("open", "Open (not started)", "new"), ("in_progress", "In progress", "indeterminate"), ("done", "Done", "done")]

# What a rule id means to a person who reads the card.
NOT_MENTIONED = "Not mentioned"

LABELS = {
    "sprint_goal": "Sprint goal", "capacity": "Committed points above the team's capacity",
    "dor_description": "Description", "dor_acceptance_criteria": "Acceptance criteria (at least 2)", "dor_estimate": "Story points",
    "dor_fix_version": "Fix version", "dor_component": "Component", "dor_required_subtasks": "Sub-tasks (SDT, TCC, TCE)",
    "dor_assignee": "Assignee", "dor_traceability": "Epic or link to the requirement", "dor_open_question": "Open question resolved",
    "dor_time_before_sprint": "Time logged before the sprint started", "estimate_scale": "Estimate on the agreed scale",
    "story_too_large": "Story too large: split it", "dependency_outside_sprint": "A blocker is outside the sprint",
    "unassigned_started": "Started without an assignee", "in_progress_unassigned": "In progress without an assignee",
    "sprint_overdue": "Sprint still active after its end date", "sprint_length": "Sprint length", "sprint_closed_late": "Sprint completed late",
    "sprint_closed_early": "Sprint completed early", "duplicate_title": "Duplicate title", "patch_before_base": "Patch dated before its base release",
    "subtask_unassigned": "Sub-task without an assignee", "subtask_done_without_time": "Sub-task done without time logged",
    "open_defect_at_sprint_end": "Open defect at sprint end", "scope_added_after_start": "Added after the sprint started", "added_after_start_counts": "Added after the sprint started (counts)",
    "carried_over_too_long": "Carried over too many sprints", "invest_independent": "Independent", "invest_estimable": "Estimable", "invest_small": "Small", "invest_testable": "Testable",
    "sla_breached": "SLA elapsed", "sla_at_risk": "SLA nearly out of time", "closed_with_open_link": "Closed with the linked ticket still open",
    "worklog_under_capacity": "Time logged under capacity", "worklog_over_capacity": "Time logged over capacity",
    "worklog_within_capacity": "Time logged within capacity", "worklog_capacity_unset": "Capacity not set", 
}


def label(rule: str) -> str:
    return LABELS.get(rule, rule.replace("_", " ").capitalize())


def safe_error(e: Exception, limit: int = 160) -> str:
    """An error as text that is safe to put in a report: web addresses and signature or token values are removed."""
    text = re.sub(r"https?://\S+", "<address>", f"{type(e).__name__}: {e}")
    text = re.sub(r"(?i)(sig|token|key|secret|password)=\S+", r"\1=<removed>", text)
    return " ".join(text.split())[:limit]


def team_level(text: str) -> str:
    """Remove a person's name from a finding: the project reports teams, never individuals."""
    return re.sub(r"^.*? has (\d+ items)", r"Someone has \1", text)


def md_link(key: str) -> str:
    """The key as a Markdown link to the issue (Teams renders it), or plain text when no https Jira address is configured."""
    url = jira_url(os.environ.get("JIRA_BASE_URL", ""), key)
    return f"[{key}]({url})" if url else key


def jira_base() -> str:
    return os.environ.get("JIRA_BASE_URL", "")


def keys_cell(keys: list[str], limit: int = 6) -> str:
    """Issue keys as Jira links, at most `limit`, then how many more."""
    keys = list(dict.fromkeys(keys))
    cell = ", ".join(md_link(k) for k in keys[:limit])
    return cell + (f" +{len(keys) - limit} more" if len(keys) > limit else "")


def jira_action(keys: list[str], what: str = "items") -> list[dict]:
    """A button that opens one Jira search with exactly these issues. Nothing when no Jira address is set."""
    keys = list(dict.fromkeys(keys))
    url = jira_search_url(jira_base(), keys)
    noun = what.replace("items", "item", 1).replace("stories", "story", 1) if len(keys) == 1 else what
    return [{"title": f"Open the {len(keys)} {noun} in Jira", "url": url}] if url else []


def releases_action(project: str) -> list[dict]:
    url = jira_releases_url(jira_base(), project)
    return [{"title": "Open the releases page in Jira", "url": url}] if url else []


def version_link(project: str, v) -> str:
    url = jira_version_url(jira_base(), project, v.id)
    return f"[{v.name}]({url})" if url else v.name


def index_url(rules: dict) -> str:
    """The document index in Confluence, for a button: only when the Confluence address and the index settings are set."""
    cfg = rules["release_documents"]
    base = os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/")
    if not (base.startswith("https://") and cfg.get("index_space") and cfg.get("index_root_id")):
        return ""
    kind = "folder" if cfg.get("index_root_type", "folder") == "folder" else "pages"
    return f"{base}/spaces/{cfg['index_space']}/{kind}/{cfg['index_root_id']}"


def load_doc_pages(rules: dict) -> list:
    """All descendants of the document index in Confluence (read only)."""
    from . import confluence, release_docs
    cfg = rules["release_documents"]
    if not cfg.get("index_root_id"):
        raise ValueError("release_documents.index_root_id is not set")
    raw = confluence.descendants(cfg["index_root_id"], cfg.get("index_root_type", "folder"))
    return [release_docs.DocPage(str(r["id"]), r.get("title", ""), r.get("type", "page"), str(r["parentId"]) if r.get("parentId") else None,
                                 int(r.get("depth", 1))) for r in raw]


class Context:
    """Live data, read once and shared by the jobs. `doc_pages` is a function returning the index pages (replaceable in tests)."""
    def __init__(self, jira, rules: dict, board: int, project: str, today: date, now: datetime, doc_pages=None):
        self.jira, self.rules, self.board, self.project, self.today, self.now = jira, rules, board, project, today, now
        self.doc_pages = doc_pages or (lambda: load_doc_pages(rules))
        self.problems: list[str] = []      # parts of a message that could not be read: reported and alerted, never silent
        self.state: dict = {}              # the post counters, so a job knows which items already started their ladder
        self.preview = False
        self.plan_info = None              # set by the release_plan job: the plan the page is built from
        self.only_key = None               # limit a story review to one issue (testing one story at a time)
        self.notes: list[str] = []         # facts that belong in the dry-run report but not in the card
        self.team = ""                    # the team name, for the dismiss command shown in a reminder
        self.dismissed = None              # the dismissed reminders (replaceable in tests)
        self.mom_source = None             # a function returning the meeting pages (replaceable in tests)
        self.user_name = None              # a function from an account id to a display name (replaceable in tests)
        self._sd = {}                      # service desk tickets already read, by open or closed
        self._sprint = False
        self._issues = None
        self._velocity = False

    def service_desk(self, closed: bool) -> list:
        """The service desk tickets (open, or closed within the look-back window), read once. --key limits the search to one ticket. Read only."""
        from . import service_desk
        if closed not in self._sd:
            cfg = service_desk.config(self.rules)
            raw = self.jira.search(service_desk.jql(cfg, closed, self.today, self.only_key), service_desk.fields(cfg))
            self._sd[closed] = [service_desk.parse_ticket(r, cfg) for r in raw]
            if closed:      # the development tickets' resolution is not in the link object: one more read-only search
                service_desk.resolve_links(lambda q, f, n: self.jira.search(q, f, n), self._sd[closed], cfg)
        return self._sd[closed]

    @property
    def sprint(self):
        if self._sprint is False:
            cands = self.jira.sprints(self.board, "active")
            self._sprint = cands[0] if cands else None
        return self._sprint

    @property
    def issues(self):
        if self._issues is None:
            self._issues = self.jira.sprint_issues(self.sprint.id, self.rules["jira"]) if self.sprint else []
        return self._issues

    @property
    def velocity(self):
        if self._velocity is False:
            window = self.rules["velocity"]["window_sprints"]
            closed = self.jira.sprints(self.board, "closed")[-window:]
            hist = checks.velocity_history([self.closed_issues(s) for s in closed])
            self._velocity = checks.velocity_average(hist, window)
        return self._velocity

    def closed_issues(self, sprint):
        """The items of a closed sprint, read once and shared by the velocity and the carry-over check."""
        cache = self.__dict__.setdefault("_closed_cache", {})
        if sprint.id not in cache:
            cache[sprint.id] = self.jira.sprint_issues(sprint.id, self.rules["jira"])
        return cache[sprint.id]

    def carry_findings(self):
        """Items kept in the sprint for too many sprints in a row. A closed sprint that cannot be read is reported in `problems`, never hidden."""
        limit = (self.rules.get("sprint") or {}).get("max_carry_count")
        if not limit or not self.sprint:
            return []
        try:
            closed = self.jira.sprints(self.board, "closed")[-limit:]
            previous = [self.closed_issues(s) for s in reversed(closed)]
        except Exception as e:  # noqa: BLE001
            self.problems.append("carry-over: " + safe_error(e))
            return []
        return checks.check_carry_over(self.sprint, self.issues, previous, self.rules, self.today)

    def planning_findings(self):
        if not self.sprint:
            return []
        return [f for f in checks.check_planning(self.sprint, self.issues, self.velocity, self.rules, self.today) if f.severity == "fail" and not f.waived]

    def recent_completed_sprint(self, window_days: int):
        """The most recently completed sprint if it was completed within `window_days` of today, else None."""
        done = [s for s in self.jira.sprints(self.board, "closed")[-3:] if s.complete]
        latest = max(done, key=lambda s: s.complete, default=None)
        return latest if latest and 0 <= (self.today - latest.complete.date()).days <= window_days else None

    def sprint_findings(self):
        """Sprint timing findings: the active sprint and the last few closed ones."""
        n = (self.rules.get("sprint") or {}).get("closed_sprints_checked", 2)
        closed = self.jira.sprints(self.board, "closed")[-n:] if n else []
        return checks.check_sprints(self.sprint, closed, self.rules, self.today)

    def daily_findings(self):
        if not self.sprint:
            return []
        return (checks.check_daily(self.sprint, self.issues, self.rules, self.now) + checks.check_subtasks(self.issues, self.rules, self.today)
                + checks.check_open_defects(self.sprint, self.issues, self.rules, self.today)
                + checks.check_scope_added(self.sprint, self.issues, self.rules, self.today) + self.carry_findings())

    def versions(self):
        if getattr(self, "_versions", None) is None:
            self._versions = self.jira.versions(self.project)
        return self._versions

    def hygiene_findings(self):
        """Duplicate titles across the sprint and the open backlog, and patch versions dated before their base release."""
        out = []
        if (self.rules.get("sprint") or {}).get("duplicate_titles"):
            limit = (self.rules["sprint"]).get("duplicate_titles_limit", 200)
            jql = "statusCategory != Done AND issuetype in (Story, Task)"
            seen, issues = set(), []
            for i in list(self.issues if self.sprint else []) + list(self.jira.backlog_issues(self.board, self.rules["jira"], jql, limit)):
                if i.key not in seen:
                    seen.add(i.key)
                    issues.append(i)
            out += checks.check_duplicate_titles(issues, self.rules, self.today)
        out += checks.check_version_dates(self.versions(), self.rules, self.today)
        return [f for f in out if not f.waived]

    def overdue(self):
        versions = self.jira.versions(self.project)
        by = {f"{self.project}:{v.name}": v for v in versions}
        return [(by[f.issue_key], f) for f in checks.check_releases(versions, self.rules, self.today) if not f.waived and f.issue_key in by]

    def docs_status(self, latest: int = 3):
        """The document status of the latest released base versions, from the Confluence index.
        Returns None when the index could not be read: that is recorded in `problems`, never hidden."""
        from . import release_docs
        cfg = self.rules["release_documents"]
        pat = re.compile(cfg["release_name_pattern"]) if cfg.get("release_name_pattern") else None
        versions = sorted((v for v in self.jira.versions(self.project) if v.released and not v.archived and v.release_date and (pat is None or pat.search(v.name))),
                          key=lambda v: v.release_date, reverse=True)[:latest]
        if not versions:
            return []
        try:
            pages = self.doc_pages()
        except Exception as e:  # noqa: BLE001
            self.problems.append("release documents: " + safe_error(e))
            return None
        return [release_docs.check_release_docs(v, pages, self.rules, self.today) for v in versions]


def _keys(items, limit=8) -> str:
    keys = [i.key for i in items]
    return ", ".join(keys[:limit]) + (f" +{len(keys) - limit} more" if len(keys) > limit else "")


def _names(results, limit=3) -> str:
    names = [r.name for r in results]
    return ", ".join(names[:limit]) + (f" +{len(names) - limit} more" if len(names) > limit else "")


def planning_items(ctx: Context) -> list[dict]:
    """One row per story that fails the Definition of Ready, listing everything that is missing, in plain words."""
    if not ctx.sprint:
        return []
    found = ctx.planning_findings()
    titles = {i.key: i.summary for i in ctx.issues}
    by_issue: dict[str, list] = {}
    for f in found:
        by_issue.setdefault(f.issue_key or "", []).append(f)
    stories = len([k for k in by_issue if k])
    title = f"Sprint planning: {ctx.sprint.name}"
    text = (f"{len(ctx.issues)} items in the sprint; {stories} need attention before the sprint can be called ready. "
            "Each row lists what is still missing.") if by_issue else ""
    items = []
    button = jira_action([k for k in by_issue if k], "items failing readiness")
    for key, fs in by_issue.items():
        missing = "; ".join(dict.fromkeys(label(f.rule) for f in fs))
        if key:
            items.append({"job": "sprint_planning_compliance", "key": key, "title": title, "columns": ["Item", "Title", "Missing"], "widths": [2, 4, 5],
                          "row": [md_link(key), titles.get(key, "")[:55], missing], "text": text, "actions": button})
        else:
            items.append({"job": "sprint_planning_compliance", "key": "sprint:" + fs[0].rule, "title": title, "columns": ["Item", "Title", "Missing"], "widths": [2, 4, 5],
                          "row": ["Sprint", ctx.sprint.name, missing], "text": text, "actions": button})
    items.sort(key=lambda i: 0 if i["key"].startswith("sprint:") else 1)   # the sprint-level row first
    return items


def start_summary_items(ctx: Context) -> list[dict]:
    """One message when a sprint starts: how many items fail each readiness check, with the keys. Rule: planning.summary_on_start (enabled, only_failures).
    It is built on the day the sprint starts (or within trigger_window_days, in case a run was missed) and posted once per sprint."""
    cfg = (ctx.rules.get("planning") or {}).get("summary_on_start") or {}
    s = ctx.sprint
    if not cfg.get("enabled") or not s or not s.start:
        return []
    window = (ctx.rules["schedule"]["jobs"].get("sprint_start_summary") or {}).get("trigger_window_days", 1)
    if not (ctx.preview or 0 <= (ctx.today - s.start.date()).days <= window):
        return []
    found = [f for f in checks.check_planning(s, ctx.issues, ctx.velocity, ctx.rules, ctx.today)
             if not f.waived and (f.severity == "fail" or (not cfg.get("only_failures", True) and f.severity == "warn"))]
    if not found:
        return []
    by_rule: dict[str, list] = {}
    for f in found:
        by_rule.setdefault(f.rule, []).append(f)
    rows = [[label(rule), len(fs), keys_cell(sorted({f.issue_key for f in fs if f.issue_key}), 6) or "the sprint as a whole"] for rule, fs in
            sorted(by_rule.items(), key=lambda kv: -len(kv[1]))]
    every = sorted({f.issue_key for f in found if f.issue_key})
    return [{"job": "sprint_start_summary", "key": f"{s.id}:start", "title": f"Sprint started: {s.name}", "columns": ["Check", "Items", "Keys"], "row": None,
             "text": f"{len(ctx.issues)} items in the sprint; {len(every)} fail at least one readiness check. Each row is one check, with the items that fail it.",
             "rows_table": rows, "widths": [4, 1, 6], "actions": jira_action(every, "items failing readiness")}]


def worklog_items(ctx: Context) -> list[dict]:
    """One message per completed sprint: the hours logged against the team's capacity. Rule: planning.worklog_vs_capacity. Built when a sprint has been
    completed within trigger_window_days (a preview takes the latest closed sprint), and posted once per sprint. A team total: nobody is named."""
    if not (ctx.rules.get("planning") or {}).get("worklog_vs_capacity"):
        return []
    window = (ctx.rules["schedule"]["jobs"].get("worklog_vs_capacity") or {}).get("trigger_window_days", 7)
    s = ctx.recent_completed_sprint(window)
    if s is None and ctx.preview:
        done = [x for x in ctx.jira.sprints(ctx.board, "closed")[-3:] if x.complete]
        s = max(done, key=lambda x: x.complete, default=None)
    if s is None:
        return []
    issues = ctx.closed_issues(s)
    found = [f for f in checks.check_worklog_capacity(s, issues, ctx.rules, ctx.today) if not f.waived]
    if not found:
        return []
    f = found[0]
    hours = checks.time_spent_hours(issues)
    cap = ctx.rules["planning"]["worklog_vs_capacity"].get("capacity_hours")
    rows = [["Time spent on the sprint's items", f"{hours:.0f} h"], ["Agreed capacity", f"{cap:g} h" if cap else "not set"], ["Result", label(f.rule)]]
    by_epic = checks.time_by_epic(issues)
    tables = [{"heading": "Time spent by epic", "columns": ["Epic", "Hours"], "widths": [3, 1],
               "rows": [[md_link(e) if e else "No epic", f"{h:.0f} h"] for e, h in by_epic[:8]] + ([["Other epics", f"{sum(h for _, h in by_epic[8:]):.0f} h"]] if len(by_epic) > 8 else [])}] if by_epic else []
    return [{"job": "worklog_vs_capacity", "key": f"{s.id}:worklog", "title": f"Time logged against capacity: {s.name}", "columns": ["What", "Value"], "row": None,
             "text": f.evidence + (". " + f.suggestion if f.suggestion else "") + ". Time on sub-tasks is counted once, under its story. Team total only.",
             "rows_table": rows, "widths": [4, 2], "tables": tables}]


def metrics_items(ctx: Context) -> list[dict]:
    """One scorecard per completed sprint: the numbers for that sprint and the sprints before it, with a trend. Rules: metrics.*. Built when a sprint has been
    completed within trigger_window_days (a preview takes the latest closed sprint) and posted once per sprint. Numbers only: no verdict unless the team set a limit."""
    from . import metrics
    cfg = ctx.rules.get("metrics")
    if not cfg:
        return []
    jcfg = ctx.rules["schedule"]["jobs"].get("sprint_metrics") or {}
    s = ctx.recent_completed_sprint(jcfg.get("trigger_window_days", 7))
    closed = [x for x in ctx.jira.sprints(ctx.board, "closed") if x.complete]
    if s is None and ctx.preview:
        s = max(closed, key=lambda x: x.complete, default=None)
    if s is None:
        return []
    upto = [x for x in closed if x.complete <= s.complete][-max(cfg.get("trend_sprints", 3), 1):]
    history = []
    for x in upto:
        try:
            history.append((x, metrics.sprint_metrics(x, ctx.closed_issues(x), ctx.rules, ctx.today)))
        except Exception as e:  # noqa: BLE001
            ctx.problems.append(f"sprint metrics ({x.name}): " + safe_error(e))
    if not history or history[-1][0].id != s.id:
        return []
    last = history[-1][1]
    columns = ["Metric", *[x.end.strftime("%d %b") if x.end else m["end"].strftime("%d %b") for x, m in history], "Trend"]
    lines = [f"Sprint '{s.name}' (completed {last['end'].isoformat()}): {last['completed_points']:g} of {last['committed_points'] + last['added_points']:g} points completed. "
             "Columns are sprint end dates; the trend compares the last two."]
    limit = cfg.get("carry_over_max_pct")
    if limit and last["carry_pct"] is not None and last["carry_pct"] > limit:
        lines.append(f"Carry-over is {last['carry_pct']}% against the agreed limit of {limit}%.")
    aging = metrics.aging_items(ctx.issues, ctx.rules, ctx.today) if ctx.sprint else []
    if aging:
        lines.append(f"{len(aging)} item(s) in the current sprint are older than {cfg['aging_days']} days and not done.")
    if last["without_estimate"]:
        lines.append(f"Data gap: {last['without_estimate']} item(s) had no estimate and count as 0 points.")
    lines.append("Removal from a sprint is not measured. Velocity is for planning, not for comparing teams. Team level only.")
    return [{"job": "sprint_metrics", "key": f"{s.id}:metrics", "title": f"Sprint metrics: {s.name}", "columns": columns, "row": None, "text": " ".join(lines),
             "rows_table": metrics.trend_rows([m for _, m in history], ctx.rules), "widths": [4] + [1] * (len(columns) - 1),
             "actions": jira_action(aging, "ageing items") if aging else []}]


def mom_items(ctx: Context) -> list[dict]:
    """One weekly reminder with the open action items of the minutes of meeting (refinement, show and tell, retro). Rules: mom_tracker.*. The owner and the due
    date are shown when the notes mention them and as 'Not mentioned' otherwise. Items are listed as written in the notes; nobody is counted or ranked."""
    from . import confluence, mom_tracker
    cfg = ctx.rules.get("mom_tracker") or {}
    if not cfg.get("root_id"):
        if cfg:
            ctx.problems.append("MOM action items: mom_tracker.root_id is not set")
        return []
    try:
        pages = (ctx.mom_source or (lambda: mom_tracker.load_pages(cfg, ctx.today, ctx.preview)))()
    except Exception as e:  # noqa: BLE001
        ctx.problems.append("MOM action items: " + safe_error(e))
        return []
    rows = mom_tracker.rows_for(pages, ctx.today, cfg, ctx.user_name or confluence.user_display_name, ctx.preview)
    if not rows:
        return []
    cap = cfg.get("max_rows_per_category", 8)
    names = list(dict.fromkeys(r["category"] for r in rows))
    base = os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/")

    def meeting(r):
        title = re.sub(r"[\[\]]", "", r["meeting"])[:40]
        return f"[{title}]({base}/pages/viewpage.action?pageId={r['meeting_id']})" if base.startswith("https://") else title

    summary, tables = [], []
    for cat in names:
        mine = [r for r in rows if r["category"] == cat]
        summary.append([cat, len(mine), sum(1 for r in mine if r["overdue"])])
        shown = [[r["text"][:90], meeting(r), r["owner"], (r["due"].isoformat() + (" (overdue)" if r["overdue"] else "")) if r["due"] else NOT_MENTIONED] for r in mine[:cap]]
        if len(mine) > cap:
            shown.append([f"+{len(mine) - cap} more in the notes", "", "", ""])
        tables.append({"heading": cat, "columns": ["Action", "Meeting", "Owner", "Due"], "rows": shown, "widths": [6, 3, 2, 2]})
    year, week, _ = ctx.today.isocalendar()
    root = cfg["root_id"]
    url = f"{base}/pages/viewpage.action?pageId={root}" if base.startswith("https://") and cfg.get("root_type", "page") == "page" else ""
    plain = sum(1 for r in rows if r["kind"] == "list")
    text = (f"{len(rows)} open action item(s) from the minutes of meeting, {sum(1 for r in rows if r['overdue'])} overdue. Owner and due date are shown when the notes "
            f"mention them, otherwise '{NOT_MENTIONED}'." + (f" {plain} item(s) are plain bullets with no tick box: they stay listed until the meeting is {cfg.get('lookback_days', 90)} days old." if plain else "")
            + " Tick the task in Confluence when it is done.")
    return [{"job": "mom_action_tracker", "key": f"{year}-W{week:02d}", "title": "MOM action items", "columns": ["Meeting type", "Open", "Overdue"], "row": None, "text": text,
             "rows_table": summary, "widths": [4, 1, 1], "tables": tables, "actions": [{"title": "Open the minutes of meeting", "url": url}] if url else []}]


def retro_items(ctx: Context) -> list[dict]:
    """'Retro is pending': a sprint was completed within retro.overdue_days_after_sprint_end days (8) and the minutes of meeting hold no retro page for it. Posted
    daily to the Daily channel until a retro page appears or the coach dismisses the reminder (python -m agent.cli dismiss). A retro page is a page in the Retro
    folder of the minutes whose meeting date is from retro.search_from_days_before_end days (3) before the sprint's end to the deadline. Nothing is guessed:
    if the minutes cannot be read, that is reported as a problem and no reminder is sent."""
    from . import dismiss, mom_tracker
    rcfg, mcfg = ctx.rules.get("retro") or {}, ctx.rules.get("mom_tracker") or {}
    if not rcfg.get("evidence_required"):
        return []
    deadline = rcfg.get("overdue_days_after_sprint_end") or 8
    before = rcfg.get("search_from_days_before_end", 3)
    s = ctx.recent_completed_sprint(deadline)
    if s is None and ctx.preview:
        done = [x for x in ctx.jira.sprints(ctx.board, "closed")[-3:] if x.complete]
        s = max(done, key=lambda x: x.complete, default=None)
    if s is None or not s.end:
        return []
    key = f"retro_pending:{s.id}"
    if not ctx.preview and dismiss.is_dismissed(ctx.dismissed if ctx.dismissed is not None else dismiss.load(), key):
        return []
    if not mcfg.get("root_id"):
        ctx.problems.append("Retro pending: mom_tracker.root_id is not set, so the retro pages cannot be read")
        return []
    cat = mcfg.get("retro_category", "Retro")
    try:
        pages = (ctx.mom_source or (lambda: mom_tracker.load_pages(mcfg, ctx.today, ctx.preview, only=cat)))()
    except Exception as e:  # noqa: BLE001
        ctx.problems.append("Retro pending: " + safe_error(e))
        return []
    first, last = s.end.date() - timedelta(days=before), s.complete.date() + timedelta(days=deadline)
    retros = [(mom_tracker.meeting_date(p["html"], p["title"], p.get("when")), p) for p in pages
              if p["category"] == cat and "create-from-template" not in p["html"]]       # the folder's landing page (an 'Add Retrospective' button) is not a retro
    if any(d and first <= d <= last for d, _ in retros):
        return []
    newest = max(((d, p) for d, p in retros if d), key=lambda dp: dp[0], default=None)
    due = s.complete.date() + timedelta(days=deadline)
    seen = f"The newest retro page found is '{newest[1]['title'][:50]}' of {newest[0].isoformat()}." if newest else "No retro page was found in the minutes."
    ctx.notes.append(f"retro pending {s.name}: no retro page dated {first.isoformat()} to {last.isoformat()}. {seen} To dismiss: {dismiss.command(ctx.team, key)}")
    base = os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/")
    url = f"{base}/pages/viewpage.action?pageId={mcfg['root_id']}" if base.startswith("https://") and mcfg.get("root_type", "page") == "page" else ""
    return [{"job": "retro_pending", "key": str(s.id), "title": f"Retro is pending: {s.name}", "columns": ["Sprint", "Completed", "Retro due by", "Status"], "widths": [4, 3, 3, 3],
             "row": [f"{s.name} (id {s.id})", s.complete.date().isoformat(), "!!" + due.isoformat(), "!!Retro is pending"], "text": "",
             "actions": [{"title": "Open the minutes of meeting", "url": url}] if url else []}]


def estimate_review_items(ctx: Context) -> list[dict]:
    """Story review on the day a sprint starts: the INVEST gaps that code can find (Independent, Estimable, Small, Testable), one row per story with a gap.
    Built on the day the sprint started (or within trigger_window_days, if a run was missed); a preview, or a run limited to one story with --key, ignores
    that window. Posted once per sprint. Rules: estimate_review.*. Advisory: nothing changes in Jira. Negotiable and Valuable are not checked (they need Claude)."""
    from . import estimate_review
    s = ctx.sprint
    if not s or not s.start:
        return []
    window = (ctx.rules["schedule"]["jobs"].get("estimate_review") or {}).get("trigger_window_days", 1)
    if not (ctx.preview or ctx.only_key or 0 <= (ctx.today - s.start.date()).days <= window):
        return []
    issues = ctx.issues
    if ctx.only_key:
        issues = [i for i in issues if i.key == ctx.only_key]
        if not issues:
            ctx.problems.append(f"Story review: {ctx.only_key} is not in the active sprint '{s.name}'")
            return []
    checked = len(checks.work_items(issues, ctx.rules))
    by_story = estimate_review.gaps_by_story(estimate_review.invest_findings(issues, ctx.rules, ctx.today))
    cap = (ctx.rules.get("estimate_review") or {}).get("max_rows", 10)
    titles = {i.key: i for i in issues}
    key = f"{s.id}:invest" + (f":{ctx.only_key}" if ctx.only_key else "")
    title = f"Story review at sprint start: {s.name}"
    if not by_story:
        return [{"job": "estimate_review", "key": key, "title": title, "columns": [], "row": None, "rows_table": [],
                 "text": f"{checked} stories checked for Independent, Estimable, Small and Testable: no gaps found."}]
    rows = [[md_link(k), titles[k].summary[:45], f"{titles[k].points:g}" if titles[k].points is not None else "none",
             "!!" + ", ".join(label(f.rule) for f in fs), "; ".join(f.evidence for f in fs)] for k, fs in by_story.items() if k in titles][:cap]
    text = (f"{len(by_story)} of {checked} stories have at least one INVEST gap. Independent, Estimable, Small and Testable are checked from the data; Negotiable and "
            "Valuable are not checked. A proposal for the team to discuss: nothing changes in Jira."
            + (f" The first {cap} are listed; the button opens all of them." if len(by_story) > cap else ""))
    return [{"job": "estimate_review", "key": key, "title": title, "columns": ["Key", "Title", "Points now", "INVEST gaps", "Why"], "row": None, "text": text,
             "rows_table": rows, "widths": [2, 4, 1, 3, 6], "actions": jira_action(list(by_story), "stories with INVEST gaps")}]


def _dev_cell(links: list[dict]) -> str:
    return ", ".join(f"{md_link(l['key'])} ({l['issue_type']}, {l['status']})" for l in links) or "none"


def sla_items(ctx: Context) -> list[dict]:
    """Open service desk tickets (Incident Request, Service Request, Query) whose Jira SLA clock has breached, or is nearly out of time. One row per ticket,
    repeated daily until the ticket is closed, then escalated by the ladder in schedule.jobs.sla_breach_watch. Read only: the numbers are Jira's own SLA clock.
    A ticket dismissed with the dismiss command is left out. When nothing is breached no card is built: the run report says how many tickets were checked."""
    from . import dismiss, service_desk
    cfg = service_desk.config(ctx.rules)
    tickets = ctx.service_desk(closed=False)
    rows = service_desk.sla_rows(tickets, cfg, ctx.today)
    state = ctx.dismissed if ctx.dismissed is not None else dismiss.load()
    if not ctx.preview:
        rows = [r for r in rows if not dismiss.is_dismissed(state, f"sla_breach_watch:{r['ticket'].key}")]
    ctx.notes.append(f"SLA watch: {len(tickets)} open service desk tickets checked, {sum(1 for r in rows if r['breached'])} with a breached SLA, "
                     f"{sum(1 for r in rows if not r['breached'])} nearly out of time, {sum(1 for r in rows if r['today'])} due or elapsed today" + (f". To dismiss one: {dismiss.command(ctx.team, 'sla_breach_watch:' + rows[0]['ticket'].key)}" if rows else ""))
    cap = (ctx.rules["schedule"]["jobs"].get("sla_breach_watch") or {}).get("max_rows") or cfg["max_rows"]
    shown, items = rows[:cap], []
    text = (f"Open service desk tickets with an elapsed or nearly elapsed SLA (Jira's own SLA clock): {len(rows)}. Each row repeats daily until the ticket is closed, "
            "then goes to Escalation. An SLA due or elapsed today is highlighted in the Due column and listed first." + (f" The first {cap} are listed; the button opens all of them." if len(rows) > cap else ""))
    for r in shown:
        t = r["ticket"]
        late, risk = r["breached"], r["at_risk"]
        sla_cell = "; ".join(["!!" + service_desk.sla_evidence(s).split(":")[0] + " (elapsed)" for s in late] + [("!!" + s.name + " (due today)") if service_desk.due_today(s, ctx.today) and ctx.rules.get("service_desk", {}).get("highlight_today", True)
                                                  else s.name + " (nearly out of time)" for s in risk])
        over_cell = "; ".join([f"{service_desk.hours(-s.remaining_h if s.remaining_h is not None else None)} over the {service_desk.hours(s.goal_h)} goal" for s in late]
                              + [f"{service_desk.hours(s.remaining_h)} left" for s in risk])
        due_cell = "; ".join(service_desk.when_text(s, ctx.today) for s in late + risk)
        items.append({"job": "sla_breach_watch", "key": f"{t.key}:sla", "title": "SLA elapsed, ticket not closed",
                      "columns": ["Key", "Type", "Priority", "Status", "SLA", "Time", "Due", "Linked development ticket"], "widths": [2, 2, 1, 2, 3, 3, 2, 4],
                      "row": [md_link(t.key), t.type, t.priority or "none", t.status, sla_cell, over_cell, due_cell, _dev_cell(r["dev"])], "text": text,
                      "actions": jira_action([r["ticket"].key for r in rows], "items with an elapsed SLA")})
    return items


def closed_link_items(ctx: Context) -> list[dict]:
    """Service desk tickets closed within the look-back window while the linked development ticket (Incident Request to Bug, Service Request to Technical Task,
    Query to Technical Query) is not done. One row per ticket, weekly until the development ticket is done. Read only."""
    from . import service_desk
    cfg = service_desk.config(ctx.rules)
    rows = service_desk.closed_rows(ctx.service_desk(closed=True), cfg, ctx.today)
    ctx.notes.append(f"Closed with an open linked ticket: {len(rows)} service desk tickets closed in the last {cfg['closed_lookback_days']} days")
    cap = (ctx.rules["schedule"]["jobs"].get("closed_ticket_open_link") or {}).get("max_rows") or cfg["max_rows"]
    text = (f"Service desk tickets closed while the linked development ticket is still open: {len(rows)}. Some close correctly without it: this is a prompt to look. Each row repeats weekly until the development ticket is done."
            + (f" The first {cap} are listed; the button opens all of them." if len(rows) > cap else ""))
    return [{"job": "closed_ticket_open_link", "key": f"{r['ticket'].key}:closed_open_link", "title": "Closed with the linked ticket still open",
             "columns": ["Key", "Type", "Closed on", "Linked ticket", "Its status"], "widths": [2, 2, 2, 3, 3],
             "row": [md_link(r["ticket"].key), r["ticket"].type, f"{r['ticket'].closed:%d %b %Y}",
                     ", ".join(f"{md_link(l['key'])} ({l['issue_type']})" for l in r["open"]), "!!" + ", ".join(l["status"] for l in r["open"])],
             "text": text, "actions": jira_action([x["ticket"].key for x in rows], "items closed with an open linked ticket")} for r in rows[:cap]]


def build_items(job: str, ctx: Context) -> list[dict]:
    jobs = ctx.rules["schedule"]["jobs"]
    if job == "overdue_release":
        url = (jobs[job].get("download") or {}).get("page_url", "")
        return [{"job": job, "key": v.name, "title": "Overdue releases", "columns": ["Version", "Due date", "Days late", "Severity"],
                 "row": [version_link(ctx.project, v), v.release_date.isoformat(), (ctx.today - v.release_date).days, f.severity], "download_url": url,
                 "actions": releases_action(ctx.project)} for v, f in ctx.overdue()]
    if job == "sprint_planning_compliance":
        return planning_items(ctx)
    if job == "sprint_start_summary":
        return start_summary_items(ctx)
    if job == "worklog_vs_capacity":
        return worklog_items(ctx)
    if job == "sprint_metrics":
        return metrics_items(ctx)
    if job == "mom_action_tracker":
        return mom_items(ctx)
    if job == "retro_pending":
        return retro_items(ctx)
    if job == "estimate_review":
        return estimate_review_items(ctx)
    if job == "sla_breach_watch":
        return sla_items(ctx)
    if job == "closed_ticket_open_link":
        return closed_link_items(ctx)
    if job == "daily_scrum_updates":
        if not ctx.sprint:
            return []
        s = ctx.sprint
        rows = []
        include = (ctx.rules.get("daily", {}).get("summary") or {}).get("include")
        for gid, name, cat in GROUPS:
            if include and gid not in include:
                continue
            grp = [i for i in ctx.issues if i.status_category == cat]
            rows.append([name, len(grp), keys_cell([i.key for i in grp], 8)])
        found = ctx.daily_findings()
        cap = ctx.rules["daily"]["max_items_reported"]
        titles = {i.key: i.summary for i in ctx.issues}
        lines = [f"Sprint ends {s.end.date().isoformat()}" + (f" ({(ctx.today - s.end.date()).days} days ago)" if s.end.date() < ctx.today else "") if s.end else "Sprint has no end date"]
        lines += [f"{f.severity}: {team_level(f.evidence)}" for f in found[:cap] if not f.issue_key]      # sprint-level findings
        if len(found) > cap:
            lines.append(f"{len(found) - cap} more findings not shown.")
        attention = [[md_link(f.issue_key), titles.get(f.issue_key, "")[:50], team_level(f.evidence)] for f in found[:cap] if f.issue_key]
        tables = [{"heading": "Needs attention", "columns": ["Item", "Title", "Problem"], "rows": attention, "widths": [2, 4, 6]}] if attention else []
        return [{"job": job, "key": f"{s.id}:{ctx.today.isoformat()}", "title": f"Daily Scrum Updates: {s.name}", "columns": ["Group", "Items", "Keys"],
                 "row": None, "text": chr(10).join(lines), "rows_table": rows, "widths": [2, 1, 5], "tables": tables,
                 "actions": jira_action([f.issue_key for f in found if f.issue_key], "items needing attention")}]
    if job == "weekly_summary":
        year, week, _ = ctx.today.isocalendar()
        plan = ctx.planning_findings()
        plan_keys = sorted({f.issue_key for f in plan if f.issue_key})
        daily_keys = [f.issue_key for f in ctx.daily_findings() if f.issue_key]
        over = ctx.overdue()
        rows = [["Sprint planning", len(plan), (f"{len(plan)} failed checks on " if plan_keys else "") + (keys_cell(plan_keys, 3) if plan_keys else (ctx.sprint.name if ctx.sprint else "no active sprint"))],
                ["Daily health", len(ctx.daily_findings()), keys_cell(daily_keys, 3) or "stale, blocked, WIP, burndown"],
                ["Overdue releases", len(over), ", ".join(version_link(ctx.project, v) for v, _ in over[:3]) + (f" +{len(over) - 3} more" if len(over) > 3 else "") if over else "none"]]
        docs = ctx.docs_status()
        if docs is None:
            rows.append(["Release documents", "?", "could not be read today"])
        for d in docs or []:
            rows.append([f"Documents {d.version}", len(d.missing), f"all {len(d.results)} present" if not d.missing else f"missing: {_names(d.missing)}"])
        text = (f"Sprint: {ctx.sprint.name}. " if ctx.sprint else "") + "Open = items that need attention. For releases, Open is the number of required documents missing."
        return [{"job": job, "key": f"{year}-W{week:02d}", "title": "Weekly compliance summary", "columns": ["Area", "Open", "Detail"], "row": None,
                 "text": text, "rows_table": rows, "widths": [2, 1, 6],
                 "actions": jira_action(plan_keys, "items failing readiness") + (releases_action(ctx.project) if over else [])}]
    if job == "release_documents":
        cfg = jobs[job].get("on_sprint_complete") or {}
        docs = ctx.docs_status(cfg.get("latest_releases", 3))
        if docs is None:                       # the index could not be read: recorded in ctx.problems and alerted, never silent
            return []
        done = ctx.recent_completed_sprint(cfg.get("trigger_window_days", 14))
        url = index_url(ctx.rules)
        button = [{"title": "Open the document index", "url": url}] if url else []
        why = (f"Sprint '{done.name}' was completed on {done.complete.date().isoformat()}. " if done else "") + \
              "These released versions still lack required documents. The reminder repeats weekly, then goes to Escalation."
        items = []
        for d in docs:
            if not d.missing:
                continue
            started = f"release_documents:{d.version}" in ctx.state
            if not (ctx.preview or started or done):      # a ladder starts when a sprint completes, and then runs on its own
                continue
            watch = set(ctx.rules["release_documents"].get("warn_if_missing") or [])
            on_watch = [r.name for r in d.missing if r.name in watch]
            items.append({"job": job, "key": d.version, "title": "Release documents", "columns": ["Release", "Released", "Missing", "Which documents", "On the watch list"],
                          "widths": [2, 2, 1, 5, 3], "row": [d.version, d.release_date.isoformat(), f"{len(d.missing)} of {len(d.results)}", _names(d.missing, 4), ", ".join(on_watch) or "none"],
                          "text": why, "actions": button})
        return items
    if job == "hygiene_watch":
        found = ctx.hygiene_findings()
        by_name = {v.name: v for v in ctx.versions()}
        items = []
        for f in found:
            if f.rule == "patch_before_base":
                name = (f.issue_key or "").split(":", 1)[-1]
                cell = version_link(ctx.project, by_name[name]) if name in by_name else name
            else:
                cell = keys_cell(re.findall(r"[A-Z][A-Z0-9]+-[0-9]+", f.evidence.split(" share the title")[0]), 6)
            items.append({"job": job, "key": f"{f.issue_key}:{f.rule}", "title": "Hygiene watch", "columns": ["Check", "Items", "What we found"], "widths": [3, 4, 7],
                          "row": [label(f.rule), cell, f.evidence[:200]],
                          "text": "Things to tidy up in the backlog and the release list. Each row repeats weekly until it is fixed."})
        dup_keys = [k for f in found if f.rule == "duplicate_title" for k in re.findall(r"[A-Z][A-Z0-9]+-[0-9]+", f.evidence.split(" share the title")[0])]
        buttons = jira_action(dup_keys, "items with duplicate titles") + (releases_action(ctx.project) if any(f.rule == "patch_before_base" for f in found) else [])
        items.sort(key=lambda it: 0 if it["row"][0] == label("patch_before_base") else 1)        # the few release findings first
        cap = jobs[job].get("max_rows") or 10
        shown = items[:cap]
        note = (f"{len(items)} things to tidy up" + (f"; the first {cap} are listed and the button opens all the duplicates in Jira" if len(items) > cap else "")
                + ". Each row repeats weekly until it is fixed.")
        for it in shown:
            it["actions"] = buttons
            it["text"] = note
        return shown
    if job == "release_plan":
        from . import plan_job
        ctx.plan_info = plan_job.build_plan(ctx)
        return [plan_job.notice_item(ctx.plan_info)]
    if job == "sprint_closure_watch":
        return [{"job": job, "key": f"{f.issue_key}:{f.rule}", "title": "Sprint closure watch", "columns": ["Check", "What we found", "What to do"], "widths": [2, 6, 4],
                 "row": [label(f.rule), f.evidence, f.suggestion], "text": "Sprint timing against the agreed rules."}
                for f in ctx.sprint_findings() if not f.waived and f.severity in ("fail", "warn")]
    if job == "data_quality":
        if not ctx.sprint:
            return []
        detail = sorted(checks.data_quality_detail(ctx.issues, ctx.rules), key=lambda r: (r[1] / r[2]) if r[2] else 1)
        year, week, _ = ctx.today.isocalendar()
        table = [[name, f"{have} of {total}", f"{round(100 * have / total)}%" if total else "n/a", keys_cell(missing, 6) if missing else "none"]
                 for name, have, total, missing in detail]
        every_gap = [k for _, _, _, missing in detail for k in missing]
        return [{"job": job, "key": f"{year}-W{week:02d}", "title": f"Data quality: {ctx.sprint.name}", "columns": ["Field", "Filled", "Share", "Missing in"], "row": None,
                 "text": "How complete the sprint's items are, field by field. Each gap here is a Definition of Ready check that fails. Lowest first.",
                 "rows_table": table, "widths": [4, 1, 1, 6], "actions": jira_action(every_gap, "items with gaps")}]
    raise ValueError(f"Job '{job}' is not built in the runner")


def snapshot_bundle(rules: dict, items: list[dict], project: str, now: datetime, out_dir) -> "Path":
    """The Overdue releases page and its CSV and Excel files, from the same rows as the Teams card. Pure files, nothing is sent."""
    from html import escape
    from pathlib import Path
    from . import confluence_pages as cp
    cfg = rules["schedule"]["jobs"]["overdue_release"]["download"]
    title = cfg.get("page_title", "Overdue releases")
    columns = ["Version", "Due date", "Days late", "Severity", "Jira link"]
    rows = []
    for it in items:
        name, due, late, sev = it["row"][0], it["row"][1], it["row"][2], it["row"][3]
        plain = re.sub(r"^\[(.*?)\]\(.*\)$", r"\1", str(name))            # the card shows a Markdown link: the page and files get the plain name
        link = re.match(r"^\[.*?\]\((.*)\)$", str(name))
        rows.append([plain, due, late, sev, link.group(1) if link else ""])
    stamp = now.strftime("%d %b %Y %H:%M")
    note = (f"Updated automatically on {stamp}. Edits made here are overwritten at the next update; "
            "earlier versions stay in the page history. Past the release date and not marked released in Jira.")
    shown = [[cp.Html(f'<a href="{escape(r[4], quote=True)}">{escape(str(r[0]))}</a>') if r[4].startswith("https://") else r[0], r[1], r[2], r[3]] for r in rows]
    html = f"<h1>{escape(title)}</h1><p>{escape(note)}</p>" + (cp.table_html(columns[:4], shown) if rows else "<p>No release is overdue.</p>")
    page = {"title": title, "html": html, "parent": None, "tables": [{"name": "overdue_releases", "columns": columns, "rows": rows}]}
    return cp.build_bundle(Path(out_dir), {"key": "", "name": ""}, [page])


def refresh_overdue_snapshot(rules: dict, items: list[dict], project: str, now: datetime, apply: bool, preview: bool, out_dir, writer=None):
    """Rebuild the page behind the download button. Returns (lines to print, ok, problem). A dry run only plans it; a preview never writes.
    On any failure ok is False, so the card drops the download button instead of linking to stale data."""
    from . import confluence_writer as cw
    cfg = (rules["schedule"]["jobs"].get("overdue_release") or {}).get("download") or {}
    if not cfg.get("refresh"):
        return [], True, ""
    cwrite = rules.get("confluence_writes") or {}
    space = cwrite.get("space", "")
    title = cfg.get("page_title", "Overdue releases")
    if preview:
        return [f"Snapshot refresh skipped in a preview ('{title}' is not touched)."], True, ""
    try:
        bundle = cw.load_bundle(snapshot_bundle(rules, items, project, now, out_dir))
        if not apply:
            cw.check_allowed(space, cwrite.get("allowed_spaces") or [])
            return [a.line() for a in cw.plan(bundle, space)] + ["(dry run: the page and its files are not updated)"], True, ""
        w = writer or cw.ConfluenceWriter.from_env()
        acts = w.refresh(bundle, space, cwrite.get("allowed_spaces") or [], cwrite.get("refresh_pages") or [])
        return [a.line() for a in acts], True, ""
    except cw.PublishError as e:
        return [f"[failed] snapshot refresh: {safe_error(e)}"], False, f"download page not refreshed: {safe_error(e)}"
