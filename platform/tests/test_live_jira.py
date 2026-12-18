"""Live Jira fetch, tested offline with a fake client that records every call."""
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import agent_bridge
import demo_sprint
from engine import compile_app
from impls import IMPLS
from langgraph.types import Command
from live_jira import make_live_backlog_fetch, make_live_fetch, make_live_history_fetch, make_live_read_story, pick_sprint

D = lambda s: datetime.fromisoformat(s)


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


class FakeJira:
    """Exposes only the read methods the project's JiraClient has. Records each call."""
    def __init__(self, with_active=True):
        _, _, jm = agent_bridge.agent()
        S = lambda i, n, st: jm.Sprint(id=i, name=n, state=st, goal="", start=D("2026-11-01T08:00:00"), end=D("2026-11-14T17:00:00"),
                                       complete=D("2026-11-14T17:00:00") if st == "closed" else None)
        self.sp = {"closed": [S(21, "Sprint 21", "closed"), S(22, "Sprint 22", "closed"), S(23, "Sprint 23", "closed")],
                   "active": [demo_sprint.build_sprint()] if with_active else [],
                   "future": [S(25, "Sprint 25", "future"), S(26, "Sprint 26", "future")]}
        self.calls = []
        # Sprint 23 closed with 8+5 done, 22 with 13 done, 21 with 3 done; a story done in 22 and carried to 23 counts once, in 23.
        def mk(key, pts, cat):
            i = demo_sprint.build_issues()[0]
            i.key, i.points, i.status_category = key, pts, cat
            return i
        self.items = {23: [mk("A-1", 8, "done"), mk("A-2", 5, "done"), mk("A-9", 2, "new")],
                      22: [mk("A-3", 13, "done"), mk("A-1", 8, "done")],
                      21: [mk("A-4", 3, "done")], 24: demo_sprint.build_issues()}

    def sprints(self, board, state):
        self.calls.append(("sprints", board, state))
        if "," in state:
            return [s for st in state.split(",") for s in self.sp[st]]
        return list(self.sp[state])

    def sprint_issues(self, sprint_id, cfg):
        self.calls.append(("sprint_issues", sprint_id))
        return list(self.items.get(sprint_id, []))


def rules():
    _, rules_mod, _ = agent_bridge.agent()
    r, _, _ = rules_mod.load_rules("demo-squad", path=os.path.join(HERE, "settings", "demo_rules.yaml"))
    return r


def test_pick_sprint():
    j = FakeJira()
    check("active picks the active sprint", pick_sprint(j, 5, "active").id == 24)
    check("an empty ref means active", pick_sprint(j, 5, None).id == 24)
    check("next picks the first future sprint", pick_sprint(j, 5, "next").id == 25)
    check("a number picks that sprint, even a future one", pick_sprint(j, 5, "26").id == 26)
    check("an unknown id gives None", pick_sprint(j, 5, "999") is None)
    try:
        pick_sprint(j, 5, "soon")
        ok = False
    except ValueError:
        ok = True
    check("a bad ref is refused", ok)


def test_fetch_and_velocity():
    j = FakeJira()
    out = make_live_fetch(j)({"board": 5, "sprint_ref": "active", "rules": rules()})
    checks, _, _ = agent_bridge.agent()
    check("sprint and its issues are read", out["sprint"].id == 24 and len(out["issues"]) == len(demo_sprint.build_issues()))
    check("history is the last 3 closed sprints, oldest first, a carried story counted once (22 loses A-1)",
          out["points_history"] == [3.0, 13.0, 13.0])
    check("history equals the project's velocity_history on the same issues",
          out["points_history"] == checks.velocity_history([j.items[21], j.items[22], j.items[23]]))


def test_window_and_audited_sprint_excluded():
    j = FakeJira()
    r = rules()
    r["velocity"]["window_sprints"] = 2
    out = make_live_fetch(j)({"board": 5, "sprint_ref": "next", "rules": r})
    check("window of 2 reads only the last 2 closed sprints", len(out["points_history"]) == 2)
    check("the next sprint has no issues in the fake, so it is empty", out["issues"] == [] and out["sprint"].id == 25)
    j2 = FakeJira()
    out = make_live_fetch(j2)({"board": 5, "sprint_ref": "23", "rules": rules()})
    check("auditing a closed sprint leaves it out of its own velocity", len(out["points_history"]) == 2)


def test_read_only_and_errors():
    j = FakeJira()
    make_live_fetch(j)({"board": 5, "sprint_ref": "active", "rules": rules()})
    check("only sprints and sprint_issues were called", {c[0] for c in j.calls} <= {"sprints", "sprint_issues"})
    check("the fake has no write methods", not [m for m in dir(j) if m.startswith(("create", "update", "put", "post", "delete"))])
    try:
        make_live_fetch(j)({"rules": rules()})
        ok = False
    except ValueError as e:
        ok = "board" in str(e)
    check("a missing board is an error, not a guess", ok)


def test_through_the_blueprint():
    j = FakeJira()
    reg, bp, ctx, logs = demo_sprint.build(fetch=make_live_fetch(j))
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "live1"}}
    out = app.invoke({"team": "demo-squad", "board": 5, "sprint_ref": "active"}, cfg)
    check("the run reaches a report", "report_md" in out and out["sprint"]["id"] == 24)
    check("velocity came from the live fetch", out["points_history"] == [3.0, 13.0, 13.0] and round(out["velocity_avg"], 2) == 9.67)
    check("verdict comes from the project's checks", out["score"]["verdict"] == "fail")


def test_no_active_sprint_pauses():
    j = FakeJira(with_active=False)
    reg, bp, ctx, logs = demo_sprint.build(fetch=make_live_fetch(j))
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "live2"}}
    out = app.invoke({"team": "demo-squad", "board": 5, "sprint_ref": "active"}, cfg)
    check("no active sprint pauses at the input gate", bool(out.get("__interrupt__")) and "findings" not in out)
    out = app.invoke(Command(resume={"input_ok": False}), cfg)
    check("and ends without a report", "report_md" not in out)


class FakeBacklog:
    """Only the read methods of the project's JiraClient used by the backlog read."""
    def __init__(self):
        self.calls = []
        import demo_ac
        self.issues = demo_ac.build_backlog()

    def backlog_issues(self, board, cfg, jql, limit=300):
        self.calls.append(("backlog_issues", board, jql, limit))
        return list(self.issues)

    def search(self, jql, fields, limit=300):
        self.calls.append(("search", jql))
        if jql.startswith("key in"):
            return [{"key": "MF-E1", "fields": {"summary": "Agent wallet operations",
                     "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Cash-in and float."}]}]}}}]
        if jql == "key = MF-401":
            return [{"key": "MF-401", "fields": {"summary": "Agent cash-in limit alert", "issuetype": {"name": "Story"},
                     "status": {"name": "To Do", "statusCategory": {"key": "new"}}, "description": "Live text", "updated": "2026-12-10T09:00:00.000+0000",
                     "customfield_10016": 3}}]
        return []


def test_backlog_and_story_reads():
    j = FakeBacklog()
    r = rules()
    out = make_live_backlog_fetch(j)({"board": 5, "rules": r})
    check("the ranked backlog is read for the board with the not-done filter", j.calls[0][:3] == ("backlog_issues", 5, "statusCategory != Done"))
    check("epics are read once, by key, and their ADF text is flattened", out["epics"] == {"MF-E1": {"summary": "Agent wallet operations", "description": "Cash-in and float.\n"}})
    check("every issue comes back as the project's Issue", len(out["issues"]) == len(j.issues))
    try:
        make_live_backlog_fetch(j)({"rules": r})
        ok = False
    except ValueError as e:
        ok = "board" in str(e)
    check("a missing board is an error", ok)
    cfg = dict(r["jira"], story_points_field="customfield_10016")
    story = make_live_read_story(j)("MF-401", cfg)
    check("one story is re-read by key and normalised", story.key == "MF-401" and story.description == "Live text")
    check("a story that is not found is None, not an error", make_live_read_story(j)("MF-000", cfg) is None)
    check("only read calls were made", {c[0] for c in j.calls} <= {"backlog_issues", "search"})


def test_history_fetch():
    j = FakeJira()
    r = rules()
    got = make_live_history_fetch(j)({"board": 5, "rules": r, "sprint": {"id": 24}}, 2)
    check("history reads the last n closed sprints, newest two", [c for c in j.calls if c[0] == "sprint_issues"] == [("sprint_issues", 22), ("sprint_issues", 23)])
    check("all their issues come back for the node to filter", len(got) == len(j.items[22]) + len(j.items[23]))
    j2 = FakeJira()
    make_live_history_fetch(j2)({"board": 5, "rules": r, "sprint": {"id": 23}}, 3)
    check("the sprint under review is never its own history", 23 not in [c[1] for c in j2.calls if c[0] == "sprint_issues"])
    check("history reads only", {c[0] for c in j.calls} <= {"sprints", "sprint_issues"})


if __name__ == "__main__":
    try:
        agent_bridge.agent()
    except ImportError as e:
        raise SystemExit(f"SKIP: {e}")
    test_pick_sprint()
    test_fetch_and_velocity()
    test_window_and_audited_sprint_excluded()
    test_read_only_and_errors()
    test_through_the_blueprint()
    test_no_active_sprint_pauses()
    test_backlog_and_story_reads()
    test_history_fetch()
    print("ALL PASSED")
