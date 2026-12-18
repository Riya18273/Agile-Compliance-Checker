"""Offline tests for the quarterly release planner blueprint. Run: python tests/test_planner.py"""
import copy
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from langgraph.types import Command

from demo_planner import build, load_settings
from engine import compile_app, validate
from impls import IMPLS
from release_impls import quarter_bounds


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


def start(thread, settings=None):
    reg, bp, ctx, logs = build(settings=settings)
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": thread}}
    return app, cfg, app.invoke({"quarter": "2027-Q1"}, cfg), logs, reg, bp


def test_calendar_matches_skill_table():
    from release_impls import cut_sprints
    from types import SimpleNamespace
    ctx = SimpleNamespace(settings=load_settings())
    expected = {"2027-Q1": (90, 6, 6), "2027-Q2": (91, 6, 7), "2027-Q3": (92, 6, 8), "2027-Q4": (92, 6, 8)}
    for q, (days, n, spare) in expected.items():
        s, e = quarter_bounds(q)
        rel = {"start": s.isoformat(), "end": e.isoformat(), "days": (e - s).days + 1}
        out = cut_sprints({"release": rel}, {}, ctx, None)
        check(f"{q}: {days} days, {n} sprints, {spare} spare", rel["days"] == days and len(out["sprints"]) == n and out["hardening"]["days"] == spare)
    s, e = quarter_bounds("2027-Q1")
    rel = {"start": s.isoformat(), "end": e.isoformat(), "days": 90}
    sp = cut_sprints({"release": rel}, {}, ctx, None)
    want = [("2027-01-01", "2027-01-14"), ("2027-01-15", "2027-01-28"), ("2027-01-29", "2027-02-11"),
            ("2027-02-12", "2027-02-25"), ("2027-02-26", "2027-03-11"), ("2027-03-12", "2027-03-25")]
    check("Q1 2027 sprint dates match the skill example", [(x["start"], x["end"]) for x in sp["sprints"]] == want)
    check("Q1 2027 hardening is 26 Mar to 31 Mar", (sp["hardening"]["start"], sp["hardening"]["end"]) == ("2027-03-26", "2027-03-31"))


def test_blueprint_valid():
    reg, bp, ctx, _ = build()
    check("planner blueprint validates", validate(bp, reg) == [])
    skip = copy.deepcopy(bp)
    skip.edges = [e for e in skip.edges if not (e.from_ == "scope_summary")]
    skip.edges.append(type(bp.edges[0]).model_validate({"from": "scope_summary", "to": "send_release", "default": True}))
    check("coach gate bypassed before Teams send rejected", any("without a human gate" in x for x in validate(skip, reg)))
    unbounded = copy.deepcopy(bp)
    for e in unbounded.edges:
        if e.from_ == "checks" and e.to == "select_scope":
            e.when.rule = "has_items"
            e.when.args = {"field": "scope_issues"}
    check("loop with a non-budget rule rejected", any("no budget" in x for x in validate(unbounded, reg)))
    bad_field = copy.deepcopy(bp)
    for e in bad_field.edges:
        if e.from_ == "capacity" and e.when:
            e.when.args = {"field": "nonexistent"}
    check("rule arg naming an undeclared state field rejected", any("not a state field" in x for x in validate(bad_field, reg)))
    nodecl = copy.deepcopy(bp)
    del nodecl.state["plan"]
    check("node using an undeclared state field rejected", any("not declared in state" in x for x in validate(nodecl, reg)))


def test_scope_and_checks():
    app, cfg, out, logs, reg, bp = start("t1")
    check("first pause is the coach dry run", out["__interrupt__"][0].value["key"] == "coach_ok")
    cap = out["capacity"]
    check("capacity = avg velocity x sprints x (1 - 15%)", abs(cap["total"] - round((20 + 23 + 21) / 3 * 6 * 0.85, 1)) < 0.11)
    check("enabler share set aside from capacity", abs(cap["enabler"] - cap["total"] * 0.10) < 0.1)
    by = {e["id"]: e for e in out["excluded"]}
    check("5a: story blocked by a not-ready story is moved out with the blocking key", "MF-199" in by["MF-140"]["reason"])
    check("5b: layer story whose counterpart is outside is moved out", by["MF-150"]["check"].startswith("5b"))
    check("5b: layer story with no counterpart is flagged, not dropped", [f["id"] for f in out["po_flags"]] == ["MF-152"] and "MF-152" in out["scope"])
    check("5c: incomplete epic does not ship", all(by[i]["check"].startswith("5c") for i in ("MF-141", "MF-142", "MF-143", "MF-144")))
    check("5c: slice-1 complete gives a working increment", any(r["epic"] == "Merchant payments" and r["status"] == "Working increment" for r in out["plan"]["coverage"]))
    check("5d: missing test sub-task moves the story out", by["MF-160"]["check"].startswith("5d"))
    check("5d: [NO-QA] story is waived and stays", out["waived"] == ["MF-161"] and "MF-161" in out["scope"])
    check("not-ready and unestimated stories are listed, not dropped", out["not_ready"][0]["id"] == "MF-199" and out["unestimated"] == ["MF-180"])
    check("enabler stories use their own pool", out["plan"]["enabler_points"] <= cap["enabler"])
    scope = out["scope"]
    pos = {s: i for i, s in enumerate(scope)}
    stories = {s["id"]: s for s in out["stories"]}
    check("no story is ahead of its blocker", all(pos[b] < pos[s] for s in scope for b in stories[s]["blocked_by"] if b in pos))
    check("points never exceed capacity", out["plan"]["points"] <= cap["total"])
    check("model summary does not change scope numbers", str(out["plan"]["points"]) in out["scope_summary"])
    check("summary used the drafter model, no sprint goals yet", logs["models"] == [("scope_summary", reg.model_for("drafter"))])


def test_missing_data_stops_and_asks():
    s = load_settings()
    s["enabler_capacity_pct"] = None
    app, cfg, out, logs, reg, bp = start("t2", s)
    check("missing enabler share pauses at the data gate", out["__interrupt__"][0].value["key"] == "data_ok")
    check("nothing is guessed: no scope, no capacity", "scope" not in out and "capacity" not in out)
    out = app.invoke(Command(resume={"data_ok": False}), cfg)
    check("run ends without a plan", "plan" not in out and not logs["sent"])


def run_to_po(thread):
    app, cfg, out, logs, reg, bp = start(thread)
    out = app.invoke(Command(resume={"coach_ok": True, "by": "Scrum coach"}), cfg)
    return app, cfg, out, logs


def test_gates_and_revision_loop():
    app, cfg, out, logs = run_to_po("t3")
    check("coach approval sends the plan to the PO (revision 1)", logs["sent"] == [("release_plan", 1)])
    check("pause is the PO gate and there is no sprint plan yet", out["__interrupt__"][0].value["key"] == "po_ok" and "sprint_plan" not in out)
    before = out["plan"]["points"]
    out = app.invoke(Command(resume={"po_ok": False, "feedback": "Compliance screening is not signed off.",
                                     "patch": {"pinned_out": ["MF-133"]}, "by": "PO"}), cfg)
    check("PO changes loop back to scope selection", out["__interrupt__"][0].value["key"] == "coach_ok")
    check("moving a story out cascades through the checks", out["plan"]["points"] != before and "MF-133" not in out["scope"]
          and not any(r["epic"] == "Cross-border remittance" for r in out["plan"]["coverage"]))
    check("nothing sent while revising", logs["sent"] == [("release_plan", 1)])
    out = app.invoke(Command(resume={"coach_ok": True, "by": "Scrum coach"}), cfg)
    check("changed plan goes out as revision 2", logs["sent"] == [("release_plan", 1), ("release_plan", 2)])
    out = app.invoke(Command(resume={"po_ok": True, "by": "PO"}), cfg)
    check("sprint plan exists only after PO approval", "sprint_plan" in out and out["po_ok"] is True)
    check("sprint goals came from the cheaper checker model", ("sprint_goals", "claude-haiku-5-5") in logs["models"])
    check("Jira still untouched before its own gate", not logs["jira"] and out["__interrupt__"][0].value["key"] == "sprint_ok")
    out = app.invoke(Command(resume={"sprint_ok": True, "by": "Scrum coach"}), cfg)
    check("sprint plan sent after coach approval", logs["sent"][-1] == ("sprint_plan", 1))
    check("Jira write waits for its own approval", out["__interrupt__"][0].value["key"] == "jira_ok" and not logs["jira"])
    out = app.invoke(Command(resume={"jira_ok": True, "by": "Release manager"}), cfg)
    check("release created in Jira after separate approval", logs["jira"] == ["R2027-Q1"] and "audit" in out)
    check("audit records who approved", out["audit"]["approvals"]["po"]["by"] == "PO" and out["audit"]["approvals"]["jira"]["by"] == "Release manager")


def test_sprint_rules():
    app, cfg, out, logs = run_to_po("t4")
    out = app.invoke(Command(resume={"po_ok": True, "by": "PO"}), cfg)
    sp = out["sprint_plan"]
    stories = {s["id"]: s for s in out["stories"]}
    where = {sid: r["n"] for r in sp["rows"] for sid in r["stories"]}
    check("every sprint is within velocity minus buffer", all(r["points"] <= r["capacity"] + 1e-9 for r in sp["rows"]))
    check("blockers sit in earlier sprints than the stories they block",
          all(where[b] < where[s] for s in where for b in stories[s]["blocked_by"] if b in where))
    check("all scope placed", not sp["unplaced"] and set(where) == set(out["scope"]))


def test_rejections_publish_nothing():
    app, cfg, out, logs, reg, bp = start("t5")
    out = app.invoke(Command(resume={"coach_ok": False, "by": "Scrum coach"}), cfg)
    check("coach rejection sends nothing", not logs["sent"] and "plan" in out and "sprint_plan" not in out)
    app, cfg, out, logs = run_to_po("t6")
    out = app.invoke(Command(resume={"po_ok": False, "by": "PO"}), cfg)
    check("PO silence-or-no with no feedback ends the run, no sprint plan", "sprint_plan" not in out and not logs["jira"])


def test_revision_budget():
    app, cfg, out, logs = run_to_po("t7")
    loops = 0
    for i in range(5):
        if out["__interrupt__"][0].value["key"] != "po_ok":
            out = app.invoke(Command(resume={"coach_ok": True, "by": "c"}), cfg)
            continue
        out = app.invoke(Command(resume={"po_ok": False, "feedback": f"change {i}", "by": "PO"}), cfg)
        loops += 1
        if "__interrupt__" not in out:
            break
    check("PO revisions are limited to the budget of 2", loops == 3 and "sprint_plan" not in out)


if __name__ == "__main__":
    test_calendar_matches_skill_table()
    test_blueprint_valid()
    test_scope_and_checks()
    test_missing_data_stops_and_asks()
    test_gates_and_revision_loop()
    test_sprint_rules()
    test_rejections_publish_nothing()
    test_revision_budget()
    print("ALL PASSED")
