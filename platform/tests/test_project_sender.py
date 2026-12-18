"""Offline tests: the platform card posted through the project's own sender (agent/teams_sender.py) with a fake HTTP post.
Run: python tests/test_project_sender.py  (needs the project's agent/ and rules/m5r.yaml: set AGENT_PROJECT_ROOT if platform/ is not inside the project)"""
import json, os, sys, tempfile
from datetime import date
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import yaml
from langgraph.types import Command
import agent_bridge, project_sender
from demo_estimate import build, Stand
from engine import compile_app
from impls import IMPLS
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

URL = "https://example.invalid/hook/SECRET-SIG-999"
RULES = yaml.safe_load(open(os.path.join(agent_bridge.project_root(), "rules", "m5r.yaml"), encoding="utf-8"))
TUE, SAT = date(2026, 12, 15), date(2026, 12, 19)
class Resp:
    def __init__(s, c=202): s.status_code = c
    def raise_for_status(s):
        import requests
        if s.status_code >= 400: raise requests.HTTPError(response=s)
def fake(calls, code=202):
    def post(url, json=None, timeout=None):
        calls.append((url, json)); return Resp(code)
    return post
CARD = {"key": "25:estimate", "title": "Story review at sprint start: Sprint 25", "text": "2 of 6 stories have a gap.",
        "columns": ["Key", "Title", "Points now", "Points suggested", "INVEST gaps", "Remarks"],
        "rows": [["MF-501", "Add filter", "2", "8", "Small", "3 similar finished stories"], ["MF-502", "Reverse payment", "5", "-", "Testable", "x"]],
        "button_keys": ["MF-501", "MF-502"], "notes": []}
os.environ["TEAMS_WEBHOOK_DAILY"] = URL

def sender(calls, day=TUE, code=202, state=None):
    return project_sender.make_project_sender(RULES, "https://x.atlassian.net", today_fn=lambda: day, post=fake(calls, code), state_path=state)

def test_item():
    it = project_sender.card_to_item(CARD, "https://x.atlassian.net")
    check("the key maps to the project's own key for the same sprint", it["key"] == "25:invest" and it["job"] == "estimate_review")
    check("rows and widths carry over", len(it["rows_table"]) == 2 and len(it["widths"]) == 6)
    check("button opens the stories in Jira (https only)", it["actions"][0]["url"].startswith("https://x.atlassian.net/issues/?jql="))
    check("no button without an https Jira address", "actions" not in project_sender.card_to_item(CARD, "http://x"))

def test_send():
    d = Path(tempfile.mkdtemp()) / "teams_posts.json"; calls = []
    s = sender(calls, state=d)
    r = s("25:estimate", CARD)
    check("posts once, to the channel the rules name for estimate_review", r == "posted to the daily channel" and len(calls) == 1 and calls[0][0] == URL)
    c = calls[0][1]
    check("the message is the project's Adaptive Card with a table", c["attachments"][0]["content"]["type"] == "AdaptiveCard" and "MF-501" in json.dumps(c))
    st = json.loads(d.read_text())
    check("the counter is written under the project's key", st["estimate_review:25:invest"]["posts"][0]["channel"] == "daily")
    check("the state file never holds the address", "SECRET" not in d.read_text())
    r2 = s("25:estimate", CARD)
    check("a second run of the same sprint posts nothing (max_posts 1)", r2.startswith("not due") and len(calls) == 1)
    check("a different sprint posts", sender(calls, state=d)("26:estimate", dict(CARD, key="26:estimate")).startswith("posted") and len(calls) == 2)

def test_project_record_shared():
    d = Path(tempfile.mkdtemp()) / "teams_posts.json"; calls = []
    d.write_text(json.dumps({"estimate_review:25:invest": {"first": "2026-12-15", "posts": [{"stage": 0, "channel": "daily", "date": "2026-12-15"}]}}))
    check("a sprint the project's own runner already posted is not posted again", sender(calls, state=d)("25:estimate", CARD).startswith("not due") and calls == [])

def test_rules():
    d = Path(tempfile.mkdtemp()) / "t.json"; calls = []
    check("not posted on a non-working day", sender(calls, day=SAT, state=d)("25:estimate", CARD).startswith("not due") and calls == [])

def test_manual():
    d = Path(tempfile.mkdtemp()) / "teams_posts.json"; calls = []
    d.write_text(json.dumps({"estimate_review:25:invest": {"first": "2026-12-15", "posts": [{"stage": 0, "channel": "daily", "date": "2026-12-15"}]}}))
    man = project_sender.make_project_sender(RULES, "https://x.atlassian.net", today_fn=lambda: SAT, post=fake(calls), state_path=d, manual=True)
    r = man("25:estimate", CARD)
    check("a manual send posts a sprint that was already posted, on a non-working day", r == "posted to the daily channel" and len(calls) == 1)
    check("a manual send never goes to the escalation channel", all(URL == c[0] for c in calls))
    check("the manual post is recorded in the counters", len(json.loads(d.read_text())["estimate_review:25:invest"]["posts"]) == 2)
    check("a plain run of the same sprint still posts nothing", sender([], day=TUE, state=d)("25:estimate", CARD).startswith("not due"))

def test_widths():
    import live_ops
    w = live_ops.auto_widths(CARD["columns"], CARD["rows"])
    longest = [max(len(x) for x in [h] + [r[i] for r in CARD["rows"]]) for i, h in enumerate(CARD["columns"])]
    check("a column is never narrower than its longest word, so no header breaks letter by letter",
          len(w) == 6 and all(w[i] >= min(max(len(t) for t in (CARD["columns"][i] + " " + " ".join(r[i] for r in CARD["rows"])).split()), 12) for i in range(6)))
    check("every column has at least a minimum width", min(w) >= 4)
    calls = []
    d = Path(tempfile.mkdtemp()) / "t.json"
    sender(calls, state=d)("25:estimate", CARD)
    cols = calls[0][1]["attachments"][0]["content"]["body"][-1]["columns"] if calls[0][1]["attachments"][0]["content"]["body"][-1].get("type") == "Table" else []
    tbl = [b for b in calls[0][1]["attachments"][0]["content"]["body"] if b.get("type") == "Table"][0]
    check("the posted table carries those widths", [c["width"] for c in tbl["columns"]] == w)

def test_failures():
    d = Path(tempfile.mkdtemp()) / "t.json"; calls = []
    def err(fn):
        try: fn(); return ""
        except Exception as e: return str(e)
    m = err(lambda: sender(calls, code=400, state=d)("25:estimate", CARD))
    check("an HTTP error is reported with the status and not the address", "failed (400)" in m and "SECRET" not in m)
    check("a failed post is not counted", "estimate_review:25:invest" not in (json.loads(d.read_text()) if d.exists() else {}))
    saved = os.environ.pop("TEAMS_WEBHOOK_DAILY")
    try:
        m = err(lambda: sender(calls, state=d)("25:estimate", CARD))
    finally:
        os.environ["TEAMS_WEBHOOK_DAILY"] = saved
    check("a missing webhook variable names the variable", "TEAMS_WEBHOOK_DAILY" in m and "not set" in m)

def test_graph():
    d = Path(tempfile.mkdtemp()) / "t.json"; calls = []
    stand = Stand(); reg, bp, ctx, logs = build(stand)
    ctx._send_card = sender(calls, state=d)
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "p"}}
    app.invoke({"team": "demo", "board": 1, "sprint_ref": "active", "llm_checks": False}, cfg)
    check("nothing is posted before approval", calls == [])
    out = app.invoke(Command(resume={"post_ok": True, "by": "Coach"}), cfg)
    check("after approval the graph posts through the project's sender", len(calls) == 1 and out["posted"]["result"] == "posted to the daily channel")
    check("the post names stories, not people", "Dev A" not in json.dumps(calls[0][1]))

for t in (test_item, test_send, test_project_record_shared, test_rules, test_manual, test_widths, test_failures, test_graph): t()
print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
