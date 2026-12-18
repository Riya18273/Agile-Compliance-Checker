"""Offline tests for the blueprint engine. Run: python tests/test_engine.py"""
import copy
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import yaml
from langgraph.types import Command

from engine import Blueprint, Registry, compile_app, parse, validate
from impls import IMPLS, Context
from nl import generate_blueprint

REG = Registry()
FRS = yaml.safe_load(open(os.path.join(HERE, "blueprints", "frs_to_stories.yaml"), encoding="utf-8"))
PDD_FULL = ("Purpose: e-money. Scope: wallet. Actors: agent. Functional requirements: FR-1. "
            "Business rules: limits. Non-functional requirements: audit. Assumptions: A1. Dependencies: none.")
PDD_PARTIAL = "Purpose: e-money. Actors: agent. Functional requirements: FR-1."


def blueprint(data):
    bp, errs = parse(data)
    assert not errs, errs
    return bp


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


def fake_draft_factory(log):
    """First draft lacks a negative case; a rewrite (with failures) adds it."""
    def draft(model, state):
        log.append((model, bool(state.get("check_failures"))))
        base = {"id": "US-005", "title": "Agent adds e-money with an OTP", "persona": "Agent",
                "points": 5, "depends": [], "pdd_ref": "PDD v1.10"}
        happy = {"tag": "happy", "text": "Given a valid agent, when the OTP is correct, then the wallet is credited."}
        rule = {"tag": "rule", "text": "Given a limit, when the amount is above it, then it is rejected."}
        neg = {"tag": "negative", "text": "Given a wrong OTP, when submitted, then no balance changes."}
        base["criteria"] = [happy, neg, rule] if state.get("check_failures") else [happy, rule, rule]
        return [base]
    return draft


def _llm(draft):
    """Adapts the old (model, state) fake to the generic llm_fn(model, task, payload)."""
    return lambda model, task, payload: draft(model, payload)


def test_registry_and_frs_valid():
    bp = blueprint(FRS)
    check("FRS blueprint validates against registry", validate(bp, REG) == [])


def test_rejections():
    base = copy.deepcopy(FRS)

    bad = copy.deepcopy(base); bad["nodes"].append({"id": "x_node", "type": "send_email"})
    check("unknown node type rejected", any("unknown node type" in e for e in validate(blueprint(bad), REG)))

    bad = copy.deepcopy(base); bad["edges"] = [e for e in bad["edges"] if e.get("default") is not True or e["from"] != "template"]
    check("node without default edge rejected", any("exactly one default" in e for e in validate(blueprint(bad), REG)))

    bad = copy.deepcopy(base)
    # Bypass the publish gate: criteria goes straight to publish.
    bad["edges"] = [e for e in bad["edges"] if not (e["from"] == "criteria" and e["to"] == "publish_gate")]
    bad["edges"].append({"from": "criteria", "to": "publish", "default": True})
    check("side effect reached without a gate rejected",
          any("without a human gate" in e for e in validate(blueprint(bad), REG)))

    bad = copy.deepcopy(base)
    bad["edges"] = [e for e in bad["edges"] if not (e["from"] == "criteria" and e["to"] == "write")] + [{"from": "criteria", "to": "write", "when": {"rule": "no_missing_parts"}}]
    check("loop without budget rejected", any("no budget" in e for e in validate(blueprint(bad), REG)))

    bad = copy.deepcopy(base)
    bad["edges"][2]["when"]["rule"] = "made_up_rule"
    check("unknown rule rejected", any("unknown rule" in e for e in validate(blueprint(bad), REG)))

    bad = copy.deepcopy(base)
    bad["nodes"][1]["params"]["colour"] = "red"
    check("param not in registry rejected", any("not allowed" in e for e in validate(blueprint(bad), REG)))

    bad = copy.deepcopy(base)
    del bad["nodes"][1]["params"]["sections"]
    check("missing required param rejected", any("missing required param" in e for e in validate(blueprint(bad), REG)))


def test_full_run_through_gates_and_loop():
    log = []
    ctx = Context(pdd_text=PDD_FULL, llm_fn=_llm(fake_draft_factory(log)), registry=REG)
    bp = blueprint(FRS)
    app = compile_app(bp, REG, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "t1"}}
    out = app.invoke({}, cfg)
    check("full PDD: no assumptions gate, pauses at publish gate", "__interrupt__" in out and out["__interrupt__"][0].value["prompt"].startswith("Approve writing"))
    check("rewrite loop ran once", out.get("rewrites") == 1)
    check("second draft used the failures", [x[1] for x in log] == [False, True])
    out = app.invoke(Command(resume={"approved": True}), cfg)
    check("approved run publishes", out.get("jira_keys") == {"US-005": "JIRA-US-005"})


def test_partial_pdd_pauses_at_assumptions_gate():
    ctx = Context(pdd_text=PDD_PARTIAL, llm_fn=_llm(fake_draft_factory([])), registry=REG)
    app = compile_app(blueprint(FRS), REG, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "t2"}}
    out = app.invoke({}, cfg)
    check("partial PDD pauses at assumptions gate", out["__interrupt__"][0].value["prompt"].startswith("Confirm"))
    out = app.invoke(Command(resume={"approved": True}), cfg)
    check("after assumptions approval the run reaches publish gate", "__interrupt__" in out)


def test_rejected_publish_publishes_nothing():
    ctx = Context(pdd_text=PDD_FULL, llm_fn=_llm(fake_draft_factory([])), registry=REG)
    app = compile_app(blueprint(FRS), REG, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "t3"}}
    app.invoke({}, cfg)
    out = app.invoke(Command(resume={"approved": False}), cfg)
    check("rejected publish sends nothing to Jira", not out.get("jira_keys"))


def test_natural_language_repair_loop():
    good = copy.deepcopy(FRS)
    bad = copy.deepcopy(FRS)
    bad["edges"] = [e for e in bad["edges"] if not (e["from"] == "criteria" and e["to"] == "write")] + [{"from": "criteria", "to": "write", "when": {"rule": "no_missing_parts"}}]
    replies = [bad, good]
    seen_errors = []

    def fake_call(model, system, user, schema):
        seen_errors.append("Your last blueprint was rejected" in user)
        return replies.pop(0)

    bp, errs = generate_blueprint("Draft stories from the FRS and publish after approval.", REG, fake_call)
    check("repair: invalid first answer rejected, valid second accepted", bp is not None and errs == [] and seen_errors == [False, True])

    always_bad = lambda *a: copy.deepcopy(bad)
    bp, errs = generate_blueprint("anything", REG, always_bad)
    check("never returns an invalid blueprint after repairs run out", bp is None and len(errs) > 0)


if __name__ == "__main__":
    test_registry_and_frs_valid()
    test_rejections()
    test_full_run_through_gates_and_loop()
    test_partial_pdd_pauses_at_assumptions_gate()
    test_rejected_publish_publishes_nothing()
    test_natural_language_repair_loop()
    print("ALL PASSED")
