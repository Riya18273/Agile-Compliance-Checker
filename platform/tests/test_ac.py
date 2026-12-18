import copy
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import yaml

import demo_ac
from ac_impls import fingerprint, scenario_problems
from engine import compile_app, parse, validate
from impls import IMPLS
from langgraph.types import Command


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


def start(thread, **kw):
    reg, bp, ctx, logs = demo_ac.build(**kw)
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": thread}}
    return app, cfg, reg, bp, logs


GOOD_EDIT = [{"given": "an agent on the statements page", "when": "a month with no activity is chosen", "then": "an empty file with headers is offered", "negative": False},
             {"given": "an agent on the statements page", "when": "a future month is chosen", "then": "the export is refused with a message", "negative": True}]
BAD_EDIT = [{"given": "a", "when": "b", "then": "c", "negative": False}, {"given": "d", "when": "e", "then": "f", "negative": False}]


def review(approved, rejected=(), edits=None, by="PO Sam"):
    return Command(resume={"review_done": True, "by": by,
                           "patch": {"approved_keys": list(approved), "rejected_keys": list(rejected), "edited_drafts": edits or {}}})


def test_blueprint_and_safety():
    reg, bp, ctx, logs = demo_ac.build()
    check("blueprint validates against the registries", validate(bp, reg) == [])
    check("the append node is a side effect behind two gates", reg.node_types["jira_append_ac"]["side_effect"]
          and sum(1 for n in bp.nodes if reg.node_types[n.type].get("pauses")) == 2)
    bad = copy.deepcopy(yaml.safe_load(open(os.path.join(HERE, "blueprints", "acceptance_criteria_drafter.yaml"))))
    for e in bad["edges"]:
        if e["from"] == "check" and e.get("default"):
            e["to"] = "append"
    bp2, _ = parse(bad)
    check("a path that skips the gates is rejected", any("side effect" in e for e in validate(bp2, reg)))
    bp3, _ = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", "acceptance_criteria_drafter.yaml")).read().replace("allowed_projects: [MF]", "oops: [MF]")))
    check("allowed_projects is required config, not a default", any("oops" in e or "allowed_projects" in e for e in validate(bp3, reg)))


def test_find_and_draft():
    app, cfg, reg, bp, logs = start("f1")
    out = app.invoke({"team": "demo-squad", "board": 5}, cfg)
    q = out["draft_queue"]
    check("queue is ranked stories with no criteria, in rank order", q == ["MF-401", "MF-402", "MF-405", "MF-406", "MF-408", "XX-409", "MF-410"])
    check("stories with criteria, done stories and epics are not queued", not {"MF-403", "MF-404", "MF-407", "MF-411"} & set(q))
    check("the run is capped at max_drafts and the horizon", "MF-412" not in q and not {"MF-420", "MF-421"} & set(q))
    check("minimum scenarios comes from the Definition of Ready", out["min_scenarios"] == 2)
    check("the mid-tier model drafted, once", logs["models"] == [("draft_criteria", reg.model_for("drafter"))])
    check("a too-short draft is dropped with its reasons", "MF-402" in out["dropped_drafts"] and "MF-402" not in out["valid_drafts"])
    check("a story the model added on its own is ignored", "MF-999" not in out["valid_drafts"] and "MF-999" not in out["dropped_drafts"])
    check("every queued story has a description fingerprint", set(out["fingerprints"]) == set(q))
    check("nothing is read for a write or written before a person decides", not logs["jira"].reads and not logs["jira"].writes
          and out["__interrupt__"][0].value["key"] == "review_done")


def test_full_flow():
    app, cfg, reg, bp, logs = start("f2")
    jira = logs["jira"]
    app.invoke({"team": "demo-squad", "board": 5}, cfg)
    jira.issues["MF-408"].description += " (edited in Jira while the draft waited)"
    out = app.invoke(review(["MF-401", "MF-405", "MF-408", "XX-409", "MF-410", "MF-403"], ["MF-406"], {"MF-405": GOOD_EDIT}), cfg)
    plan = {p["key"]: p for p in out["write_plan"]}
    check("only the two clean approvals are planned", list(plan) == ["MF-401", "MF-405"])
    sk = out["skipped_writes"]
    check("changed description is skipped", "changed" in sk["MF-408"])
    check("a project that is not allowed is skipped", "not in the allowed projects" in sk["XX-409"])
    check("a story that already has the heading is skipped", "already has the heading" in sk["MF-410"])
    check("a key outside the queue is ignored", "MF-403" not in sk and "MF-403" not in plan)
    check("the rejected story is not planned", "MF-406" not in plan and "MF-406" not in sk)
    check("the person's edit replaces the model draft", any("future month" in l for l in plan["MF-405"]["lines"]))
    check("lines use Given/When/Then so the Definition of Ready counts them", all(l.startswith("Given ") and ", when " in l and ", then " in l for l in plan["MF-401"]["lines"]))
    check("the dry run wrote nothing and waits for its own gate", not jira.writes and out["__interrupt__"][0].value["key"] == "write_ok")
    check("who reviewed is recorded", out["review_done_by"] == "PO Sam")
    before = {k: jira.issues[k].description for k in ("MF-401", "MF-405")}
    out = app.invoke(Command(resume={"write_ok": True, "by": "PO Sam"}), cfg)
    check("two stories are written", sorted(k for k, _ in jira.writes) == ["MF-401", "MF-405"])
    check("append only: the original text is untouched", all(jira.issues[k].description.startswith(before[k]) for k in before))
    check("criteria sit under the heading", "\n\nAcceptance Criteria\nGiven " in jira.issues["MF-401"].description)
    check("report says what happened to each story",
          out["ac_results"] == {"MF-401": "written", "MF-402": "could not draft", "MF-405": "written", "MF-406": "rejected",
                                "MF-408": "skipped", "XX-409": "skipped", "MF-410": "skipped"})
    check("the report table is rendered", "| MF-402 |" in out["report_md"] and "could not draft" in out["report_md"])
    reg2, bp2, ctx2, _ = demo_ac.build(jira=jira)
    out2 = compile_app(bp2, reg2, IMPLS, ctx2).invoke({"team": "demo-squad", "board": 5}, {"configurable": {"thread_id": "again"}})
    check("running again does not queue stories that now have criteria", not {"MF-401", "MF-405"} & set(out2["draft_queue"]))


def test_declined_write():
    app, cfg, reg, bp, logs = start("f3")
    app.invoke({"team": "demo-squad", "board": 5}, cfg)
    app.invoke(review(["MF-401"]), cfg)
    out = app.invoke(Command(resume={"write_ok": False}), cfg)
    check("a declined write changes nothing", not logs["jira"].writes and out["ac_results"]["MF-401"] == "approved")
    check("the report says it was not written", "write was not approved" in out["report_md"])


def test_changed_after_plan():
    app, cfg, reg, bp, logs = start("f4")
    jira = logs["jira"]
    app.invoke({"team": "demo-squad", "board": 5}, cfg)
    app.invoke(review(["MF-401"]), cfg)
    jira.issues["MF-401"].description += " Changed after the write was planned."
    out = app.invoke(Command(resume={"write_ok": True}), cfg)
    check("the writer refuses a story that changed after the plan", not jira.writes and "description changed" in out["skipped_writes"]["MF-401"])


def test_edits_and_unclear():
    app, cfg, reg, bp, logs = start("f5")
    app.invoke({"team": "demo-squad", "board": 5}, cfg)
    out = app.invoke(review(["MF-401", "MF-405"], ["MF-405"], {"MF-401": BAD_EDIT}), cfg)
    check("an edit that fails the format check blocks that story", "format check" in out["skipped_writes"]["MF-401"] and "no negative case" in out["skipped_writes"]["MF-401"])
    check("approved and rejected together is unclear and not written", "MF-405" not in {p["key"] for p in out.get("write_plan", [])})
    check("nothing to write ends the run without the write gate", "__interrupt__" not in out and out["ac_results"]["MF-405"] == "skipped")


def test_pending_and_empty_cases():
    app, cfg, reg, bp, logs = start("f6")
    app.invoke({"team": "demo-squad", "board": 5}, cfg)
    out = app.invoke(review([]), cfg)
    check("no decision leaves drafts pending", out["ac_results"]["MF-401"] == "pending" and not logs["jira"].writes)

    jira = demo_ac.FakeJira()
    jira.issues = {}
    reg, bp, ctx, logs = demo_ac.build(jira=jira)
    out = compile_app(bp, reg, IMPLS, ctx).invoke({"team": "demo-squad", "board": 5}, {"configurable": {"thread_id": "e1"}})
    check("an empty backlog ends with a report and no model call", "No backlog stories" in out["report_md"] and not logs["models"])

    jira = demo_ac.FakeJira()
    jira.issues = {k: v for k, v in jira.issues.items() if k in ("MF-403", "MF-411")}
    reg, bp, ctx, logs = demo_ac.build(jira=jira)
    out = compile_app(bp, reg, IMPLS, ctx).invoke({"team": "demo-squad", "board": 5}, {"configurable": {"thread_id": "e2"}})
    check("nothing missing criteria: no model call, no gate", "No story in the horizon" in out["report_md"] and not logs["models"] and "__interrupt__" not in out)

    reg, bp, ctx, logs = demo_ac.build()
    out = compile_app(bp, reg, IMPLS, ctx).invoke({"team": "demo-squad", "board": 5, "already_drafted": ["MF-401", "MF-402"]}, {"configurable": {"thread_id": "e3"}})
    check("a story that already has a draft is not drafted again", not {"MF-401", "MF-402"} & set(out["draft_queue"]))


def test_model_misbehaviour():
    reg, bp, ctx, logs = demo_ac.build(llm=lambda m, t, p: "here are some criteria")
    try:
        compile_app(bp, reg, IMPLS, ctx).invoke({"team": "demo-squad", "board": 5}, {"configurable": {"thread_id": "m1"}})
        ok = False
    except ValueError as e:
        ok = "object or a list" in str(e)
    check("an answer in the wrong shape stops the run", ok)
    models = []
    llm = demo_ac.make_llm(models, {"MF-401": {"scenarios": [{"given": "x", "when": "y", "then": "z", "negative": False}] * 3}})
    reg, bp, ctx, logs = demo_ac.build(llm=llm)
    out = compile_app(bp, reg, IMPLS, ctx).invoke({"team": "demo-squad", "board": 5}, {"configurable": {"thread_id": "m2"}})
    check("repeated scenarios and no negative case are dropped, not repaired",
          any("repeats" in r for r in out["dropped_drafts"]["MF-401"]) and any("negative" in r for r in out["dropped_drafts"]["MF-401"]))


def test_no_writer_and_scenario_check():
    reg, bp, ctx, logs = demo_ac.build()
    ctx._jira_append = None
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "w1"}}
    app.invoke({"team": "demo-squad", "board": 5}, cfg)
    app.invoke(review(["MF-401"]), cfg)
    try:
        app.invoke(Command(resume={"write_ok": True}), cfg)
        ok = False
    except RuntimeError as e:
        ok = "no Jira writer" in str(e)
    check("approving a write with no writer configured fails loudly", ok)
    check("scenario check: string instead of list", scenario_problems("x", 2, True) == ["scenarios is not a list"])


if __name__ == "__main__":
    try:
        import agent_bridge
        agent_bridge.agent()
    except ImportError as e:
        raise SystemExit(f"SKIP: {e}")
    test_blueprint_and_safety()
    test_find_and_draft()
    test_full_flow()
    test_declined_write()
    test_changed_after_plan()
    test_edits_and_unclear()
    test_pending_and_empty_cases()
    test_model_misbehaviour()
    test_no_writer_and_scenario_check()
    print("ALL PASSED")
