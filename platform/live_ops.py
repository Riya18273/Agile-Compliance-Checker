"""Live wiring for the operations skills. Reads use the project's own read-only clients; posting uses the project's own Teams sender
(agent/teams_sender.py), so the channel, the ladder and the counters (runs/teams_posts.json) are the same as when the project runs the job itself."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import agent_bridge


def make_live_sprint_set_fetch(client=None):
    """Context(fetch_sprint_set_fn=...): the last closed sprints with their items, and the active sprint (items only when metrics.aging_days is set or qa.scope is active). Read-only.
    A closed sprint whose items cannot be read is kept with a cleaned error, so the project's code reports it as a problem."""
    def fetch(state, with_issues=True):
        _, _, jira_mod = agent_bridge.agent()
        runner = agent_bridge.module("runner")
        jira = client or jira_mod.JiraClient()
        rules, board = state["rules"], int(state.get("board") or 0)
        n = max((rules.get("metrics") or {}).get("trend_sprints", 3), 3)
        closed = [s for s in jira.sprints(board, "closed") if s.complete][-n:]
        out = []
        for s in closed:
            issues, err = [], ""
            if with_issues:
                try:
                    issues = jira.sprint_issues(s.id, rules["jira"])
                except Exception as e:  # noqa: BLE001
                    err = runner.safe_error(e)
            out.append({"sprint": s, "issues": issues, "error": err})
        active = None
        if with_issues and ((rules.get("metrics") or {}).get("aging_days") or (rules.get("qa") or {}).get("scope") == "active"):
            found = jira.sprints(board, "active")
            if found:
                active = {"sprint": found[0], "issues": jira.sprint_issues(found[0].id, rules["jira"]), "error": ""}
        return {"closed": out, "active": active}
    return fetch


def make_live_minutes_fetch():
    """Context(fetch_minutes_fn=...): the meeting pages under the minutes-of-meeting root (the project's mom_tracker.load_pages). Read-only."""
    def fetch(rules, today, preview, only):
        return agent_bridge.module("mom_tracker").load_pages(rules.get("mom_tracker") or {}, today, preview, only=only)
    return fetch


def make_live_service_desk_fetch(client=None):
    """Context(fetch_service_desk_fn=...): open tickets and tickets closed in the lookback, with the development tickets' resolution. Read-only.
    It uses the project's own Context.service_desk, so the search, the fields and the resolution lookup are exactly the project's."""
    def fetch(state):
        _, _, jira_mod = agent_bridge.agent()
        runner = agent_bridge.module("runner")
        from datetime import datetime
        rc = runner.Context(client or jira_mod.JiraClient(), state["rules"], 0, "", date.today(), datetime.now())
        rc.only_key = state.get("ticket_key") or None
        return {"open": rc.service_desk(closed=False), "closed": rc.service_desk(closed=True)}
    return fetch


def make_item_poster(today_fn=date.today, post=None, state_path=None, manual=False):
    """Context(post_items_fn=...): plan the posts with the project's ladder and counters, post them, save the counters. `post` and `state_path` are for tests.
    With manual=True (a person ticked the Teams box) the ladder, the spacing and the counters are ignored for this post. The webhook address stays in the
    environment; nothing here reads or prints it."""
    agent_bridge.agent()
    from agent import teams_sender as ts
    state_path = Path(state_path) if state_path else None

    def post_items(items, rules):
        today = today_fn()
        state = ts.load_state(state_path)
        posts = manual_plan(ts, items, rules, today) if manual else ts.plan_posts(with_widths(items), rules, state, today)
        if not posts:
            jobs = sorted({it["job"] for it in items})
            return [{"job": j, "result": "not due: already posted, or the ladder's spacing has not passed, or today is not a working day in the team rules"} for j in jobs]
        try:
            ts.send_posts(posts, rules, state, today, post=post)
        finally:
            ts.save_state(state, state_path)         # keeps the counters exact even when a later post fails
        return [{"job": p.job, "result": f"posted to the {p.channel} channel"} for p in posts]
    return post_items


def manual_plan(ts, items, rules, today):
    """A manual send (the Teams box ticked) posts the main message now: the counters and the spacing are ignored, and so is the working-day rule.
    Only the main post is planned: the escalation channel is never used by a manual send. The post is still recorded in the counters."""
    sched = dict(rules.get("schedule") or {})
    sched["working_days"] = list(ts.DAYS)
    return ts.plan_posts(with_widths(items), {**rules, "schedule": sched}, {}, today)


def auto_widths(columns, rows):
    """Column weights for a Teams table, from the text in each column: a column is never narrower than its longest word (up to 12 characters),
    so a header or a key is not broken letter by letter, and a column with long text gets more room."""
    out = []
    for i, head in enumerate(columns):
        cells = [str(r[i]) for r in rows[:200] if i < len(r)]
        words = str(head).split() + [w for c in cells for w in c.split()]
        longest = min(max((len(w) for w in words), default=4), 12)
        avg = (sum(len(c) for c in cells) / len(cells)) if cells else 0
        out.append(max(4, min(14, max(longest, round(avg / 3)))))
    return out


def _fit(columns, rows, preset):
    """The job's own weights, raised where a column would be narrower than its longest word."""
    auto = auto_widths(columns, rows)
    if len(preset or []) == len(columns):
        return [max(int(p), a) for p, a in zip(preset, auto)]
    return auto


def _rows_of(it):
    return it.get("rows_table") or ([it["row"]] if it.get("row") else [])


def with_widths(items):
    """The items, each table with column weights that leave room for the longest word in every column. Items that the sender will put into one table
    (same columns, one row each) are measured together, because the table holds all their rows."""
    pooled = {}
    for it in items:
        if it.get("columns"):
            pooled.setdefault((it.get("job"), tuple(it["columns"])), []).extend(_rows_of(it))
    done = []
    for it in items:
        it = dict(it)
        cols = it.get("columns") or []
        if cols:
            it["widths"] = _fit(cols, pooled[(it.get("job"), tuple(cols))], it.get("widths"))
        it["tables"] = [dict(t, widths=_fit(t["columns"], t.get("rows") or [], t.get("widths"))) if t.get("columns") else t for t in (it.get("tables") or [])]
        done.append(it)
    return done
