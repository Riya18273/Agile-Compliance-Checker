"""Offline demo of the sprint planning compliance blueprint.

Sample sprint (made-up issues built with the project's own Issue and Sprint classes) and
stand-ins for the Jira read and the two model calls. The checks themselves are the project's code.
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_SANDBOX = "/mnt/user-data/uploads/agile-compliance-assistant"
if not os.environ.get("AGENT_PROJECT_ROOT") and not os.path.exists(os.path.join(os.path.dirname(HERE), "agent", "checks.py")):
    os.environ["AGENT_PROJECT_ROOT"] = _SANDBOX

import yaml

import agent_bridge
from engine import Registry, parse
from impls import Context

TODAY = date(2026, 12, 15)
D = lambda s: datetime.fromisoformat(s)
THREE = ["SDT", "TCC", "TCE"]
AC_OK = ("Given a valid agent, when the OTP is correct, then the wallet is credited.\n"
         "Given a wrong OTP, when it is submitted, then no balance changes.\n"
         "Given an expired OTP, when it is submitted, then it is rejected.")
DESC = "As an agent I want this so that customers can transact. Spec: https://example.atlassian.net/wiki/spaces/MF/pages/1"


def build_issues():
    _, _, jira = agent_bridge.agent()
    tag = D("2026-12-14T08:00:00")

    def mk(key, summary, points, **kw):
        base = dict(key=key, summary=summary, type="Story", status="To Do", status_category="new", points=points,
                    assignee="Dev A", description=DESC, ac_text=AC_OK, updated=D("2026-12-14T09:00:00"),
                    status_changed=D("2026-12-14T09:00:00"), flagged=False, labels=[], epic="MF-E1", links=[],
                    fix_versions=["R2027-Q1"], components=["Wallet"], subtask_types=list(THREE),
                    first_sprint_tagged_at=tag, created=D("2026-12-01T09:00:00"))
        base.update(kw)
        return jira.Issue(**base)

    two = ("Given a limit of 500, when the amount is 400, then the top-up is accepted.\n"
           "Given a limit of 500, when the amount is 100, then the top-up is accepted.")
    return [
        mk("MF-301", "Agent adds e-money with an OTP", 5),
        mk("MF-302", "Top-up limit validation", 3, ac_text=two),
        mk("MF-303", "Top-up receipt to customer", 5, ac_text="Given a top-up, when it completes, then a receipt is sent."),
        mk("MF-304", "Agent KYC capture", 8, subtask_types=["SDT", "TCC"]),
        mk("MF-305", "Agent profile edit", None, assignee=None),
        mk("MF-306", "[NO-QA] Config toggle for limits", 2, subtask_types=["SDT"],
           ac_text="Given the toggle is off, when a limit is changed, then the old limit stays.\n"
                   "Given the toggle is on, when a limit is changed, then the new limit applies."),
        mk("MF-307", "Release notes template", 3, type="Task", components=[], subtask_types=[]),
        mk("MF-308", "Statement export", 3, labels=["needs-clarification"],
           links=[{"type": "Blocks", "phrase": "is blocked by", "direction": "inward", "key": "MF-390",
                   "status_category": "new"}]),
        mk("MF-309", "Float position report", 5, fix_versions=[],
           worklogs=[{"started": D("2026-12-10T10:00:00"), "created": D("2026-12-10T17:00:00"), "seconds": 7200}],
           time_spent_seconds=7200, worklog_total=1),
        mk("MF-310", "Daily transaction report", 4, assignee=None, status="In Progress", status_category="indeterminate"),
    ]


def build_sprint():
    _, _, jira = agent_bridge.agent()
    return jira.Sprint(id=24, name="Sprint 24", state="active", goal="", start=D("2026-12-14T08:00:00"),
                       end=D("2026-12-27T17:00:00"))


def make_services(model_log):
    def fetch(state):
        return {"sprint": build_sprint(), "issues": build_issues(), "points_history": [30.0, 34.0, 32.0]}

    def review(model, items):
        model_log.append(("ac_review", model))
        verdicts = {"MF-302": (False, "Both scenarios show an accepted top-up. Add one for an amount above the limit."),
                    "MF-306": (True, "Scenario 2 covers the toggle being off, which blocks the limit change.")}
        return {i["key"]: {"negative_case": verdicts[i["key"]][0], "reason": verdicts[i["key"]][1]} for i in items}

    def summarize(model, target, state):
        model_log.append((target, model))
        s = state["score"]
        rules = sorted(r for r, c in s["per_rule"].items() if c["fail"])
        return (f"Sprint 24 does not pass: {s['fail']} checks fail across {len(rules)} rules, and {s['waived']} are waived. "
                f"Fix the sprint goal and capacity first, then the stories without criteria or estimates.")

    def llm(model, task, payload):
        if task == "ac_review":
            return review(model, payload["items"])
        return summarize(model, task, payload)

    return dict(fetch_sprint_fn=fetch, llm_fn=llm)


def build(rules_path=None, fetch=None):
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", "sprint_planning_compliance.yaml"), encoding="utf-8")))
    assert not errs, errs
    models = []
    svc = make_services(models)
    if fetch:
        svc["fetch_sprint_fn"] = fetch
    ctx = Context(registry=reg, rules_path=rules_path or os.path.join(HERE, "settings", "demo_rules.yaml"),
                  today_fn=lambda: TODAY, now_fn=lambda: "2026-12-15T09:00:00+00:00", **svc)
    return reg, bp, ctx, {"models": models}
