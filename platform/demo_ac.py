"""Offline demo of the acceptance-criteria drafter. A made-up backlog (built with the project's Issue class), an in-memory
Jira that records every write, and a stand-in model. The finding, checking and write rules are the real code."""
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
from ac_impls import fingerprint
from engine import Registry, parse
from impls import Context

TODAY = date(2026, 12, 15)
D = lambda s: datetime.fromisoformat(s)
HAVE = ("Given a valid agent, when the OTP is correct, then the wallet is credited.\n"
        "Given a wrong OTP, when it is submitted, then no balance changes.\nGiven an expired OTP, when it is submitted, then it is rejected.")


def build_backlog():
    _, _, jira = agent_bridge.agent()

    def mk(key, summary, desc="As an agent I want this so that customers can transact.", typ="Story", cat="new", epic="MF-E1"):
        return jira.Issue(key=key, summary=summary, type=typ, status="Done" if cat == "done" else "To Do", status_category=cat, points=3,
                          assignee="Dev A", description=desc, ac_text="", updated=D("2026-12-10T09:00:00"),
                          status_changed=D("2026-12-10T09:00:00"), flagged=False, labels=[], epic=epic)
    return [mk("MF-401", "Agent cash-in limit alert"), mk("MF-402", "Reverse a failed transfer"),
            mk("MF-403", "Customer balance enquiry", desc="As a customer I want my balance.\n" + HAVE),
            mk("MF-404", "Old export", cat="done"), mk("MF-405", "Merchant statement export"),
            mk("MF-406", "Bulk SMS broadcast"), mk("MF-407", "Payments epic", typ="Epic", epic=None),
            mk("MF-408", "Float top-up request"), mk("XX-409", "Other team's story"),
            mk("MF-410", "Fee waiver", desc="As an agent I want fee waivers.\nAcceptance Criteria\n- to be agreed"),
            mk("MF-411", "KYC status page", desc="As an agent I want to see KYC.\n" + HAVE),
            mk("MF-412", "Daily reconciliation file"), mk("MF-420", "Beyond the horizon A"), mk("MF-421", "Beyond the horizon B")]


EPICS = {"MF-E1": {"summary": "Agent wallet operations", "description": "Cash-in, cash-out and float for agents."}}


class FakeJira:
    """In-memory Jira. Records every write; refuses an append when the description changed."""
    def __init__(self):
        self.issues = {i.key: i for i in build_backlog()}
        self.writes, self.reads = [], []

    def fetch(self, state):
        return {"issues": [copy.deepcopy(i) for i in self.issues.values()], "epics": EPICS}

    def read_story(self, key, jira_cfg=None):
        self.reads.append(key)
        return copy.deepcopy(self.issues.get(key))

    def append(self, key, text, fp):
        cur = self.issues[key]
        if fingerprint(cur.description) != fp:
            return "description changed"
        cur.description = cur.description + text
        self.writes.append((key, text))
        return "written"


def scenarios(title, n=3, negative=True):
    out = [{"given": f"an agent with a valid wallet for '{title}'", "when": "the request is made with correct details", "then": "it succeeds and is confirmed", "negative": False},
           {"given": f"an agent with a valid wallet for '{title}'", "when": "the request exceeds the agent's limit", "then": "it is rejected with a clear message", "negative": negative},
           {"given": "an agent whose session has expired", "when": "the request is made", "then": "the agent is asked to sign in again", "negative": False}]
    return out[:n]


def make_llm(model_log, overrides=None):
    def llm(model, task, payload):
        model_log.append((task, model))
        if task != "draft_criteria":
            raise AssertionError(f"unexpected task {task}")
        out = {s["key"]: {"scenarios": scenarios(s["title"])} for s in payload["stories"]}
        out["MF-402"] = {"scenarios": scenarios("Reverse a failed transfer", n=1)}     # too short: dropped
        out["MF-999"] = {"scenarios": scenarios("not asked for")}                        # the model adds a story: ignored
        out.update(overrides or {})
        return out
    return llm


def build(jira=None, rules_path=None, llm=None, blueprint="acceptance_criteria_drafter.yaml"):
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", blueprint), encoding="utf-8")))
    assert not errs, errs
    jira = jira or FakeJira()
    models = []
    ctx = Context(registry=reg, rules_path=rules_path or os.path.join(HERE, "settings", "demo_rules.yaml"),
                  llm_fn=llm or make_llm(models), fetch_backlog_fn=jira.fetch, read_story_fn=jira.read_story,
                  jira_append_fn=jira.append, today_fn=lambda: TODAY, now_fn=lambda: "2026-12-15T09:00:00+00:00")
    return reg, bp, ctx, {"models": models, "jira": jira}
