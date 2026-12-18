"""Operations skills against live Jira and Confluence (read-only), from the terminal.

  python run_ops_live.py metrics --team <team> --board <id> [--preview] [--post]
  python run_ops_live.py mom     --team <team> [--preview] [--post]
  python run_ops_live.py retro   --team <team> --board <id> [--preview] [--post]
  python run_ops_live.py sla     --team <team> [--key <TICKET>] [--preview] [--post]
  python run_ops_live.py qa      --team <team> --board <id> [--preview] [--post]

Without --post it is a dry run: it prints the report and the cards and stops. With --post it asks you to type yes first, then posts through the
project's own Teams sender (channel, ladder and counters from the team rules; webhook addresses from .env) and records the counters in the
project's own runs/teams_posts.json, so a card the project already posted is not posted again.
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
from live_ops import make_item_poster, make_live_minutes_fetch, make_live_service_desk_fetch, make_live_sprint_set_fetch

BLUEPRINTS = {"metrics": "sprint_metrics.yaml", "mom": "mom_action_tracker.yaml", "retro": "retro_pending.yaml", "sla": "sla_and_linked_ticket_watch.yaml", "qa": "qa_compliance_checker.yaml"}


def live_context(skill, post, rules_path=None):
    agent_bridge.agent()
    from agent.env import load_env
    load_env()
    kw = {"fetch_sprint_set_fn": make_live_sprint_set_fetch(), "fetch_minutes_fn": make_live_minutes_fetch(),
          "fetch_service_desk_fn": make_live_service_desk_fetch(), "rules_path": rules_path}
    kw["post_items_fn"] = make_item_poster(manual=True) if post else (lambda items, rules: [{"job": j, "result": "dry run: not posted (the Teams box was not ticked)"} for j in sorted({i["job"] for i in items})])
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", BLUEPRINTS[skill]), encoding="utf-8")))
    errs = errs or validate(bp, reg)
    if errs:
        raise SystemExit("Blueprint invalid: " + "; ".join(errs))
    return reg, bp, Context(registry=reg, **kw)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("skill", choices=list(BLUEPRINTS))
    ap.add_argument("--team", required=True)
    ap.add_argument("--board", type=int, default=0)
    ap.add_argument("--key", default="", help="sla only: limit the run to one ticket")
    ap.add_argument("--preview", action="store_true", help="ignore the trigger window or the lookback, and include dismissed items")
    ap.add_argument("--rules", default=None)
    ap.add_argument("--post", action="store_true")
    a = ap.parse_args(argv)
    if a.skill in ("metrics", "retro", "qa") and not a.board:
        ap.error(f"{a.skill} needs --board <Jira board id>")
    from langgraph.types import Command
    reg, bp, ctx = live_context(a.skill, a.post, a.rules)
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "live"}}
    start = {"team": a.team, "preview": a.preview}
    if a.skill in ("metrics", "retro", "qa"):
        start["board"] = a.board
    if a.skill == "sla":
        start["ticket_key"] = a.key
    try:
        out = app.invoke(start, cfg)
    except Exception as e:
        msg = str(e).strip("'\"")
        print(f"Stopped: the setting {msg} is not set. It should come from the project's .env file." if isinstance(e, KeyError) and msg.isupper() and "_" in msg
              else f"Stopped: {type(e).__name__}: {str(e)[:300]}")
        return 1
    print(out["report_md"])
    if not out.get("__interrupt__"):
        return 0
    if not a.post:
        print("\nDry run: nothing was posted. Add --post to be asked whether to post.")
        return 0
    if input("\nPost these cards to Teams? Type yes to post, anything else to stop: ").strip().lower() != "yes":
        app.invoke(Command(resume={"send_ok": False}), cfg)
        print("Not posted.")
        return 0
    by = input("Your name for the record: ").strip() or "unnamed"
    try:
        res = app.invoke(Command(resume={"send_ok": True, "by": by}), cfg)
    except Exception as e:
        print(f"Stopped: {type(e).__name__}: {str(e)[:300]}")
        return 1
    for s in res["sent"]:
        print(f"{s['job']}: {s['result']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
