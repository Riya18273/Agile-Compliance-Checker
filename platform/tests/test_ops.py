"""Offline tests: sprint metrics, MoM action tracker, retro pending, SLA and linked ticket watch. Run: python tests/test_ops.py
(needs the project's agent/: set AGENT_PROJECT_ROOT if platform/ is not inside the project)"""
import json, os, sys, tempfile
from datetime import date, timedelta
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import yaml
from langgraph.types import Command
import agent_bridge
import demo_ops
from demo_ops import Stand, TODAY, FAKE_URL
from engine import Registry, compile_app, parse, validate
from impls import IMPLS
_ALL_CARDS = []
_orig_post = Stand.post
def _rec_post(self, url, json=None, timeout=None):
    _ALL_CARDS.append(json); return _orig_post(self, url, json=json, timeout=timeout)
Stand.post = _rec_post
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

START = {"metrics": {"team": "demo-squad", "board": 5, "preview": False}, "mom": {"team": "demo-squad", "preview": False},
         "retro": {"team": "demo-squad", "board": 5, "preview": False}, "sla": {"team": "demo-squad", "preview": False, "ticket_key": ""}}
BUILD = {"metrics": demo_ops.build_metrics, "mom": demo_ops.build_mom, "retro": demo_ops.build_retro, "sla": demo_ops.build_sla}

def run(skill, decision=None, start=None, **kw):
    reg, bp, ctx, logs = BUILD[skill](**kw)
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "t"}}
    app.invoke(dict(START[skill], **(start or {})), cfg)
    if decision is not None and app.get_state(cfg).next:
        app.invoke(Command(resume=decision), cfg)
    snap = app.get_state(cfg)
    return snap.values, snap, logs["stand"]
APPROVE = {"send_ok": True, "by": "Coach"}

def test_blueprints():
    reg = Registry()
    for name in ("sprint_metrics", "mom_action_tracker", "retro_pending", "sla_and_linked_ticket_watch"):
        bp, errs = parse(yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "blueprints", name + ".yaml"), encoding="utf-8")))
        check(f"{name} is valid", not errs and not validate(bp, reg))
        bad = bp.model_copy(deep=True)
        for e in bad.edges:
            if e.from_ == "report" and e.when is not None: e.to = "post"
        check(f"{name}: a path to the post step that skips the approval is refused", any("human" in x.lower() or "gate" in x.lower() for x in validate(bad, reg)))

def test_metrics():
    st, snap, stand = run("metrics")
    it = st["items"][0]
    rows = {r[0]: r[1:] for r in it["rows_table"]}
    check("the card is for the sprint just completed, keyed once per sprint", it["job"] == "sprint_metrics" and it["key"] == "24:metrics" and "Demo Sprint 24" in it["title"])
    check("committed 21, added 2, completed 10, carried over 13 (checked by hand)", [rows[k][2] for k in ("Committed points", "Added after the start (points)", "Completed points", "Carried over (points)")] == ["21", "2", "10", "13"])
    check("completion 10 of 23 = 43% and carry-over 57%", rows["Completion"][2] == "43%" and rows["Carried over"][2] == "57%")
    check("three sprints are shown side by side, oldest first", len(it["columns"]) == 5 and it["columns"][1:4] == ["10 Nov", "24 Nov", "08 Dec"])
    check("an item finished after the sprint was completed is carried over, not completed", rows["Carried over (points)"][2] == "13")
    check("a defect is counted as a defect, not as a story", rows["Defects in the sprint"][2] == "1" and rows["Stories completed"][2] == "2")
    t = it["text"]
    check("the lines under the table: carry-over against the limit, ageing, data gap, and the reminders", "57% against the agreed limit of 40%" in t and "older than 100 days" in t
          and "no estimate" in t and "Removal from a sprint is not measured" in t and "Team level only" in t)
    check("no person appears in the card", "Dev A" not in json.dumps(it))
    # the numbers are the project's own function, not a second copy
    metrics = agent_bridge.module("metrics"); sp, iss = demo_ops.sprints(), demo_ops.sprint_issues()
    rules = st["rules"]; direct = metrics.trend_rows([metrics.sprint_metrics(sp[i], iss[i], rules, TODAY) for i in (22, 23, 24)], rules)
    check("every row equals a direct call of the project's metrics code", [list(r) for r in direct] == it["rows_table"])
    check("the run pauses at the approval gate and nothing is posted yet", snap.next == ("send_gate",) and stand.calls == [])

def test_metrics_edges():
    st, snap, _ = run("metrics", today=date(2026, 12, 30))
    check("no sprint completed in the window: no card, and the note says why", st["items"] == [] and "last 7 days" in " ".join(st["notes"]) and not snap.next)
    st, snap, _ = run("metrics", today=date(2026, 12, 30), start={"preview": True})
    check("preview shows the latest closed sprint even when it is old", st["items"] and st["items"][0]["key"] == "24:metrics")
    p = os.path.join(tempfile.mkdtemp(), "r.yaml")
    d = yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "settings", "demo_ops_rules.yaml"))); d.pop("metrics"); yaml.safe_dump(d, open(p, "w"))
    st, snap, _ = run("metrics", rules_path=p)
    check("rules without a metrics block: nothing is built, and the note says so", st["items"] == [] and "no 'metrics' block" in " ".join(st["notes"]))
    st, snap, _ = run("metrics", stand=Stand(sprint_error=True))
    check("a sprint that cannot be read is reported and left out, never guessed", any("Demo Sprint 23" in p and "HTTP 500" in p for p in st["problems"]) and st["items"] and len(st["items"][0]["columns"]) == 4)
    check("the report says what could not be read", "Could not read" in st["report_md"])
    st, snap, stand = run("metrics", {"send_ok": False})
    check("Reject posts nothing", stand.calls == [] and "sent" not in st)

def test_metrics_post():
    st, snap, stand = run("metrics", APPROVE)
    check("Approve posts once to the weekly channel through the project's sender", len(stand.calls) == 1 and st["sent"][0]["job"] == "sprint_metrics" and "posted to the weekly channel" in st["sent"][0]["result"])
    check("the demo says nothing left the computer", "nothing left this computer" in st["sent"][0]["result"])
    card = json.dumps(stand.calls[0]["card"])
    check("the posted card carries the title and the table", "Sprint metrics: Demo Sprint 24" in card and "Committed points" in card)
    check("the counter is the project's: the key is recorded by sprint", "sprint_metrics:24:metrics" in json.load(open(stand.state_path)))
    _, _, _ = run("metrics", APPROVE, stand=stand)
    check("the same sprint is not posted twice", len(stand.calls) == 1)
    st2, _, _ = run("metrics", APPROVE, stand=stand)
    check("the second run reports 'not due', not 'posted'", "not due" in st2["sent"][0]["result"])
    secret = json.dumps({k: v for k, v in st.items()}, default=str) + open(stand.state_path).read()
    check("the webhook address is never in the state, the report or the counters", "DEMO-SECRET" not in secret)

def test_mom():
    st, snap, stand = run("mom")
    it = st["items"][0]
    tabs = {t["heading"]: t["rows"] for t in it["tables"]}
    check("one reminder with a table per meeting type", set(tabs) == {"Retro", "Refinement", "Show and Tell"} and it["job"] == "mom_action_tracker")
    ref = {r[0]: r for r in tabs["Refinement"]}
    check("a mentioned person is the owner, with the employee number and the licence note removed", any(r[2] == "Asha Rao" for r in tabs["Refinement"]) and "1325" not in json.dumps(it) and "Unlicensed" not in json.dumps(it))
    check("a first name written in the item is matched to someone on the page", ref["Ronak to confirm the API rate limits"][2] == "Ronak Shah")
    check("no mention gives 'Not mentioned', never a guess", tabs["Show and Tell"][0][2] == "Not mentioned" and ref["Ronak to confirm the API rate limits"][3] == "Not mentioned")
    check("a ticked task, an empty bullet and the Decisions section are not listed", "DoR checklist" not in json.dumps(it) and "Not an action item" not in json.dumps(it) and len(tabs["Refinement"]) == 2)
    check("an open task past its due date is marked overdue", any("(overdue)" in r[3] for r in tabs["Refinement"]) and any("(overdue)" in r[3] for r in tabs["Retro"]))
    check("2 of the 4 items are overdue in the summary", sorted(it["rows_table"]) == [["Refinement", 2, 1], ["Retro", 1, 1], ["Show and Tell", 1, 0]])
    check("nobody is counted or ranked: no per-person total anywhere", "per person" not in it["text"].lower() and all(len(r) == 3 for r in it["rows_table"]))
    check("the run pauses at the gate, nothing posted", snap.next == ("send_gate",) and stand.calls == [])

def test_mom_edges():
    st, snap, stand = run("mom", stand=Stand(minutes_error="HTTP 503 from Confluence"))
    check("an unreadable minutes folder is a problem, not 'no items'", st["items"] == [] and any("503" in p for p in st["problems"]) and "Could not read" in st["report_md"] and not snap.next)
    st, snap, stand = run("mom", APPROVE)
    check("Approve posts once to the weekly channel", len(stand.calls) == 1 and "weekly" in st["sent"][0]["result"])
    run("mom", APPROVE, stand=stand)
    check("a second run in the same week posts nothing", len(stand.calls) == 1)
    run("mom", APPROVE, stand=stand, today=TODAY + timedelta(days=7))
    check("a week later it is due again", len(stand.calls) == 2)

def test_retro():
    st, snap, stand = run("retro")
    it = st["items"][0]
    check("a completed sprint with no retro page gets the reminder", it["job"] == "retro_pending" and it["title"] == "Retro is pending: Demo Sprint 24" and it["key"] == "24")
    check("the card is a table with the sprint id, completion date and the date the retro is due by", it["columns"] == ["Sprint", "Completed", "Retro due by", "Status"]
          and it["row"][0] == "Demo Sprint 24 (id 24)" and it["row"][1] == "2026-12-09" and it["row"][2].endswith("2026-12-17"))
    note = " ".join(st["notes"])
    check("the dates searched and the newest retro page go to the report, with the dismiss command", "2026-12-05 to 2026-12-17" in note and "2026-11-25" in note and "agent.cli dismiss" in note and "retro_pending:24" in note)
    check("the folder's landing page is not mistaken for a retro", "2026-11-25" in note and "Sprint Retrospective' of 2026-12-12" not in note)
    check("the retro check reads sprints only, not their items", all(x["issues"] == [] for x in st["sprint_set"]["closed"]))
    st, snap, _ = run("retro", stand=Stand(retro_held=True))
    check("a retro page inside the window stops the reminder", st["items"] == [] and not snap.next)
    st, snap, _ = run("retro", stand=Stand(dismissed={"items": {"retro_pending:24": {"date": "2026-12-14", "reason": "held on a call"}}}))
    check("a dismissed reminder is not built", st["items"] == [])
    st, snap, _ = run("retro", stand=Stand(dismissed={"items": {"retro_pending:24": {"date": "2026-12-14", "reason": "x"}}}), start={"preview": True})
    check("a preview still shows a dismissed reminder", len(st["items"]) == 1)
    st, snap, _ = run("retro", stand=Stand(minutes_error="HTTP 500"))
    check("an unreadable minutes folder is a problem and no reminder, never 'no retro'", st["items"] == [] and any("500" in p for p in st["problems"]) and "Retro is pending" not in st["report_md"])
    st, snap, _ = run("retro", today=date(2026, 12, 20))
    check("past the 8-day window the reminder stops", st["items"] == [])

def test_retro_ladder():
    st, snap, stand = run("retro", APPROVE)
    check("approve posts to the daily channel", len(stand.calls) == 1 and "daily" in st["sent"][0]["result"])
    run("retro", APPROVE, stand=stand)
    check("not twice on the same day", len(stand.calls) == 1)
    run("retro", APPROVE, stand=stand, today=TODAY + timedelta(days=1))
    check("posted again the next working day until a retro page exists", len(stand.calls) == 2)

def test_sla():
    st, snap, stand = run("sla")
    sla = [i for i in st["items"] if i["job"] == "sla_breach_watch"]
    keys = [i["row"][0] for i in sla]
    check("SLA rows: due or elapsed today first, then breached, then at risk", keys == ["MFSD-202", "MFSD-203", "MFSD-201", "MFSD-206"])
    check("a paused clock, a ticket with no SLA, and a dismissed ticket are not listed", not any(k in json.dumps(sla) for k in ("MFSD-204", "MFSD-205", "MFSD-207")))
    byk = {i["row"][0]: i["row"] for i in sla}
    check("the evidence is Jira's clock: hours over the goal, and the time it elapsed today", "30 h over the 8 h goal" in byk["MFSD-201"][5] and "Elapsed today 08:15" in byk["MFSD-202"][6] and "Due today 17:30" in byk["MFSD-203"][6])
    check("the linked development ticket is shown with its type and status", "MFSL4-10 (Bug, In Progress)" in byk["MFSD-201"][7])
    closed = [i for i in st["items"] if i["job"] == "closed_ticket_open_link"]
    check("closed list: only tickets closed with the paired development ticket still open", [i["row"][0] for i in closed] == ["MFSD-90", "MFSD-95"])
    check("'Dev. Done' without a resolution still counts as open (the team's rule)", "MFSL4-77" in closed[1]["row"][3])
    check("resolved, no link, outside the window and the wrong pair are left out", not any(k in json.dumps(closed) for k in ("MFSD-91", "MFSD-92", "MFSD-93", "MFSD-94")))
    check("no person (assignee or reporter) appears in either card", "assignee" not in json.dumps(st["items"]).lower() and "reporter" not in json.dumps(st["items"]).lower())
    check("the run report says how many tickets were checked", "7 open service desk tickets checked" in " ".join(st["notes"]))
    direct = agent_bridge.module("service_desk"); o, c = demo_ops.tickets()
    check("the SLA rows equal a direct call of the project's service_desk code", [r["ticket"].key for r in direct.sla_rows([t for t in o if t.key != "MFSD-207"], direct.config(st["rules"]), TODAY)] == keys)
    check("the run pauses at the gate, nothing posted", snap.next == ("send_gate",) and stand.calls == [])
    st, _, _ = run("sla", start={"preview": True})
    check("a preview includes the dismissed ticket", "MFSD-207" in json.dumps(st["items"]))
    st, _, _ = run("sla", start={"ticket_key": "MFSD-201"})
    check("--key limits the run to one ticket", [i["row"][0] for i in st["items"]] == ["MFSD-201"])

def test_sla_edges():
    st, snap, stand = run("sla", stand=Stand(desk_error="HTTP 401 from Jira"))
    check("an unreadable desk is reported and never treated as 'no breaches'", st["items"] == [] and "could not be read" in " ".join(st["notes"]) and "No ticket was judged breached or clean" in " ".join(st["notes"]) and not snap.next)
    st, snap, stand = run("sla", APPROVE)
    check("approve posts the SLA card to the daily channel and the closed list to the weekly channel", len(stand.calls) == 2 and sorted(r["job"] for r in st["sent"]) == ["closed_ticket_open_link", "sla_breach_watch"])
    card = json.dumps([c["card"] for c in stand.calls])
    check("the SLA rows were grouped into one table card", card.count("MFSD-202") == 1 and "MFSD-90" in card)
    run("sla", APPROVE, stand=stand)
    check("the same day nothing is posted twice", len(stand.calls) == 2)
    run("sla", APPROVE, stand=stand, today=TODAY + timedelta(days=1))
    check("the next day only the daily SLA list repeats; the weekly list waits", len(stand.calls) == 3)
    check("the webhook address is not in the counters", "DEMO-SECRET" not in open(stand.state_path).read())

def test_manual_send():
    import live_ops
    from pathlib import Path
    rules = yaml.safe_load(open(os.path.join(agent_bridge.project_root(), "rules", "m5r.yaml"), encoding="utf-8"))
    os.environ["TEAMS_WEBHOOK_WEEKLY"] = "https://example.invalid/weekly"
    class R:
        status_code = 202
        def raise_for_status(s): pass
    calls = []
    post = lambda url, json=None, timeout=None: (calls.append(url), R())[1]
    d = Path(tempfile.mkdtemp()) / "s.json"
    item = {"job": "sprint_metrics", "key": "25", "title": "Scorecard", "text": "t", "columns": [], "row": None, "rows_table": []}
    plain = live_ops.make_item_poster(today_fn=lambda: date(2026, 12, 15), post=post, state_path=d)
    manual = live_ops.make_item_poster(today_fn=lambda: date(2026, 12, 19), post=post, state_path=d, manual=True)
    plain([item], rules)
    check("a plain run does not post the same item twice", plain([item], rules)[0]["result"].startswith("not due") and len(calls) == 1)
    check("a manual send posts it again, even on a non-working day", manual([item], rules)[0]["result"].startswith("posted") and len(calls) == 2)

def test_card_tables_readable():
    """Every table the agents posted in this run: no column is narrower than its longest word (up to 12 characters), so Teams never breaks a word letter by letter."""
    tables = [b for c in _ALL_CARDS if c for a in c["attachments"] for b in a["content"]["body"] if b.get("type") == "Table"]
    bad = []
    for tb in tables:
        for i, col in enumerate(tb["columns"]):
            words = [w for row in tb["rows"] for w in str(row["cells"][i]["items"][0]["text"] if "items" in row["cells"][i] else row["cells"][i].get("text", "")).split()]
            if col["width"] < min(max((len(w) for w in words), default=1), 12):
                bad.append((i, col["width"], words[:3]))
    check(f"all {len(tables)} posted tables give every column room for its longest word", len(tables) >= 3 and not bad)

for t in (test_manual_send, test_blueprints, test_metrics, test_metrics_edges, test_metrics_post, test_mom, test_mom_edges, test_retro, test_retro_ladder, test_sla, test_sla_edges):
    t()
test_card_tables_readable()
print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
