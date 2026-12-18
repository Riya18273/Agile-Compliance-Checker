"""Offline tests: QA compliance checker. Run: python tests/test_qa.py
(needs the project's agent/: set AGENT_PROJECT_ROOT if platform/ is not inside the project)"""
import json, os, sys, tempfile
from datetime import date, timedelta
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import yaml
from langgraph.types import Command
import agent_bridge
import demo_ops, demo_qa
from demo_qa import QaStand, _i, _tests, GIVEN, ONE
from demo_ops import TODAY
from engine import Registry, compile_app, parse, validate
from impls import IMPLS
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

START = {"team": "demo-squad", "board": 5, "preview": False}
APPROVE = {"send_ok": True, "by": "QA Lead"}
RULES = os.path.join(os.path.dirname(HERE), "settings", "demo_ops_rules.yaml")

def rules_file(edit):
    d = yaml.safe_load(open(RULES)); edit(d)
    p = os.path.join(tempfile.mkdtemp(), "r.yaml"); yaml.safe_dump(d, open(p, "w")); return p

def run(decision=None, start=None, issues=None, stand=None, **kw):
    stand = stand or QaStand(issues=issues)
    reg, bp, ctx, logs = demo_qa.build_qa(stand=stand, **kw)
    app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "t"}}
    app.invoke(dict(START, **(start or {})), cfg)
    if decision is not None and app.get_state(cfg).next:
        app.invoke(Command(resume=decision), cfg)
    snap = app.get_state(cfg)
    return snap.values, snap, stand

def found(st, waived=False):
    return sorted((f["rule"], f["issue_key"], f["severity"]) for f in st["qa"]["findings"] if bool(f["waived"]) == waived)

def test_blueprint():
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "blueprints", "qa_compliance_checker.yaml"), encoding="utf-8")))
    check("qa_compliance_checker is valid", not errs and not validate(bp, reg))
    bad = bp.model_copy(deep=True)
    for e in bad.edges:
        if e.from_ == "report" and e.when is not None: e.to = "post"
    check("a path to the post step that skips the approval is refused", any("human" in x.lower() or "gate" in x.lower() for x in validate(bad, reg)))
    check("the three QA nodes are in the registry and none of them writes outside the run", all(k in reg.node_types for k in ("qa_compliance_checks", "build_qa_items", "render_qa_report"))
          and not any(reg.node_types[k].get("side_effect") for k in ("qa_compliance_checks", "build_qa_items", "render_qa_report")))

def test_findings():
    st, snap, stand = run()
    expect = [("qa_defect_no_repro", "MF-410", "warn"), ("qa_defect_unassigned", "MF-410", "warn"), ("qa_done_with_open_defect", "MF-404", "fail"),
              ("qa_done_with_open_test_subtasks", "MF-403", "fail"), ("qa_missing_test_subtasks", "MF-402", "fail"), ("qa_missing_test_subtasks", "MF-407", "fail"),
              ("qa_open_defect_at_sprint_end", "MF-410", "warn"), ("qa_open_defect_at_sprint_end", "MF-412", "warn"), ("qa_test_subtask_done_without_time", "MF-405-TCE", "warn"),
              ("qa_test_subtask_unassigned", "MF-402-TCC", "warn"), ("qa_testability_ac", "MF-405", "warn")]
    check("exactly the planted problems are found (worked out by hand from the demo sprint)", found(st) == sorted(expect))
    check("the compliant story MF-401 and the fine defect MF-411 have no finding", not any(f["issue_key"] in ("MF-401", "MF-401-TCC", "MF-401-TCE", "MF-411") for f in st["qa"]["findings"]))
    check("the verdict is fail, with 4 fails, 7 warnings, 1 waived", st["qa"]["verdict"] == "fail" and (st["qa"]["counts"]["fail"], st["qa"]["counts"]["warn"], st["qa"]["counts"]["waived"]) == (4, 7, 1))
    check("the checked sprint is the last completed one", st["qa"]["sprint"]["name"] == "Demo Sprint 24" and st["qa"]["scope"] == "last_closed")
    check("a story not done but missing test sub-tasks fails once the sprint is over (MF-407)", ("qa_missing_test_subtasks", "MF-407", "fail") in found(st))
    check("a story marked [NO-QA] is exempt, listed, and not counted as a finding", st["qa"]["exempt"] == ["MF-406"] and not any(f["issue_key"] == "MF-406" for f in st["qa"]["findings"]))
    check("a valid waiver hides nothing: the finding is kept and marked waived with its reason", found(st, waived=True) == [("qa_defect_untraced", "MF-412", "warn")]
          and "exploratory" in [f for f in st["qa"]["findings"] if f["waived"]][0]["waived"] and "MF-412 | warn | qa_defect_untraced" in st["report_md"] and "waived: Found" in st["report_md"])
    check("the summary counts what each check looked at (6 covered stories, 5 done, 3 defects, 9 test sub-tasks)", {s["rule"]: s["checked"] for s in st["qa"]["summary"]}
          ["qa_missing_test_subtasks"] == 6 and {s["rule"]: s["checked"] for s in st["qa"]["summary"]}["qa_done_with_open_defect"] == 5
          and {s["rule"]: s["checked"] for s in st["qa"]["summary"]}["qa_defect_no_repro"] == 3 and {s["rule"]: s["checked"] for s in st["qa"]["summary"]}["qa_test_subtask_unassigned"] == 9)
    it = st["items"][0]
    check("one card for the sprint, once per sprint, for the qa_compliance job", it["job"] == "qa_compliance" and it["key"] == "24" and "Demo Sprint 24" in it["title"])
    check("the card holds the open findings and not the waived one", len(it["tables"][0]["rows"]) == 11 and not any("MF-412 is not linked" in r[1] for r in it["tables"][0]["rows"]))
    blob = json.dumps(it) + st["report_md"]
    check("no person appears in the card or the report", not any(x in blob for x in ("Dev A", "QA 1", "QA 2")))
    check("the run pauses at the approval gate and nothing is posted yet", snap.next == ("send_gate",) and stand.calls == [])

def test_post():
    st, snap, stand = run(APPROVE)
    check("Approve posts once to the weekly channel through the project's sender", len(stand.calls) == 1 and st["sent"][0]["job"] == "qa_compliance" and "posted to the weekly channel" in st["sent"][0]["result"])
    check("the demo says nothing left the computer", "nothing left this computer" in st["sent"][0]["result"])
    card = json.dumps(stand.calls[0]["card"])
    check("the posted card carries the verdict and the findings", "QA compliance: Demo Sprint 24" in card and "FAIL" in card and "MF-404" in card)
    check("the counter is the project's: keyed by the sprint", "qa_compliance:24" in json.load(open(stand.state_path)))
    run(APPROVE, stand=stand); st2, _, _ = run(APPROVE, stand=stand)
    check("the same sprint is not posted twice", len(stand.calls) == 1 and "not due" in st2["sent"][0]["result"])
    st3, _, s3 = run({"send_ok": False})
    check("Reject posts nothing", s3.calls == [] and "sent" not in st3)
    secret = json.dumps(st, default=str) + open(stand.state_path).read()
    check("the webhook address is never in the state, the report or the counters", "DEMO-SECRET" not in secret)

def test_pass_and_edges():
    good = [_i("MF-401", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE")), *_tests("MF-401"), _i("MF-411", "Defect", "Done", "done", parent="MF-401")]
    st, snap, stand = run(issues=good)
    check("a compliant sprint passes, builds no card, and says so", st["qa"]["verdict"] == "pass" and st["items"] == [] and not snap.next and "pass" in " ".join(st["notes"]))
    st, snap, _ = run(issues=good, start={"preview": True})
    check("a preview builds the card even when nothing is found", len(st["items"]) == 1 and st["qa"]["verdict"] == "pass")
    p = rules_file(lambda d: d["qa"].update(post_when="always"))
    st, _, _ = run(issues=good, rules_path=p)
    check("qa.post_when: always posts a pass as well", len(st["items"]) == 1)
    st, snap, _ = run(stand=QaStand(sprint_error=True))
    check("a sprint that cannot be read is a problem, never 'no findings'", st["items"] == [] and not st["qa"]["ran"] and any("could not be read" in x and "HTTP 500" in x for x in st["problems"])
          and "verdict" not in st["qa"] and "Could not read" in st["report_md"] and not snap.next)
    st, snap, _ = run(stand=QaStand(no_sprint=True))
    check("no closed sprint: nothing is judged, and the note says why", st["items"] == [] and not st["qa"]["ran"] and "no closed sprint was read" in " ".join(st["notes"]))
    p = rules_file(lambda d: d["schedule"]["jobs"].pop("qa_compliance"))
    st, snap, _ = run(rules_path=p)
    check("job not set up: the report is complete, no gate, and the note names the setting", st["items"] == [] and "schedule.jobs.qa_compliance" in " ".join(st["notes"]) and st["qa"]["verdict"] == "fail" and not snap.next)
    p = rules_file(lambda d: d["qa"].update(scope="sideways"))
    try:
        run(rules_path=p); bad = False
    except Exception as e:
        bad = "qa.scope" in str(e)
    check("an unknown scope stops the run with a plain message", bad)

def test_settings():
    p = rules_file(lambda d: d["qa"].update(scope="active"))
    st, _, _ = run(rules_path=p)
    check("scope active checks the running sprint: the story without test sub-tasks is a warning, not a fail", st["qa"]["sprint"]["name"] == "Demo Sprint 25" and found(st)[:1] == [("qa_missing_test_subtasks", "MF-502", "warn")]
          and "(in progress)" in st["items"][0]["title"])
    p = rules_file(lambda d: d["qa"].update(disabled=["qa_testability_ac", "qa_defect_no_repro"]))
    st, _, _ = run(rules_path=p)
    check("a switched-off rule is not run and not in the summary", not any(f["rule"] in ("qa_testability_ac", "qa_defect_no_repro") for f in st["qa"]["findings"])
          and not any(s["rule"] in ("qa_testability_ac", "qa_defect_no_repro") for s in st["qa"]["summary"]))
    p = rules_file(lambda d: d.update(waivers=[{"rule": "qa_defect_untraced", "issue": "MF-412", "until": "2026-12-01", "reason": "old"}]))
    st, _, _ = run(rules_path=p)
    check("an expired waiver no longer waives", ("qa_defect_untraced", "MF-412", "warn") in found(st) and st["qa"]["counts"]["waived"] == 0)
    p = rules_file(lambda d: d["qa"].update(min_acceptance_criteria=4))
    st, _, _ = run(rules_path=p)
    check("the acceptance criteria minimum is a setting (4 now fails every story with 3)", sum(1 for f in st["qa"]["findings"] if f["rule"] == "qa_testability_ac") == 6)
    p = rules_file(lambda d: d["qa"].update(max_rows=3))
    st, _, _ = run(rules_path=p)
    check("the card shows at most max_rows findings and says how many there are", len(st["items"][0]["tables"][0]["rows"]) == 3 and "first 3 of 11" in st["items"][0]["text"] and st["report_md"].count("qa_testability_ac") >= 1)

def test_edge_cases():
    iss = [_i("MF-1", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE"), labels=["No-QA"]), _i("MF-2", "Story", ac=GIVEN, subtasks=("SDT",), labels=["no-qa"]),
           _i("MF-3", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE")), *_tests("MF-3")]
    st, _, _ = run(issues=iss)
    check("a no-qa label exempts a story, whatever its case", st["qa"]["exempt"] == ["MF-1", "MF-2"])
    check("2 of 3 stories exempt is over the limit and is a warning with no item key", ("qa_waiver_share", None, "warn") in found(st))
    iss = [_i("MF-4", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE"), links=[{"type": "Defect", "direction": "outward", "key": "BUG-9", "status_category": "indeterminate"}]), *_tests("MF-4")]
    st, _, _ = run(issues=iss)
    check("a link to a defect outside the sprint is not guessed at unless its link type is listed", not any(f["rule"] == "qa_done_with_open_defect" for f in st["qa"]["findings"]))
    p = rules_file(lambda d: d["qa"].update(defect_link_types=["Defect"]))
    st, _, _ = run(issues=iss, rules_path=p)
    check("with defect_link_types set, an open defect on a done story is a fail", ("qa_done_with_open_defect", "MF-4", "fail") in found(st))
    iss = [_i("MF-5", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE"))]
    st, _, _ = run(issues=iss)
    check("a test sub-task named on the story but not read is reported as 'could not be checked', not as passed", st["qa"]["cannot_check"] == ["MF-5"]
          and any(f["severity"] == "info" and f["issue_key"] == "MF-5" for f in st["qa"]["findings"]) and "Could not be checked" in st["report_md"] and st["qa"]["verdict"] == "pass")
    iss = [_i("MF-6", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE")), *_tests("MF-6", tce=("To Do", "new", "QA 1", 0))]
    st, _, _ = run(issues=iss)
    check("a done story with a not-started TCE is a fail", ("qa_done_with_open_test_subtasks", "MF-6", "fail") in found(st))
    iss = [_i("MF-8", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE"), links=[{"type": "Relates", "direction": "outward", "key": "MF-9", "status_category": "done"}]), *_tests("MF-8"),
           _i("MF-9", "Defect", "Done", "done", parent="MF-8")]
    st, _, _ = run(issues=iss)
    check("a done story linked to a defect that is already fixed is not a finding", st["qa"]["verdict"] == "pass" and not any(f["rule"] == "qa_done_with_open_defect" for f in st["qa"]["findings"]))
    st, _, _ = run(issues=[])
    check("an empty sprint is not a pass by silence: the note says nothing was there to check", "no items" in " ".join(st["notes"]))

def test_uses_project_code():
    checks = agent_bridge.module("checks")
    check("the exemption marker is the project's own function (a marker only counts inside brackets)", checks._exemption(_i("X", "Story", summary="ensure no QA regressions"), {"exempt_markers": ["no-qa"], "exempt_labels": ["no-qa"]}) is None
          and checks._exemption(_i("X", "Story", summary="[ NO_QA ] copy change"), {"exempt_markers": ["no-qa"], "exempt_labels": ["no-qa"]}))
    st, _, _ = run(issues=[_i("MF-7", "Story", summary="ensure no QA regressions", ac=GIVEN, subtasks=("SDT",))])
    check("plain words 'no QA' in a title do not exempt a story", st["qa"]["exempt"] == [] and ("qa_missing_test_subtasks", "MF-7", "fail") in found(st))

test_blueprint(); test_findings(); test_post(); test_pass_and_edges(); test_settings(); test_edge_cases(); test_uses_project_code()
print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
