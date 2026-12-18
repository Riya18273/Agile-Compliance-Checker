"""Run the sprint planning compliance blueprint against live Jira (read-only).

  python run_sprint_live.py --team <team> --board <id> [--sprint active|next|<id>] [--rules path.yaml]

Jira credentials come from the project's .env / environment (JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN).
The two model nodes are not called here: the coach summary is a plain count and acceptance criteria are marked "not reviewed".
Nothing is written to Jira.
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import yaml

import agent_bridge
from engine import Registry, compile_app, parse, validate
from impls import IMPLS, Context
from live_jira import make_live_fetch


def plain_summary(model, target, state):
    s = state["score"]
    return f"{s['verdict'].capitalize()}: {s['fail']} failing, {s['warn']} warning and {s['waived']} waived checks across {s['items_checked']} items. (Model not called.)"


def not_reviewed(model, items):
    return {i["key"]: {"negative_case": None, "reason": "Not reviewed: no model call in this run."} for i in items}


def offline_llm(model, task, payload):
    if task == "ac_review":
        return not_reviewed(model, payload["items"])
    return plain_summary(model, task, payload)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", required=True)
    ap.add_argument("--board", type=int, required=True)
    ap.add_argument("--sprint", default="active")
    ap.add_argument("--rules", default=None)
    a = ap.parse_args(argv)

    agent_bridge.agent()
    from agent.env import load_env
    load_env()

    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", "sprint_planning_compliance.yaml"), encoding="utf-8")))
    errs = errs or validate(bp, reg)
    if errs:
        raise SystemExit("Blueprint invalid: " + "; ".join(errs))
    ctx = Context(registry=reg, rules_path=a.rules, fetch_sprint_fn=make_live_fetch(),
                  llm_fn=offline_llm)
    app = compile_app(bp, reg, IMPLS, ctx)
    out = app.invoke({"team": a.team, "board": a.board, "sprint_ref": a.sprint}, {"configurable": {"thread_id": "live"}})
    if out.get("__interrupt__"):
        print("Paused:", out["__interrupt__"][0].value)
        return 2
    print(out["report_md"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
