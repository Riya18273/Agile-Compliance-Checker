"""Offline tests for the sprint planning compliance blueprint. Run: python tests/test_sprint.py

The checks are the project's own agent/checks.py, reached through agent_bridge. On your PC that is
the agent/ folder above platform/. These tests need it, so they stop with a clear message if it is missing.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import yaml
from langgraph.types import Command

import demo_sprint
from demo_sprint import TODAY, build, build_issues, build_sprint
from engine import compile_app, validate
from impls import IMPLS
from sprint_impls import issue_from_dict, issue_to_dict


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


def run(thread="s", **kw):
    reg, bp, ctx, logs = build(**kw)
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": thread}}
    out = app.invoke({"team": "demo-squad"}, cfg)
    return app, cfg, out, logs, reg, bp


def rules_file(extra):
    base = yaml.safe_load(open(os.path.join(HERE, "settings", "demo_rules.yaml"), encoding="utf-8"))
    base.update(extra)
    f = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8")
    yaml.safe_dump(base, f)
    f.close()
    return f.name


def test_blueprint_is_read_only_and_valid():
    reg, bp, ctx, _ = build()
    check("sprint blueprint validates", validate(bp, reg) == [])
    kinds = [reg.node_types[n.type] for n in bp.nodes]
    check("no node can change an external system", not any(k.get("side_effect") for k in kinds))


def test_uses_the_projects_own_checks():
    import agent_bridge
    checks, rules_mod, _ = agent_bridge.agent()
    app, cfg, out, logs, reg, bp = run("s1")
    rules, _, _ = rules_mod.load_rules("demo-squad", path=os.path.join(HERE, "settings", "demo_rules.yaml"))
    direct = checks.check_planning(build_sprint(), build_issues(), checks.velocity_average([30.0, 34.0, 32.0], 3), rules, TODAY)
    check("node findings equal agent.checks.check_planning called directly", out["findings"] == [f.to_dict() for f in direct])
    check("velocity average comes from agent.checks.velocity_average", out["velocity_avg"] == 32.0)
    check("issues survive the state round trip", issue_from_dict(issue_to_dict(build_issues()[8])) == build_issues()[8])


def test_findings():
    app, cfg, out, logs, reg, bp = run("s2")
    f = out["findings"]
    has = lambda rule, key=None: any(x["rule"] == rule and x["issue_key"] == key for x in f)
    check("no sprint goal fails", has("sprint_goal"))
    check("38 committed points over the 35.2 allowed fails capacity", has("capacity"))
    check("one acceptance criterion fails the Definition of Ready", has("dor_acceptance_criteria", "MF-303"))
    check("8 points is above the split threshold", has("story_too_large", "MF-304"))
    check("missing estimate and missing assignee are caught", has("dor_estimate", "MF-305") and has("dor_assignee", "MF-305"))
    check("blocked by an outside open issue fails", has("dependency_outside_sprint", "MF-308") and has("dor_open_question", "MF-308"))
    check("time logged before the sprint tag fails", has("dor_time_before_sprint", "MF-309"))
    check("4 points is off the agreed scale", has("estimate_scale", "MF-310"))
    check("the clean story has no findings", not any(x["issue_key"] == "MF-301" for x in f))
    w = {(x["rule"], x["issue_key"]): x["waived"] for x in f if x["waived"]}
    check("[NO-QA] story is shown as waived", "no-qa" in w[("dor_required_subtasks", "MF-306")])
    check("rules-file waiver is shown as waived", w[("dor_component", "MF-307")] == "platform ticket, no component exists for it")
    s = out["score"]
    check("verdict is fail and waived findings are not counted as fails", s["verdict"] == "fail" and s["waived"] == 2
          and s["fail"] == sum(1 for x in f if x["severity"] == "fail" and not x["waived"]))
    check("every finding names an issue or the sprint", "sprint 'Sprint 24'" in out["report_md"] and "MF-304" in out["report_md"])
    check("waived rows are listed after failures", out["report_md"].index("waived (") > out["report_md"].index("| fail |"))


def test_expired_waiver_is_not_applied():
    path = rules_file({"waivers": [{"rule": "dor_component", "issue": "MF-307", "reason": "old", "until": "2026-12-01"}]})
    app, cfg, out, logs, reg, bp = run("s3", rules_path=path)
    comp = [x for x in out["findings"] if x["rule"] == "dor_component"]
    check("a waiver past its date no longer waives", comp and comp[0]["waived"] is None)


def test_ac_branch_and_models():
    app, cfg, out, logs, reg, bp = run("s4")
    check("code queues only stories with enough criteria but no negative case", out["ac_review_queue"] == ["MF-302", "MF-306"])
    check("mid-tier model reviewed the queue", ("ac_review", "claude-sonnet-5-5") in logs["models"])
    check("small model worded the summary", ("coach_summary", "claude-haiku-5-5") in logs["models"])
    check("model advice is kept apart from findings", set(out["ac_review"]) == {"MF-302", "MF-306"}
          and not any(x["rule"] == "ac_review" for x in out["findings"]))
    os.environ["AGENT_MODEL_SMALL"] = "small-override"
    try:
        _, _, _, logs2, _, _ = run("s4b")
    finally:
        del os.environ["AGENT_MODEL_SMALL"]
    check("AGENT_MODEL_SMALL (the project's own setting) changes the small model", ("coach_summary", "small-override") in logs2["models"])
    check("the model cannot change the verdict", out["score"]["verdict"] == "fail" and out["score"]["fail"] == 12)


def test_clean_sprint_skips_the_model_review():
    def fetch(state):
        sp = build_sprint()
        sp.goal = "Customers can top up through an agent"
        return {"sprint": sp, "issues": build_issues()[:1], "points_history": [30.0, 34.0, 32.0]}
    app, cfg, out, logs, reg, bp = run("s5", fetch=fetch)
    check("clean sprint passes with no findings", out["score"]["verdict"] == "pass" and out["findings"] == [])
    check("no queue, so the mid-tier review is skipped", out["ac_review_queue"] == [] and not any(m[0] == "ac_review" for m in logs["models"]))


def test_missing_sprint_asks_instead_of_guessing():
    def fetch(state):
        return {"sprint": None, "issues": [], "points_history": []}
    app, cfg, out, logs, reg, bp = run("s6", fetch=fetch)
    check("no sprint pauses at the input gate", out["__interrupt__"][0].value["key"] == "input_ok")
    check("nothing is checked or reported", "findings" not in out and "report_md" not in out)
    out = app.invoke(Command(resume={"input_ok": False}), cfg)
    check("the run ends without a report", "report_md" not in out)


def test_unknown_dor_item_stops_the_run():
    path = rules_file({"story": {"definition_of_ready": ["persona_or_description", "made_up_item"]}})
    try:
        run("s7", rules_path=path)
        ok = False
    except ValueError as e:
        ok = "made_up_item" in str(e)
    check("an unknown Definition of Ready item stops the run, as agent.rules does", ok)


if __name__ == "__main__":
    try:
        import agent_bridge
        agent_bridge.agent()
    except ImportError as e:
        raise SystemExit(f"SKIP: {e}")
    test_blueprint_is_read_only_and_valid()
    test_uses_the_projects_own_checks()
    test_findings()
    test_expired_waiver_is_not_applied()
    test_ac_branch_and_models()
    test_clean_sprint_skips_the_model_review()
    test_missing_sprint_asks_instead_of_guessing()
    test_unknown_dor_item_stops_the_run()
    print("ALL PASSED")
