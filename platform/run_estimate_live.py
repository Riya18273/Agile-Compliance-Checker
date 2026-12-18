"""Story estimate and INVEST review against live Jira (read-only). A dry run: it builds the card and prints it, and stops before posting.

  python run_estimate_live.py --team <team> --board <id> [--sprint active|<id>] [--key ISSUE] [--preview] [--rules path.yaml]
                              [--model] [--teams-preview FILE.json] [--post]

--preview ignores the sprint-start window; --key reviews one story (also ignores the window). Jira credentials come from the project's .env.
--model   turns on the model check for Negotiable and Valuable (advisory). It calls the Anthropic API with the key from the project's .env.
--teams-preview FILE   writes the Teams message (Adaptive Card JSON) to FILE and posts nothing.
--post    after the card is shown, asks you to type yes at the prompt, and only then posts it to Teams, through the
          project's own sender (agent/teams_sender.py): the channel, post limit and working days come from schedule.jobs.estimate_review in the team rules,
          the webhook from .env, and the counters in runs/teams_posts.json, shared with the project's own runner. --sender simple uses the platform's
          own sender instead (--channel picks the channel).
Without --post nothing is ever posted.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import yaml

import agent_bridge
from engine import Registry, compile_app, parse, validate
from impls import IMPLS, Context
from live_jira import make_live_fetch, make_live_history_fetch
import teams_card


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", required=True)
    ap.add_argument("--board", type=int, required=True)
    ap.add_argument("--sprint", default="active")
    ap.add_argument("--key", default="")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--rules", default=None)
    ap.add_argument("--model", action="store_true")
    ap.add_argument("--teams-preview", default="")
    ap.add_argument("--post", action="store_true")
    ap.add_argument("--sender", choices=["project", "simple"], default="project",
                    help="project: post through agent/teams_sender.py with the channel, limits and counters of schedule.jobs.estimate_review (default). simple: the platform's own once-per-sprint sender")
    ap.add_argument("--channel", default="daily", help="with --sender simple only: the Teams channel from the team rules")
    a = ap.parse_args(argv)

    agent_bridge.agent()
    from agent.env import load_env
    load_env()
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", "story_estimate_invest_review.yaml"), encoding="utf-8")))
    errs = errs or validate(bp, reg)
    if errs:
        raise SystemExit("Blueprint invalid: " + "; ".join(errs))
    kw = {}
    if a.model:
        from llm_live import make_anthropic_llm
        kw["llm_fn"] = make_anthropic_llm(registry=reg)
    if a.post:
        rules_file = a.rules or os.path.join(agent_bridge.project_root(), "rules", f"{a.team}.yaml")
        rules = yaml.safe_load(open(rules_file, encoding="utf-8")) or {}
        if a.sender == "project":
            import project_sender
            job = ((rules.get("schedule") or {}).get("jobs") or {}).get("estimate_review") or {}
            if not job.get("channel"):
                raise SystemExit("schedule.jobs.estimate_review has no channel in the team rules")
            print(f"Posting through the project's sender: channel '{job['channel']}', at most {job.get('max_posts', 'unlimited')} post(s) per sprint (schedule.jobs.estimate_review).")
            kw["send_card_fn"] = project_sender.make_project_sender(rules, jira_base=os.environ.get("JIRA_BASE_URL", ""), manual=True)
        else:
            env_name = teams_card.webhook_env_for(rules, a.channel)
            if not os.environ.get(env_name):
                raise SystemExit(f"--post to the '{a.channel}' channel needs {env_name} in .env or the environment. It is not set.")
            print(f"Posting to the '{a.channel}' channel (webhook from {env_name}).")
            kw["send_card_fn"] = teams_card.make_teams_sender(os.path.join(HERE, "settings", f"sent_cards_{a.channel}.json"), url_env=env_name,
                                                              jira_base=os.environ.get("JIRA_BASE_URL", ""))
    ctx = Context(registry=reg, rules_path=a.rules, fetch_sprint_fn=make_live_fetch(), fetch_history_fn=make_live_history_fetch(), **kw)
    app = compile_app(bp, reg, IMPLS, ctx)
    try:
        out = _run(app, a)
    except Exception as e:                      # a model or Teams failure: say what failed, never print a key or address
        print(f"Stopped: {type(e).__name__}: {e}")
        return 1
    return _finish(app, out, a)


def _run(app, a):
    return app.invoke({"team": a.team, "board": a.board, "sprint_ref": a.sprint, "only_key": a.key, "preview": a.preview, "llm_checks": a.model},
                      {"configurable": {"thread_id": "live"}})


def _finish(app, out, a):
    from langgraph.types import Command
    cfg = {"configurable": {"thread_id": "live"}}
    pause = out.get("__interrupt__")
    if pause and pause[0].value.get("key") == "input_ok":
        print("Paused:", pause[0].value["prompt"])
        return 2
    print(out["report_md"])
    if a.teams_preview and out.get("card"):
        with open(a.teams_preview, "w", encoding="utf-8") as f:
            json.dump(teams_card.payload(out["card"], os.environ.get("JIRA_BASE_URL", "")), f, indent=1)
        print(f"\nTeams message written to {a.teams_preview}. Nothing was posted.")
    if not pause:
        return 0
    if not a.post:
        print("\nDry run: the card was not posted. Add --post to be asked whether to post it.")
        return 0
    who = input("\nPost this card to Teams? Type yes to post, anything else to stop: ").strip().lower()
    if who != "yes":
        app.invoke(Command(resume={"post_ok": False}), cfg)
        print("Not posted.")
        return 0
    by = input("Your name for the record: ").strip() or "unnamed"
    res = app.invoke(Command(resume={"post_ok": True, "by": by}), cfg)
    print("Teams:", res["posted"]["result"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
