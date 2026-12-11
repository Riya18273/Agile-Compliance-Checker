"""Read-only Jira Cloud client plus a normaliser into plain Issue / Sprint objects.
Env: JIRA_BASE_URL (https://yourco.atlassian.net), JIRA_EMAIL, JIRA_API_TOKEN. No write calls exist here."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime

from .retry import get_json


@dataclass
class Issue:
    key: str
    summary: str
    type: str
    status: str
    status_category: str  # new | indeterminate | done
    points: float | None
    assignee: str | None
    description: str
    ac_text: str
    updated: datetime
    status_changed: datetime
    flagged: bool
    labels: list[str]
    epic: str | None
    links: list[dict] = field(default_factory=list)  # {type, direction, key, status_category}
    fix_versions: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    time_spent_seconds: int | None = None
    worklogs: list[dict] = field(default_factory=list)  # {started, created, seconds}; Jira returns at most 20 per issue
    worklog_total: int = 0  # how many work logs the issue really has (may exceed len(worklogs))
    first_sprint_tagged_at: datetime | None = None  # first time the issue was added to any sprint, from the history
    subtask_types: list[str] = field(default_factory=list)  # issue type names of its sub-tasks, e.g. SDT, TCC, TCE
    parent: str | None = None  # the key of the parent story when this issue is a sub-task
    aggregate_time_spent_seconds: int | None = None  # Jira's own total: this issue's time plus all its sub-tasks
    first_status_change: datetime | None = None  # the first time its status changed: the start of its cycle time
    created: datetime | None = None  # when the issue was created: stands in for the sprint tagging date when the history has none (created inside the sprint)


@dataclass
class Sprint:
    id: int
    name: str
    state: str
    goal: str
    start: datetime | None
    end: datetime | None
    complete: datetime | None = None   # when the sprint was completed (closed sprints)


@dataclass
class Version:
    """A Jira project version, which is what Jira calls a release."""
    id: str
    name: str
    project: str
    released: bool
    archived: bool
    release_date: date | None


def parse_dt(s: str | None) -> datetime | None:
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S") if s else None  # naive, as returned (UTC offset ignored)


def adf_text(node) -> str:
    """Flatten Atlassian Document Format (or a plain string) to text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        txt = node.get("text", "")
        inner = "".join(adf_text(c) + ("\n" if c.get("type") in ("paragraph", "listItem", "heading") else "")
                        for c in node.get("content", []) if isinstance(c, dict))
        return txt + inner
    return ""


def first_sprint_tagging(raw: dict) -> datetime | None:
    """When the issue was first added to any sprint, from the Sprint field changes in the history.
    None when the history has no such entry (the date cannot be known)."""
    histories = sorted((raw.get("changelog") or {}).get("histories", []), key=lambda h: h["created"])
    for h in histories:
        for item in h.get("items", []):
            if item.get("field") == "Sprint" and (item.get("to") or "").strip():
                return parse_dt(h["created"])
    return None


def first_status_change(raw: dict) -> datetime | None:
    """When the status first changed, from the history. None when the history has no status change."""
    for h in sorted((raw.get("changelog") or {}).get("histories", []), key=lambda h: h["created"]):
        if any(i.get("field") == "status" for i in h.get("items", [])):
            return parse_dt(h["created"])
    return None


def normalise_issue(raw: dict, jira_cfg: dict) -> Issue:
    f = raw["fields"]
    updated = parse_dt(f.get("updated")) or datetime.min
    changed = updated
    for h in sorted((raw.get("changelog") or {}).get("histories", []), key=lambda h: h["created"]):
        if any(i.get("field") == "status" for i in h.get("items", [])):
            changed = parse_dt(h["created"])
    links = []
    for l in f.get("issuelinks", []):
        d, other = ("inward", l.get("inwardIssue")) if l.get("inwardIssue") else ("outward", l.get("outwardIssue"))
        if other:
            links.append({"type": l["type"].get("name", ""), "direction": d, "phrase": l["type"].get(d, ""),
                          "key": other["key"],
                          "status_category": other["fields"]["status"]["statusCategory"]["key"]})
    ac_field = jira_cfg.get("acceptance_criteria_field")
    epic_field = jira_cfg.get("epic_link_field")
    epic = (f.get(epic_field) if epic_field else (f.get("parent") or {}).get("key"))
    pts = f.get(jira_cfg["story_points_field"])
    wl = f.get("worklog") or {}
    worklogs = [{"started": parse_dt(w.get("started")), "created": parse_dt(w.get("created")),
                 "seconds": w.get("timeSpentSeconds") or 0} for w in wl.get("worklogs", [])]
    return Issue(
        key=raw["key"], summary=f.get("summary", ""), type=f["issuetype"]["name"], status=f["status"]["name"],
        status_category=f["status"]["statusCategory"]["key"], points=float(pts) if pts is not None else None,
        assignee=(f.get("assignee") or {}).get("displayName"), description=adf_text(f.get("description")),
        ac_text=adf_text(f.get(ac_field)) if ac_field else "", updated=updated, status_changed=changed,
        flagged=bool(f.get(jira_cfg.get("flagged_field") or "flagged")), labels=f.get("labels", []),
        epic=epic if isinstance(epic, str) else None, links=links,
        fix_versions=[v.get("name", "") for v in f.get("fixVersions") or []],
        components=[c.get("name", "") for c in f.get("components") or []],
        time_spent_seconds=f.get("timespent"), worklogs=worklogs, worklog_total=wl.get("total", len(worklogs)),
        first_sprint_tagged_at=first_sprint_tagging(raw), created=parse_dt(f.get("created")), first_status_change=first_status_change(raw),
        parent=(f.get("parent") or {}).get("key") if f["issuetype"].get("subtask") else None, aggregate_time_spent_seconds=f.get("aggregatetimespent"),
        subtask_types=[((s.get("fields") or {}).get("issuetype") or {}).get("name", "") for s in f.get("subtasks") or []],
    )


class JiraClient:
    def __init__(self):
        self.base = os.environ["JIRA_BASE_URL"].rstrip("/")
        self.auth = (os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"])

    def _get(self, path: str, params: dict | None = None, retries: int = 3) -> dict:
        """Read-only GET with retries on rate limits, 5xx and connection errors (see agent/retry.py)."""
        return get_json(self.base + path, params=params, auth=self.auth, attempts=retries, label=f"Jira {path}")

    def _paged(self, path: str, key: str, params: dict | None = None):
        start, params = 0, dict(params or {}, maxResults=50)
        while True:
            page = self._get(path, dict(params, startAt=start))
            yield from page.get(key, [])
            start += len(page.get(key, []))
            done = page["isLast"] if "isLast" in page else start >= page.get("total", start)
            if done or not page.get(key):
                return

    def versions(self, project_key: str) -> list[Version]:
        raw = self._get(f"/rest/api/3/project/{project_key}/versions")
        items = raw if isinstance(raw, list) else raw.get("values", [])
        return [Version(str(v["id"]), v["name"], project_key, bool(v.get("released")), bool(v.get("archived")),
                        date.fromisoformat(v["releaseDate"]) if v.get("releaseDate") else None) for v in items]

    def sprints(self, board_id: int, state: str) -> list[Sprint]:
        out = [Sprint(s["id"], s["name"], s["state"], s.get("goal", "") or "", parse_dt(s.get("startDate")),
                      parse_dt(s.get("endDate")), parse_dt(s.get("completeDate")))
               for s in self._paged(f"/rest/agile/1.0/board/{board_id}/sprint", "values", {"state": state})]
        return out

    def backlog_issues(self, board_id: int, jira_cfg: dict, jql: str, limit: int = 300) -> list[Issue]:
        """The board's backlog in rank order, filtered by `jql`, at most `limit` issues. Read only."""
        from itertools import islice
        fields = ["summary", "issuetype", "status", "assignee", "description", "labels", "updated", "issuelinks",
                  "parent", "fixVersions", "components", "subtasks", jira_cfg["story_points_field"]]
        for extra in (jira_cfg.get("acceptance_criteria_field"), jira_cfg.get("epic_link_field"), jira_cfg.get("flagged_field")):
            if extra:
                fields.append(extra)
        raw = self._paged(f"/rest/agile/1.0/board/{board_id}/backlog", "issues", {"fields": ",".join(fields), "jql": jql})
        return [normalise_issue(r, jira_cfg) for r in islice(raw, limit)]

    def search(self, jql: str, fields: list[str], limit: int = 300) -> list[dict]:
        """Raw issues for a JQL search, in the JQL's order, at most `limit`. Read only (a GET)."""
        out, token = [], None
        while len(out) < limit:
            params = {"jql": jql, "fields": ",".join(fields), "maxResults": min(100, limit - len(out))}
            if token:
                params["nextPageToken"] = token
            page = self._get("/rest/api/3/search/jql", params)
            out += page.get("issues", [])
            token = page.get("nextPageToken")
            if not token or not page.get("issues"):
                break
        return out

    def sprint_issues(self, sprint_id: int, jira_cfg: dict) -> list[Issue]:
        fields = ["summary", "issuetype", "status", "assignee", "description", "labels", "updated", "issuelinks",
                  "parent", "fixVersions", "components", "timespent", "worklog", "subtasks", "created", "aggregatetimespent", jira_cfg["story_points_field"]]
        for extra in (jira_cfg.get("acceptance_criteria_field"), jira_cfg.get("epic_link_field"),
                      jira_cfg.get("flagged_field")):
            if extra:
                fields.append(extra)
        raw = self._paged(f"/rest/agile/1.0/sprint/{sprint_id}/issue", "issues",
                          {"fields": ",".join(fields), "expand": "changelog"})
        return [normalise_issue(r, jira_cfg) for r in raw]
