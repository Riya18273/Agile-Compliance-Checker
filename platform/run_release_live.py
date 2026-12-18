"""Release skills against live Jira and Confluence (read-only), from the terminal.

  python run_release_live.py docs    --team <team> --project <KEY> [--send]
  python run_release_live.py overdue --team <team> --project <KEY> [--send]

Without --send it is a dry run: it prints the report and the messages and stops. With --send it asks you to type yes first (a manual send ignores the
reminder interval: it reminds about everything that is due now), then sends through the
project's own notify.send (RELEASE_NOTIFY_WEBHOOK_URL from .env) and records the counters in the project's own state files.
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
from live_jira import make_live_versions_fetch
from live_release import live_index_url, make_live_index_fetch, make_live_notice_io

BLUEPRINTS = {"docs": "release_documentation_compliance.yaml", "overdue": "release_overdue_watch.yaml"}


def live_context(skill, send, rules_path=None, reports_dir=None):
    agent_bridge.agent()
    from agent.env import load_env
    load_env()
    kw = {"fetch_versions_fn": make_live_versions_fetch(), "rules_path": rules_path, "reports_dir": reports_dir}
    get, save, snd = make_live_notice_io()
    kw.update(notice_state_fn=get, save_notice_state_fn=save, send_notice_fn=snd if send else (lambda *a: "dry run: nothing was sent"))
    if skill == "docs":
        kw.update(fetch_index_fn=make_live_index_fetch(), index_url_fn=live_index_url)
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", BLUEPRINTS[skill]), encoding="utf-8")))
    errs = errs or validate(bp, reg)
    if errs:
        raise SystemExit("Blueprint invalid: " + "; ".join(errs))
    return reg, bp, Context(registry=reg, settings={"manual_send": bool(send)}, **kw)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("skill", choices=list(BLUEPRINTS))
    ap.add_argument("--team", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--rules", default=None)
    ap.add_argument("--send", action="store_true")
    a = ap.parse_args(argv)
    from langgraph.types import Command
    reg, bp, ctx = live_context(a.skill, a.send, a.rules)
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "live"}}
    try:
        out = app.invoke({"team": a.team, "project": a.project}, cfg)
    except Exception as e:
        print(f"Stopped: {type(e).__name__}: {str(e)[:300]}")
        return 1
    print(out["report_md"])
    if not out.get("__interrupt__"):
        return 0
    if not a.send:
        print("\nDry run: nothing was sent. Add --send to be asked whether to send.")
        return 0
    if input("\nSend these messages? Type yes to send, anything else to stop: ").strip().lower() != "yes":
        app.invoke(Command(resume={"send_ok": False}), cfg)
        print("Not sent.")
        return 0
    by = input("Your name for the record: ").strip() or "unnamed"
    try:
        res = app.invoke(Command(resume={"send_ok": True, "by": by}), cfg)
    except Exception as e:
        print(f"Stopped: {type(e).__name__}: {str(e)[:300]}")
        return 1
    print("Sent:", res["sent"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
