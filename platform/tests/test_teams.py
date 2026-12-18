"""Offline tests of the Teams card sender with a fake HTTP post. Run: python tests/test_teams.py"""
import json, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
from langgraph.types import Command
import teams_card
from demo_estimate import build, Stand
from engine import compile_app
from impls import IMPLS
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

URL = "https://example.invalid/workflow/SECRET-TOKEN-123"
class Resp:
    def __init__(s, c): s.status_code = c
def fake(calls, code=202):
    def post(url, json=None, timeout=None):
        calls.append((url, json)); return Resp(code)
    return post
CARD = {"key": "25:estimate", "title": "Story review", "text": "2 of 6 stories have a gap.", "columns": ["Key", "Title", "Points now", "Points suggested", "INVEST gaps", "Remarks"],
        "rows": [["MF-501", "Add filter", "2", "8", "Small", "3 similar finished stories: MF-401 8 pts"]], "button_keys": ["MF-501"], "notes": ["note one"]}

def test_card():
    c = teams_card.adaptive_card(CARD, "https://x.atlassian.net")
    txt = json.dumps(c)
    check("card is an AdaptiveCard with title, text, one container per story", c["type"] == "AdaptiveCard" and c["body"][0]["text"] == "Story review" and sum(b["type"] == "Container" for b in c["body"]) == 1)
    check("facts carry points now, suggested and gaps", {"title": "Points suggested", "value": "8"} in c["body"][2]["items"][1]["facts"])
    check("jira button lists the keys", "key%20in%20%28MF-501%29" in c["actions"][0]["url"] or "MF-501" in c["actions"][0]["url"])
    check("no button without a jira address", "actions" not in teams_card.adaptive_card(CARD))
    long = dict(CARD, rows=[["MF-9", "t", "1", "-", "-", "x" * 2000]])
    check("a long remark is cut", len(teams_card.adaptive_card(long)["body"][2]["items"][2]["text"]) <= teams_card.MAX_REMARK)
    p = teams_card.payload(CARD)
    check("payload is a message with one adaptive card attachment", p["type"] == "message" and p["attachments"][0]["contentType"] == "application/vnd.microsoft.card.adaptive")

def test_send():
    d = tempfile.mkdtemp(); log = os.path.join(d, "sent.json"); calls = []
    send = teams_card.make_teams_sender(log, post=fake(calls), environ={"TEAMS_WORKFLOW_URL": URL})
    check("first send posts", send("25:estimate", CARD) == "posted" and len(calls) == 1 and calls[0][0] == URL)
    check("same key is refused, nothing sent", send("25:estimate", CARD) == "already posted" and len(calls) == 1)
    check("refusal survives a new sender (log on disk)", teams_card.make_teams_sender(log, post=fake(calls), environ={"TEAMS_WORKFLOW_URL": URL})("25:estimate", CARD) == "already posted" and len(calls) == 1)
    check("another key posts", send("26:estimate", CARD) == "posted" and len(calls) == 2)
    check("the log never holds the address", URL not in open(log).read() and "SECRET" not in open(log).read())

def test_failures():
    d = tempfile.mkdtemp(); log = os.path.join(d, "sent.json")
    def err(fn):
        try: fn(); return ""
        except Exception as e: return str(e)
    m = err(lambda: teams_card.make_teams_sender(log, post=fake([]), environ={})("k", CARD))
    check("missing address fails and names the variable", "TEAMS_WORKFLOW_URL" in m)
    m = err(lambda: teams_card.make_teams_sender(log, post=fake([], 400), environ={"TEAMS_WORKFLOW_URL": URL})("k", CARD))
    check("HTTP error fails, shows the code, not the address", "400" in m and "SECRET" not in m)
    check("a refused post is not logged as sent", not os.path.exists(log))
    def boom(url, json=None, timeout=None): raise ConnectionError("cannot reach " + url)
    m = err(lambda: teams_card.make_teams_sender(log, post=boom, environ={"TEAMS_WORKFLOW_URL": URL})("k", CARD))
    check("a network error hides the address", "SECRET" not in m and "ConnectionError" in m)
    huge = dict(CARD, rows=[["MF-%d" % i, "t", "1", "-", "-", "y" * 500] for i in range(80)])
    m = err(lambda: teams_card.make_teams_sender(log, post=fake([]), environ={"TEAMS_WORKFLOW_URL": URL})("k", huge))
    check("a card over the size limit is refused", "too large" in m)

def test_graph():
    d = tempfile.mkdtemp(); calls = []
    stand = Stand(); reg, bp, ctx, logs = build(stand)
    ctx._send_card = teams_card.make_teams_sender(os.path.join(d, "s.json"), post=fake(calls), environ={"TEAMS_WORKFLOW_URL": URL})
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "t"}}
    app.invoke({"team": "demo", "board": 1, "sprint_ref": "active", "llm_checks": False}, cfg)
    check("nothing is posted before approval", calls == [])
    out = app.invoke(Command(resume={"post_ok": True, "by": "Coach"}), cfg)
    check("after approval the graph posts one Adaptive Card", len(calls) == 1 and out["posted"]["result"] == "posted" and calls[0][1]["attachments"][0]["content"]["type"] == "AdaptiveCard")
    check("the card names stories, not people", "Dev A" not in json.dumps(calls[0][1]))

def test_runner():
    import builtins, types, run_estimate_live as R
    def go(answers, code=202):
        d = tempfile.mkdtemp(); calls = []
        stand = Stand(); reg, bp, ctx, logs = build(stand)
        ctx._send_card = teams_card.make_teams_sender(os.path.join(d, "s.json"), post=fake(calls, code), environ={"TEAMS_WORKFLOW_URL": URL})
        app = compile_app(bp, reg, IMPLS, ctx)
        a = types.SimpleNamespace(team="demo", board=1, sprint="active", key="", preview=False, model=False, post=True, teams_preview=os.path.join(d, "p.json"))
        it = iter(answers); old = builtins.input; builtins.input = lambda *_: next(it)
        try:
            out = R._run(app, a); rc = R._finish(app, out, a)
        finally:
            builtins.input = old
        return rc, calls, a
    rc, calls, a = go(["yes", "Coach"])
    check("typing yes posts one card and the preview file is written", rc == 0 and len(calls) == 1 and os.path.exists(a.teams_preview))
    rc, calls, a = go(["no"])
    check("anything but yes posts nothing", rc == 0 and calls == [])
    check("the preview file holds a message, not the address", URL not in open(a.teams_preview).read() and json.load(open(a.teams_preview))["type"] == "message")

def test_channel():
    rules = {"notifications": {"channels": {"weekly": {"webhook_env": "TEAMS_WEBHOOK_WEEKLY"}, "x": {}}}}
    check("channel resolves to the variable name from the rules", teams_card.webhook_env_for(rules, "weekly") == "TEAMS_WEBHOOK_WEEKLY")
    for ch, word in (("nope", "known: weekly, x"), ("x", "no webhook_env")):
        try: teams_card.webhook_env_for(rules, ch); m = ""
        except ValueError as e: m = str(e)
        check(f"channel '{ch}' is refused with a clear message", word in m)

for t in (test_channel, test_card, test_send, test_failures, test_graph, test_runner): t()
print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
