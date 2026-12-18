"""Live, read-only Jira fetch for the sprint planning compliance blueprint.

It reuses the project's own JiraClient (agent/jira.py), which only issues GET requests, and mirrors how
agent/runner.py reads a sprint and its velocity. Nothing here writes to Jira.

state inputs:  board (int, required), sprint_ref ("active" (default), "next", or a sprint id), rules (for the Jira fields and velocity window)
returns:       {"sprint": Sprint | None, "issues": [Issue], "points_history": [float]}  (the shape Context.fetch_sprint expects)
"""
from __future__ import annotations

import agent_bridge


def pick_sprint(jira, board: int, ref):
    """The sprint to audit. "active" = first active sprint, "next" = first future sprint, a number = that sprint id."""
    ref = str(ref or "active").strip().lower()
    if ref == "active":
        found = jira.sprints(board, "active")
    elif ref in ("next", "future"):
        found = jira.sprints(board, "future")
    elif ref.isdigit():
        found = [s for s in jira.sprints(board, "active,future,closed") if str(s.id) == ref]
    else:
        raise ValueError(f"sprint_ref must be 'active', 'next' or a sprint id, got {ref!r}")
    return found[0] if found else None


def make_live_fetch(client=None):
    """Returns the function to pass to Context(fetch_sprint_fn=...). `client` defaults to the project's JiraClient (reads the JIRA_* variables)."""
    def fetch(state):
        checks, _, jira_mod = agent_bridge.agent()
        board = state.get("board")
        if not board:
            raise ValueError("board is required for a live run: pass the Jira board id")
        jira = client or jira_mod.JiraClient()
        rules = state["rules"]
        sprint = pick_sprint(jira, int(board), state.get("sprint_ref"))
        if sprint is None:
            return {"sprint": None, "issues": [], "points_history": []}
        issues = jira.sprint_issues(sprint.id, rules["jira"])
        window = rules["velocity"]["window_sprints"]
        closed = [s for s in jira.sprints(int(board), "closed") if s.id != sprint.id][-window:]
        history = checks.velocity_history([jira.sprint_issues(s.id, rules["jira"]) for s in closed])
        return {"sprint": sprint, "issues": issues, "points_history": history}
    return fetch


# ---------------- backlog read for the acceptance-criteria drafter ----------------
def make_live_backlog_fetch(client=None, jql: str = "statusCategory != Done", limit: int = 300):
    """Context(fetch_backlog_fn=...): the board's ranked backlog and the epics its stories belong to. Read-only."""
    def fetch(state):
        _, _, jira_mod = agent_bridge.agent()
        board = state.get("board")
        if not board:
            raise ValueError("board is required for a live run: pass the Jira board id")
        jira = client or jira_mod.JiraClient()
        issues = jira.backlog_issues(int(board), state["rules"]["jira"], jql, limit)
        epic_keys = sorted({i.epic for i in issues if i.epic})
        epics = {}
        if epic_keys:
            for raw in jira.search("key in (" + ",".join(epic_keys) + ")", ["summary", "description"], len(epic_keys)):
                f = raw.get("fields") or {}
                epics[raw["key"]] = {"summary": f.get("summary", ""), "description": jira_mod.adf_text(f.get("description"))}
        return {"issues": issues, "epics": epics}
    return fetch


def make_live_read_story(client=None):
    """Context(read_story_fn=...): one story as it is in Jira right now, for the write dry run. Read-only. None if not found."""
    def read(key, jira_cfg):
        _, _, jira_mod = agent_bridge.agent()
        jira = client or jira_mod.JiraClient()
        fields = ["summary", "issuetype", "status", "assignee", "description", "labels", "updated", "issuelinks", "parent",
                  "fixVersions", "components", "subtasks", "created", jira_cfg["story_points_field"]]
        fields += [f for f in (jira_cfg.get("acceptance_criteria_field"), jira_cfg.get("epic_link_field"), jira_cfg.get("flagged_field")) if f]
        found = jira.search(f"key = {key}", fields, 1)
        return jira_mod.normalise_issue(found[0], jira_cfg) if found else None
    return read


# ---------------- closed-sprint history for the estimate review ----------------
def make_live_history_fetch(client=None):
    """Context(fetch_history_fn=...): the issues of the last n closed sprints on the board. Read-only. The node keeps finished work items only."""
    def fetch(state, n):
        _, _, jira_mod = agent_bridge.agent()
        board = state.get("board")
        if not board:
            raise ValueError("board is required for a live run: pass the Jira board id")
        jira = client or jira_mod.JiraClient()
        cfg = state["rules"]["jira"]
        sprint = state.get("sprint") or {}
        closed = [s for s in jira.sprints(int(board), "closed") if s.id != sprint.get("id")][-n:]
        return [i for s in closed for i in jira.sprint_issues(s.id, cfg)]
    return fetch


def make_live_versions_fetch(client=None):
    """Context(fetch_versions_fn=...): the project's Jira versions (releases). Read-only."""
    def fetch(project):
        _, _, jira_mod = agent_bridge.agent()
        return (client or jira_mod.JiraClient()).versions(project)
    return fetch
