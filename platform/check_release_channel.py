"""Checks the release channel's Teams address without printing it.
  python platform\\check_release_channel.py          shows safe facts about the address (never the address itself)
  python platform\\check_release_channel.py --send   also posts one harmless test card to the release channel
Prints only facts and the status of the answer."""
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agent_bridge

agent_bridge.agent()
from agent import rules as rules_mod
from agent import teams_sender as ts
from agent.env import load_env

load_env()
rules, source, _ = rules_mod.load_rules("m5r")
cfg = ((rules.get("notifications") or {}).get("channels") or {}).get("release") or {}
env = cfg.get("webhook_env", "")
print(f"Rules file: {os.path.basename(source)}. Release channel: {cfg.get('name', 'not defined')}. Setting name: {env or 'none'}")
print("Facts about the address:", ts.webhook_shape(os.environ.get(env or "-", "")))
if "--send" in sys.argv:
    for r in ts.send_tests(rules, "release", True, datetime.now().strftime("%Y-%m-%d %H:%M")):
        print(f"Test card: {r['status']}" + (f" ({r['detail']})" if r["detail"] else ""))
else:
    print("Nothing was sent. Add --send to post one harmless test card.")
