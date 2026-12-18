"""Offline demo of the story estimate and INVEST review. A made-up sprint that starts today and six closed sprints of finished stories,
both built with the project's Issue class, plus stand-ins for the Jira reads, the card sender and the model."""
from __future__ import annotations

import copy
import os
import sys
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import demo_sprint  # noqa: F401  (points AGENT_PROJECT_ROOT at the sandbox copy when platform/ is not inside the project)
import yaml

import agent_bridge
from engine import Registry, parse
from impls import Context

TODAY = date(2026, 12, 15)
D = lambda s: datetime.fromisoformat(s)
AC3 = ("Given a valid agent, when the request is correct, then it succeeds.\nGiven a wrong value, when it is submitted, then it is rejected.\n"
       "Given an expired session, when it is submitted, then sign-in is asked for.")
AC1 = "Given a valid agent, when the request is correct, then it succeeds."
AC2 = AC3.split("\n", 1)[0] + "\n" + AC3.split("\n")[1]
DESC = "As an agent I want this so that customers can transact. Spec: https://example.atlassian.net/wiki/spaces/MF/pages/1"


def mk(key, summary, points, epic, comps, ac=AC3, typ="Story", cat="new", subs=("SDT", "TCC", "TCE"), links=None, hours=None, desc=DESC):
    _, _, jira = agent_bridge.agent()
    return jira.Issue(key=key, summary=summary, type=typ, status="Done" if cat == "done" else "To Do", status_category=cat, points=points,
                      assignee="Dev A", description=desc, ac_text=ac, updated=D("2026-12-14T09:00:00"), status_changed=D("2026-12-14T09:00:00"),
                      flagged=False, labels=[], epic=epic, links=links or [], components=list(comps), subtask_types=list(subs),
                      time_spent_seconds=int(hours * 3600) if hours else None)


def sprint_issues():
    block = [{"type": "Blocks", "direction": "inward", "phrase": "is blocked by", "key": "MF-499", "status_category": "new"}]
    return [mk("MF-501", "Add currency filter to statements", 2, "MF-E1", ["Reports"], links=block),
            mk("MF-502", "Reverse failed merchant payment", 5, "MF-E2", ["Payments"], ac=AC1),
            mk("MF-503", "Bulk statements export", 13, "MF-E1", ["Reports"]),
            mk("MF-504", "Agent float alert", None, "MF-E4", ["Core"]),
            mk("MF-505", "Customer balance enquiry", 3, "MF-E3", ["Core"]),
            mk("MF-506", "Statements pdf layout", 5, "MF-E1", ["Reports"]),
            mk("MF-507", "Reports epic", None, None, [], typ="Epic", ac=""),
            mk("MF-508", "Write test cases for MF-501", 1, "MF-E1", [], typ="SDT", ac="")]


def history_issues():
    f = dict(cat="done")
    return [mk("MF-401", "Statements filter by date", 8, "MF-E1", ["Reports"], hours=40, **f),
            mk("MF-402", "Export statements to CSV", 8, "MF-E1", ["Reports"], hours=36, **f),
            mk("MF-403", "Statements email delivery", 13, "MF-E1", ["Reports"], hours=65, **f),
            mk("MF-401", "Statements filter by date", 8, "MF-E1", ["Reports"], hours=40, **f),            # carried: appears in two sprints
            mk("MF-404", "Reverse merchant payment batch", 5, "MF-E2", ["Payments"], ac=AC2, **f),
            mk("MF-405", "Merchant payment limits", 8, "MF-E2", ["Payments"], ac=AC2, **f),
            mk("MF-406", "Statements filter presets", 1, "MF-E1", ["Reports"], ac="", **f),                 # size differs: no criteria
            mk("MF-407", "Statements widget", 3, "MF-E9", ["Web"], **f),                                     # other epic and component
            mk("MF-408", "Statements filter drafts", 2, "MF-E1", ["Reports"], cat="new"),                   # not finished
            mk("MF-409", "Statements filter export", None, "MF-E1", ["Reports"], **f),                       # no points
            mk("MF-410", "Statements archive", 3, "MF-E1", ["Reports"], subs=(), **f)]                       # size differs: no sub-tasks


class Stand:
    """Stand-ins that record what happened."""
    def __init__(self, start="2026-12-15T08:00:00", with_sprint=True):
        _, _, jira = agent_bridge.agent()
        self.sprint = jira.Sprint(id=25, name="Sprint 25", state="active", goal="Statements", start=D(start), end=D("2026-12-28T17:00:00")) if with_sprint else None
        self.history_calls, self.cards, self.posted = [], [], set()

    def fetch(self, state):
        return {"sprint": self.sprint, "issues": sprint_issues() if self.sprint else [], "points_history": [20.0, 22.0, 21.0]}

    def history(self, state, n):
        self.history_calls.append(n)
        return history_issues()

    def send_card(self, key, card):
        self.cards.append(key)
        if key in self.posted:
            return "already posted"
        self.posted.add(key)
        return "posted"


def make_llm(models, answer=None):
    def llm(model, task, payload):
        models.append((task, model))
        assert task == "invest_judgment", task
        out = {s["key"]: {"negotiable": {"ok": True, "reason": "States a need and leaves the solution open."},
                          "valuable": {"ok": True, "reason": "Names who benefits."}} for s in payload["stories"]}
        out["MF-504"]["negotiable"] = {"ok": False, "reason": "It prescribes the alert screen instead of the need."}
        out["MF-505"]["valuable"] = {"ok": False, "reason": "No benefit is stated."}
        return answer if answer is not None else out
    return llm


def build(stand=None, rules_path=None, llm=None, tweak=None):
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", "story_estimate_invest_review.yaml"), encoding="utf-8")))
    assert not errs, errs
    if tweak:
        tweak(bp)
    stand, models = stand or Stand(), []
    ctx = Context(registry=reg, rules_path=rules_path or os.path.join(HERE, "settings", "demo_rules.yaml"), fetch_sprint_fn=stand.fetch,
                  fetch_history_fn=stand.history, send_card_fn=stand.send_card, llm_fn=llm or make_llm(models), today_fn=lambda: TODAY,
                  now_fn=lambda: "2026-12-15T09:00:00+00:00")
    return reg, bp, ctx, {"stand": stand, "models": models}
