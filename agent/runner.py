"""The runner: read live Jira (and Confluence for the document summary), build each skill's message items, plan the posts and send them
(dry run unless apply). It reuses the checks in agent/checks.py and the sender in agent/teams_sender.py; nothing here decides compliance.
Built jobs: daily_scrum_updates, sprint_planning_compliance, overdue_release, weekly_summary.
Not built yet (they need a sprint-completed trigger or write steps): release_documents (the weekly summary shows the status), prd_to_story, release_plan."""
from __future__ import annotations

import os
import re
from datetime import date, datetime

from . import checks
from .confluence_pages import jira_url

SUPPORTED = ["daily_scrum_updates", "sprint_planning_compliance", "sprint_closure_watch", "overdue_release", "weekly_summary", "data_quality"]
NOT_BUILT = ["release_documents", "prd_to_story", "release_plan"]
GROUPS = [("open", "Open (not started)", "new"), ("in_progress", "In progress", "indeterminate"), ("done", "Done", "done")]

# What a rule id means to a person who reads the card.
LABELS = {
    "sprint_goal": "Sprint goal", "capacity": "Committed points above the team's capacity",
    "dor_description": "Description", "dor_acceptance_criteria": "Acceptance criteria (at least 2)", "dor_estimate": "Story points",
    "dor_fix_version": "Fix version", "dor_component": "Component", "dor_required_subtasks": "Sub-tasks (SDT, TCC, TCE)",
    "dor_assignee": "Assignee", "dor_traceability": "Epic or link to the requirement", "dor_open_question": "Open question resolved",
    "dor_time_before_sprint": "Time logged before the sprint started", "estimate_scale": "Estimate on the agreed scale",
    "story_too_large": "Story too large: split it", "dependency_outside_sprint": "A blocker is outside the sprint",
    "unassigned_started": "Started without an assignee", "in_progress_unassigned": "In progress without an assignee",
    "sprint_overdue": "Sprint still active after its end date", "sprint_length": "Sprint length", "sprint_closed_late": "Sprint completed late",
    "sprint_closed_early": "Sprint completed early",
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
        self._sprint = False
        self._issues = None
        self._velocity = False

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
            hist = [sum(i.points or 0 for i in self.jira.sprint_issues(s.id, self.rules["jira"]) if i.status_category == "done")
                    for s in self.jira.sprints(self.board, "closed")[-window:]]
            self._velocity = checks.velocity_average(hist, window)
        return self._velocity

    def planning_findings(self):
        if not self.sprint:
            return []
        return [f for f in checks.check_planning(self.sprint, self.issues, self.velocity, self.rules, self.today) if f.severity == "fail" and not f.waived]

    def sprint_findings(self):
        """Sprint timing findings: the active sprint and the last few closed ones."""
        n = (self.rules.get("sprint") or {}).get("closed_sprints_checked", 2)
        closed = self.jira.sprints(self.board, "closed")[-n:] if n else []
        return checks.check_sprints(self.sprint, closed, self.rules, self.today)

    def daily_findings(self):
        return checks.check_daily(self.sprint, self.issues, self.rules, self.now) if self.sprint else []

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
    for key, fs in by_issue.items():
        missing = "; ".join(dict.fromkeys(label(f.rule) for f in fs))
        if key:
            items.append({"job": "sprint_planning_compliance", "key": key, "title": title, "columns": ["Item", "Title", "Missing"], "widths": [2, 4, 5],
                          "row": [md_link(key), titles.get(key, "")[:55], missing], "text": text})
        else:
            items.append({"job": "sprint_planning_compliance", "key": "sprint:" + fs[0].rule, "title": title, "columns": ["Item", "Title", "Missing"], "widths": [2, 4, 5],
                          "row": ["Sprint", ctx.sprint.name, missing], "text": text})
    items.sort(key=lambda i: 0 if i["key"].startswith("sprint:") else 1)   # the sprint-level row first
    return items


def build_items(job: str, ctx: Context) -> list[dict]:
    jobs = ctx.rules["schedule"]["jobs"]
    if job == "overdue_release":
        url = (jobs[job].get("download") or {}).get("page_url", "")
        return [{"job": job, "key": v.name, "title": "Overdue releases", "columns": ["Version", "Due date", "Days late", "Severity"],
                 "row": [v.name, v.release_date.isoformat(), (ctx.today - v.release_date).days, f.severity], "download_url": url} for v, f in ctx.overdue()]
    if job == "sprint_planning_compliance":
        return planning_items(ctx)
    if job == "daily_scrum_updates":
        if not ctx.sprint:
            return []
        s = ctx.sprint
        rows = []
        for _, name, cat in GROUPS:
            grp = [i for i in ctx.issues if i.status_category == cat]
            rows.append([name, len(grp), _keys(grp)])
        found = ctx.daily_findings()
        cap = ctx.rules["daily"]["max_items_reported"]
        lines = [f"Sprint ends {s.end.date().isoformat()}" + (f" ({(ctx.today - s.end.date()).days} days ago)" if s.end.date() < ctx.today else "") if s.end else "Sprint has no end date"]
        lines += [f"{f.severity}: " + (f"{f.issue_key}: " if f.issue_key else "") + team_level(f.evidence) for f in found[:cap]]
        if len(found) > cap:
            lines.append(f"{len(found) - cap} more findings not shown.")
        return [{"job": job, "key": f"{s.id}:{ctx.today.isoformat()}", "title": f"Daily Scrum Updates: {s.name}", "columns": ["Group", "Items", "Keys"],
                 "row": None, "text": "\n\n".join(lines), "rows_table": rows, "widths": [2, 1, 5]}]
    if job == "weekly_summary":
        year, week, _ = ctx.today.isocalendar()
        rows = [["Sprint planning", len(ctx.planning_findings()), (ctx.sprint.name + ": failed readiness checks") if ctx.sprint else "no active sprint"],
                ["Daily health", len(ctx.daily_findings()), "stale, blocked, WIP, burndown"],
                ["Overdue releases", len(ctx.overdue()), "past the release date and not released"]]
        docs = ctx.docs_status()
        if docs is None:
            rows.append(["Release documents", "?", "could not be read today"])
        for d in docs or []:
            rows.append([f"Documents {d.version}", len(d.missing), f"all {len(d.results)} present" if not d.missing else f"missing: {_names(d.missing)}"])
        return [{"job": job, "key": f"{year}-W{week:02d}", "title": "Weekly compliance summary", "columns": ["Area", "Open", "Detail"], "row": None,
                 "text": "Open = items that need attention. For releases, Open is the number of required documents missing.", "rows_table": rows, "widths": [2, 1, 5]}]
    if job == "sprint_closure_watch":
        return [{"job": job, "key": f"{f.issue_key}:{f.rule}", "title": "Sprint closure watch", "columns": ["Check", "What we found", "What to do"], "widths": [2, 6, 4],
                 "row": [label(f.rule), f.evidence, f.suggestion], "text": "Sprint timing against the agreed rules."}
                for f in ctx.sprint_findings() if not f.waived and f.severity in ("fail", "warn")]
    if job == "data_quality":
        if not ctx.sprint:
            return []
        rows = sorted(checks.data_quality(ctx.issues, ctx.rules), key=lambda r: (r[1] / r[2]) if r[2] else 1)
        year, week, _ = ctx.today.isocalendar()
        table = [[name, f"{have} of {total}", f"{round(100 * have / total)}%" if total else "n/a"] for name, have, total in rows]
        return [{"job": job, "key": f"{year}-W{week:02d}", "title": f"Data quality: {ctx.sprint.name}", "columns": ["Field", "Filled", "Share"], "row": None,
                 "text": "How complete the sprint's items are, field by field. Each gap here is a Definition of Ready check that fails. Lowest first.",
                 "rows_table": table, "widths": [5, 2, 1]}]
    raise ValueError(f"Job '{job}' is not built in the runner")
