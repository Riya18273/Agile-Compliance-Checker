"""Offline tests: release documentation compliance and release overdue watch. Run: python tests/test_release.py"""
import copy, os, sys, tempfile
from datetime import date, timedelta
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import yaml
from langgraph.types import Command
import agent_bridge
from demo_release import Stand, build_docs, build_overdue, TODAY, versions
from engine import Registry, compile_app, parse, validate
from impls import IMPLS
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

START = {"team": "demo-squad", "project": "MF"}
def run(builder, decision=None, **kw):
    reg, bp, ctx, logs = builder(**kw)
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "t"}}
    app.invoke(dict(START), cfg)
    if decision is not None:
        app.invoke(Command(resume=decision), cfg)
    return app.get_state(cfg).values, app.get_state(cfg), logs, ctx

def test_blueprints():
    reg = Registry()
    for name in ("release_documentation_compliance", "release_overdue_watch"):
        bp, errs = parse(yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "blueprints", name + ".yaml"), encoding="utf-8")))
        check(f"{name} is valid", not errs and not validate(bp, reg))
    bp, _ = parse(yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "blueprints", "release_documentation_compliance.yaml"), encoding="utf-8")))
    bad = bp.model_copy(deep=True)
    for e in bad.edges:
        if e.from_ == "report" and e.when is not None: e.to = "send"
    check("a path to the send step that skips the approval is refused", any("human" in x.lower() or "gate" in x.lower() for x in validate(bad, reg)))

def test_docs_decisions():
    st, snap, logs, ctx = run(build_docs)
    acts = {a["version"]: a for a in st["actions"]}
    check("only released base versions inside the lookback window are checked", [d["version"] for d in st["docs"]] == ["5.1.8", "5.1.10", "5.1.11", "5.1.12"])
    check("a patch version and an old release are not checked", "5.1.8-Patch1" not in acts and "5.1.7" not in acts)
    check("all 10 present -> compliant", acts["5.1.8"]["action"] == "compliant" and acts["5.1.8"]["missing"] == 0)
    check("day 17 with gaps -> escalate", acts["5.1.10"]["action"] == "escalate" and acts["5.1.10"]["days"] == 17)
    check("day 14 with gaps -> reminder at the day 14 mark", acts["5.1.11"]["action"] == "reminder:14")
    check("day 5 -> nothing yet (grace period)", acts["5.1.12"]["action"] == "none")
    r = {d["version"]: {x["name"]: x["status"] for x in d["results"]} for d in st["docs"]}
    check("missing, empty and present are told apart", r["5.1.10"]["QA - App Security Reports"] == "missing" and r["5.1.10"]["Epic List"] == "empty"
          and r["5.1.10"]["High Level Design Document"] == "empty" and r["5.1.10"]["Network Architecture"] == "present")
    check("the unversioned Knowledge Base counts as present", all(x["Knowledge Base"] == "present" for x in r.values()))
    check("the run pauses at the approval gate, nothing sent yet", snap.next == ("send_gate",) and logs["stand"].sent == [])

def test_messages():
    st, _, logs, ctx = run(build_docs)
    m = {x["version"]: x for x in st["messages"]}
    check("two messages: a reminder and an escalation", set(m) == {"5.1.10", "5.1.11"})
    check("the reminder goes to the Scrum Master, the escalation to the Compliance Officer and Development Lead",
          m["5.1.11"]["roles"] == ["scrum_master"] and m["5.1.10"]["roles"] == ["compliance_officer", "development_lead"])
    t = m["5.1.11"]["text"]
    check("the reminder names the release, its date (clock start) and the missing documents", "5.1.11" in t and "2026-12-01" in t and "Release Notes" in t and "Low Level Design Documents" in t)
    check("the reminder links the index", "Index: https://example.atlassian.net" in t)
    check("the escalation names the workbook", "release_documents_MF_2026-12-15.xlsx" in m["5.1.10"]["text"])
    check("messages name releases and documents, never people", "@" not in " ".join(x["text"] for x in m.values()))
    check("the report names the clock start and the timeline", "The clock starts on the Jira release date" in st["report_md"])
    wb = st["workbook"]
    check("the Excel is written for the escalated release", wb.endswith("release_documents_MF_2026-12-15.xlsx") and os.path.exists(wb))
    try:
        import openpyxl
        w = openpyxl.load_workbook(wb)
        check("the Excel has the three sheets, and lists only the escalated release's gaps",
              w.sheetnames == ["Summary", "Missing documents", "All documents"] and w["Missing documents"].max_row == 5 and w["Summary"].max_row == 2)
    except ImportError:
        check("openpyxl missing in this sandbox: workbook sheets not inspected", True)

def test_send_once():
    st, snap, logs, ctx = run(build_docs, {"send_ok": True, "by": "Coach"})
    s = logs["stand"]
    check("after Approve both messages are sent, once each", len(s.sent) == 2 and {x["title"] for x in s.sent} == {m["title"] for m in st["messages"]})
    check("the escalation carries the Excel path; the reminder none", [x["attachment"] for x in s.sent if x["roles"] != ["scrum_master"]][0] == st["workbook"] and
          [x["attachment"] for x in s.sent if x["roles"] == ["scrum_master"]][0] is None)
    check("the approver is recorded", st["send_ok_by"] == "Coach")
    c = s.state["release_documents"]
    check("the counters record the day 14 mark (which also closes day 7) and the escalation", c["MF:5.1.11"]["reminders"] == [7, 14] and c["MF:5.1.10"]["escalated"] == "2026-12-15")
    st2, snap2, logs2, _ = run(lambda **kw: build_docs(stand=s, **kw))
    check("a second run sends nothing and does not even ask", logs2["stand"].sent == s.sent and not st2["messages"] and snap2.next == ())
    st3, _, _, _ = run(lambda **kw: build_docs(stand=s, today=TODAY + timedelta(days=3), **kw))
    a3 = {a["version"]: a["action"] for a in st3["actions"]}
    check("three days later: the day 8 release gets its day 7 reminder, the day 17 one is escalated, the already escalated one is left alone",
          a3 == {"5.1.8": "compliant", "5.1.10": "none", "5.1.11": "escalate", "5.1.12": "reminder:7"})

def test_reject_and_failure():
    st, snap, logs, _ = run(build_docs, {"send_ok": False, "by": "Coach"})
    check("Reject sends nothing and records nothing", logs["stand"].sent == [] and logs["stand"].state.get("release_documents", {}) == {})
    s = Stand(fail_after=1)
    reg, bp, ctx, logs = build_docs(stand=s); app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "f"}}
    app.invoke(dict(START), cfg)
    try: app.invoke(Command(resume={"send_ok": True}), cfg); err = ""
    except Exception as e: err = str(e)
    check("a failing send stops the run with the reason", "refused" in err)
    check("only the message that was sent is counted", len(s.sent) == 1 and sum(1 for k in s.state["release_documents"]) == 1)

def test_index_problems():
    st, snap, logs, _ = run(build_docs, stand=Stand(index_error=ConnectionError("timeout")))
    check("an unreadable index is reported, and no document is judged missing", not st["index_ok"] and not st.get("docs") and not st.get("messages") and "could not be read" in st["report_md"])
    check("no approval is asked when there is nothing to send", snap.next == ())
    st, _, _, _ = run(build_docs, stand=Stand(empty_index=True))
    check("an empty index is reported, not 10 missing documents", not st["index_ok"] and "empty or was not found" in st["report_md"] and not st.get("messages"))
    st, _, _, _ = run(build_docs, stand=Stand(only=["5.1.7", "5.1.8-Patch1"]))
    check("with no release to check the report says so", "nothing needs checking" in st["report_md"] and not st.get("index_pages"))

def test_waiver():
    def tweak(bp): pass
    reg, bp, ctx, logs = build_docs()
    rules_file = os.path.join(tempfile.mkdtemp(), "r.yaml")
    base = yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "settings", "demo_release_rules.yaml")))
    base["waivers"] = [{"rule": "release_documents_missing", "issue": "MF:5.1.11", "reason": "documents are with the auditor", "until": "2026-12-31"}]
    yaml.safe_dump(base, open(rules_file, "w")); ctx.rules_path = rules_file
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "w"}}
    app.invoke(dict(START), cfg); st = app.get_state(cfg).values
    a = {x["version"]: x for x in st["actions"]}
    check("a waiver stops the notification for that release and says why", a["5.1.11"]["action"] == "waived" and "auditor" in st["report_md"] and {m["version"] for m in st["messages"]} == {"5.1.10"})

def test_overdue():
    st, snap, logs, _ = run(build_overdue)
    f = {d["issue_key"]: d for d in st["findings"]}
    check("past-due unreleased versions are findings; released ones are not", set(f) == {"MF:5.0.9", "MF:5.2.0", "MF:5.2.1"})
    check("severity follows fail_after_days", f["MF:5.2.0"]["severity"] == "fail" and f["MF:5.2.1"]["severity"] == "warn")
    check("a waived release is reported, not notified", f["MF:5.0.9"]["waived"] and [d["issue_key"] for d in st["due"]] == ["MF:5.2.0", "MF:5.2.1"] and len(st["waived"]) == 1)
    check("the reminder lists the two due releases and leaves out the waived one", "5.2.0" in st["message"]["text"] and "5.2.1" in st["message"]["text"] and "5.0.9" not in st["message"]["text"])
    check("it pauses for approval before sending", snap.next == ("send_gate",) and logs["stand"].sent == [])
    checks = agent_bridge.agent()[0]; rules = agent_bridge.agent()[1].load_rules("demo-squad", path=os.path.join(os.path.dirname(HERE), "settings", "demo_release_rules.yaml"))[0]
    direct = checks.check_releases(versions("MF"), rules, TODAY)
    check("the findings equal a direct call of the project's check_releases", [d for d in st["findings"]] == [x.to_dict() for x in direct])
    st, _, logs, _ = run(build_overdue, {"send_ok": True, "by": "Coach"}); s = logs["stand"]
    check("Approve sends one reminder to the Scrum Master", len(s.sent) == 1 and s.sent[0]["roles"] == ["scrum_master"] and s.sent[0]["kind"] == "release_overdue")
    check("each notified release gets today's date in the record", s.state["release_overdue"] == {"MF:5.2.0": "2026-12-15", "MF:5.2.1": "2026-12-15"})
    st2, snap2, logs2, _ = run(lambda **kw: build_overdue(stand=s, **kw))
    check("the same day nothing is due again and no approval is asked", not st2["due"] and len(st2["recently_notified"]) == 2 and snap2.next == ())
    st3, snap3, _, _ = run(lambda **kw: build_overdue(stand=s, today=TODAY + timedelta(days=1), **kw))
    check("the next day (remind_every_days 1) both are due again", len(st3["due"]) == 2 and snap3.next == ("send_gate",))
    st4, _, logs4, _ = run(build_overdue, {"send_ok": False}); 
    check("Reject sends nothing and records nothing", logs4["stand"].sent == [] and logs4["stand"].state.get("release_overdue", {}) == {})
    st5, snap5, _, _ = run(build_overdue, stand=Stand(only=["5.1.8", "5.1.10"]))
    check("with nothing overdue the report says so and nothing waits", "No release is past" in st5["report_md"] and snap5.next == ())

def test_unconfigured_sender():
    reg, bp, ctx, logs = build_overdue(); ctx._send_notice = None
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "u"}}
    app.invoke(dict(START), cfg)
    try: app.invoke(Command(resume={"send_ok": True}), cfg); err = ""
    except Exception as e: err = str(e)
    check("without a configured sender the send step refuses to run", "no notice sender" in err)

def test_live_wiring():
    import live_jira, live_release, requests
    from pathlib import Path
    calls = []
    class C:
        def versions(self, project): calls.append(project); return versions(project)
    got = live_jira.make_live_versions_fetch(C())("MF")
    check("the live versions read asks the client for the project's versions", calls == ["MF"] and len(got) == 9)
    d = Path(tempfile.mkdtemp())
    paths = {"release_documents": d / "docs.json", "release_overdue": str(d / "overdue.json")}
    get, save, send = live_release.make_live_notice_io(paths)
    check("a new state starts empty", get("release_documents") == {} and get("release_overdue") == {})
    save("release_documents", {"MF:1": {"reminders": [7], "escalated": None}}); save("release_overdue", {"MF:2": "2026-12-15"})
    check("counters are stored and read back through the project's own state functions", get("release_documents")["MF:1"]["reminders"] == [7] and get("release_overdue") == {"MF:2": "2026-12-15"})
    posted = []
    class R:
        def __init__(s, c): s.status_code = c
        def raise_for_status(s):
            if s.status_code >= 400: raise requests.HTTPError(response=s)
    def post(url, json=None, timeout=None): posted.append((url, json)); return R(post.code)
    post.code = 200
    os.environ["RELEASE_NOTIFY_WEBHOOK_URL"] = "https://example.invalid/SECRET-HOOK"
    _, _, send = live_release.make_live_notice_io(paths, post=post)
    r = send("release_documents", {"title": "T", "text": "X", "key": "k"}, ["scrum_master"], "/tmp/x.xlsx")
    check("the message goes to the webhook as title and text only", posted == [("https://example.invalid/SECRET-HOOK", {"title": "T", "text": "X"})] and "attach it when forwarding" in r)
    post.code = 500
    try: send("release_overdue", {"title": "T", "text": "X"}, [], None); err = ""
    except Exception as e: err = str(e)
    check("a refused post reports the status and never the address", "500" in err and "SECRET" not in err)
    del os.environ["RELEASE_NOTIFY_WEBHOOK_URL"]
    os.environ["TEAMS_WEBHOOK_RELEASE"] = "https://example.invalid/RELEASE-CHANNEL"; posted.clear(); post.code = 200
    send("release_overdue", {"title": "T", "text": "X"}, [], None)
    check("with only the release channel set, the reminder goes to that channel as an adaptive card", len(posted) == 1 and posted[0][0] == "https://example.invalid/RELEASE-CHANNEL"
      and posted[0][1].get("type") == "message" and posted[0][1]["attachments"][0]["contentType"] == "application/vnd.microsoft.card.adaptive" and "X" in str(posted[0][1]))
    del os.environ["TEAMS_WEBHOOK_RELEASE"]
    try: send("release_overdue", {"title": "T", "text": "X"}, [], None); err = ""
    except Exception as e: err = str(e)
    check("a missing webhook variable is named", "RELEASE_NOTIFY_WEBHOOK_URL" in err)
    # a dry run must not be recorded as a reminder (it hid the real send the next time)
    import rel_impls
    saved = []
    class _C:
        def __init__(s, res): s.res = res
        def send_notice(s, *a): return s.res
        def notice_state(s, name): return {}
        def save_notice_state(s, name, st): saved.append(name)
        def today(s): return __import__("datetime").date(2026, 12, 18)
    _f = {"rule": "overdue_release", "severity": "fail", "issue_key": "M5R:1.0.0", "evidence": "e", "suggestion": "", "waived": None}
    rel_impls.send_overdue_notice({"due": [_f], "message": {"title": "T", "text": "X"}}, {}, _C("dry run: nothing was sent"), "x")
    check("a dry run of the overdue reminder is not saved as sent", saved == [])
    rel_impls.send_overdue_notice({"due": [_f], "message": {"title": "T", "text": "X"}}, {}, _C("sent"), "x")
    check("a real send of the overdue reminder is saved", saved == ["release_overdue"])
    # a manual send (posting ticked) overrides the reminder interval; a plain run keeps it
    import datetime as _dt
    _today = _dt.date(2026, 12, 18)
    class _C2:
        def __init__(s, manual): s.settings = {"manual_send": manual}
        def today(s): return _today
        def notice_state(s, name): return {"M5R:1.0.0": _today.isoformat()}
    _st = {"findings": [dict(_f)], "rules": {"release": {"remind_every_days": 1}}, "team": "t", "project": "M5R"}
    _plain = rel_impls.select_due_overdue(_st, {}, _C2(False), "x")
    _manual = rel_impls.select_due_overdue(_st, {}, _C2(True), "x")
    check("a plain run skips a release already reminded today", _plain["due"] == [])
    check("a manual send reminds again, whatever was sent today", len(_manual["due"]) == 1)
    import run_release_live
    for skill in ("docs", "overdue"):
        reg, bp, ctx = run_release_live.live_context(skill, send=False)
        check(f"the live {skill} context validates its blueprint and its dry sender sends nothing", bp.name.startswith("release_") and ctx.send_notice("k", {}, [], None).startswith("dry run"))

for t in (test_live_wiring, test_blueprints, test_docs_decisions, test_messages, test_send_once, test_reject_and_failure, test_index_problems, test_waiver, test_overdue, test_unconfigured_sender): t()
print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
