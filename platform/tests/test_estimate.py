import copy
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import yaml

import agent_bridge
import demo_estimate as de
from engine import compile_app, parse, validate
from impls import IMPLS
from langgraph.types import Command


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


BASE = {"team": "demo-squad", "board": 5, "sprint_ref": "active"}


def run(thread, initial=None, **kw):
    reg, bp, ctx, logs = de.build(**kw)
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": thread}}
    out = app.invoke({**BASE, **(initial or {})}, cfg)
    return app, cfg, out, logs, reg, bp


def rules_with_waiver():
    base = yaml.safe_load(open(os.path.join(HERE, "settings", "demo_rules.yaml"), encoding="utf-8"))
    base["waivers"] = list(base.get("waivers", [])) + [{"rule": "invest_testable", "issue": "MF-502", "reason": "criteria are on the linked FRS page", "until": "2026-12-31"}]
    import tempfile
    f = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8")
    yaml.safe_dump(base, f)
    f.close()
    return f.name


def test_blueprint_and_project_code():
    reg, bp, ctx, logs = de.build()
    check("blueprint validates against the registries", validate(bp, reg) == [])
    raw = yaml.safe_load(open(os.path.join(HERE, "blueprints", "story_estimate_invest_review.yaml")))
    bad = copy.deepcopy(raw)
    for e in bad["edges"]:
        if e["from"] == "card" and e.get("when"):
            e["to"] = "post"
    b2, _ = parse(bad)
    check("posting without the gate is rejected", any("side effect" in e for e in validate(b2, reg)))
    check("post_card is the only side effect", [n.id for n in bp.nodes if reg.node_types[n.type].get("side_effect")] == ["post"])
    app, cfg, out, logs, reg, bp = run("t1")
    checks, _, _ = agent_bridge.agent()
    er = agent_bridge.module("estimate_review")
    from sprint_impls import issue_from_dict
    direct = er.invest_findings([i for i in checks.work_items(de.sprint_issues(), out["rules"])], out["rules"], de.TODAY)
    check("the INVEST gaps are exactly the project's own invest_findings", [(f["rule"], f["issue_key"], f["evidence"]) for f in out["invest_findings"]]
          == [(f.rule, f.issue_key, f.evidence) for f in direct])
    check("each gap shows up on the right story",
          {(f["issue_key"], f["rule"]) for f in out["invest_findings"]} ==
          {("MF-501", "invest_independent"), ("MF-502", "invest_testable"), ("MF-503", "invest_small"), ("MF-504", "invest_estimable")})


def test_suggestions():
    app, cfg, out, logs, reg, bp = run("t2")
    s = out["suggestions"]
    check("a similar-story suggestion has its evidence", s["MF-501"]["suggested"] == 8 and s["MF-501"]["median"] == 8
          and [c["key"] for c in s["MF-501"]["comparables"]] == ["MF-401", "MF-402", "MF-403"])
    check("a story carried through two sprints is one comparable", logs["stand"].history_calls == [6] and len(s["MF-501"]["comparables"]) == 3)
    check("unfinished, unestimated, other-epic and differently sized stories are not comparable",
          not {"MF-406", "MF-407", "MF-408", "MF-409", "MF-410"} & {c["key"] for c in s["MF-501"]["comparables"]})
    check("3 steps apart on the scale is shown", s["MF-501"]["steps"] == 3 and s["MF-501"]["shown"])
    check("1 step apart is computed but not shown", s["MF-503"]["steps"] == 1 and not s["MF-503"]["shown"] and not s["MF-506"]["shown"])
    check("hours per point comes from time actually logged", s["MF-501"]["hours_per_point"] == 4.9)
    check("too few comparables gives no number, only a count", out["few_comparables"] == {"MF-502": 2, "MF-505": 0} and "MF-502" not in s)
    check("a story with no points has no suggestion (the Estimable gap says so)", "MF-504" not in s)
    reg, bp, ctx, logs = de.build(tweak=lambda b: [n.params.update(min_comparables=2) for n in b.nodes if n.id == "similar"])
    o = compile_app(bp, reg, IMPLS, ctx).invoke(BASE, {"configurable": {"thread_id": "t2b"}})
    check("a tie between two scale values goes to the smaller one", o["suggestions"]["MF-502"]["median"] == 6.5 and o["suggestions"]["MF-502"]["suggested"] == 5)
    reg, bp, ctx, logs = de.build(tweak=lambda b: [n.params.update(steps_apart_to_flag=4) for n in b.nodes if n.id == "similar"])
    o = compile_app(bp, reg, IMPLS, ctx).invoke(BASE, {"configurable": {"thread_id": "t2c"}})
    check("the flag threshold is blueprint data", not o["suggestions"]["MF-501"]["shown"])


def test_card():
    app, cfg, out, logs, reg, bp = run("t3")
    c = out["card"]
    check("one row per story with something to show, in sprint order", [r[0] for r in c["rows"]] == ["MF-501", "MF-502", "MF-503", "MF-504"])
    check("clean stories and stories with only a small difference are not listed", not {"MF-505", "MF-506"} & {r[0] for r in c["rows"]})
    check("columns include points now and points suggested", c["columns"][2:4] == ["Points now", "Points suggested"] and c["rows"][0][2:4] == ["2", "8"] and c["rows"][1][3] == "-")
    check("text says how many were checked and what was not", "4 of 6 stories" in c["text"] and "Negotiable and Valuable are not checked" in c["text"])
    check("remarks quote the evidence", "MF-401 8 pts" in c["rows"][0][5] and "Blocked by MF-499" in c["rows"][0][5] and "not enough similar stories (2 of 3 needed)" in c["rows"][1][5])
    check("the card says it is a proposal and changes nothing in Jira", "nothing changes in Jira" in c["text"])
    check("no person is named anywhere on the card", "Dev A" not in out["report_md"] and "Dev A" not in str(c))
    check("the card key is per sprint", c["key"] == "25:estimate")
    check("the dry run posts nothing before approval", logs["stand"].cards == [] and out["__interrupt__"][0].value["key"] == "post_ok")


def test_post_once():
    app, cfg, out, logs, reg, bp = run("t4")
    out = app.invoke(Command(resume={"post_ok": True, "by": "Scrum coach"}), cfg)
    check("approval posts the card once", logs["stand"].cards == ["25:estimate"] and out["posted"]["result"] == "posted" and out["post_ok_by"] == "Scrum coach")
    reg, bp, ctx, logs2 = de.build(stand=logs["stand"])
    app2 = compile_app(bp, reg, IMPLS, ctx)
    cfg2 = {"configurable": {"thread_id": "t4b"}}
    app2.invoke(BASE, cfg2)
    out2 = app2.invoke(Command(resume={"post_ok": True}), cfg2)
    check("the same sprint's card is never posted twice", out2["posted"]["result"] == "already posted" and len(logs["stand"].posted) == 1)
    app3, cfg3, o3, l3, _, _ = run("t4c")
    o3 = app3.invoke(Command(resume={"post_ok": False}), cfg3)
    check("a declined card is not posted", l3["stand"].cards == [] and "posted" not in o3)


def test_window_preview_only_key():
    late = de.Stand(start="2026-12-10T08:00:00")
    app, cfg, out, logs, reg, bp = run("t5", stand=late)
    check("outside the window nothing is fetched, built or posted", not late.history_calls and "invest_findings" not in out
          and "outside" in out["card"]["text"] and "__interrupt__" not in out and not out["card_ready"])
    app, cfg, out, logs, reg, bp = run("t5b", {"preview": True}, stand=de.Stand(start="2026-12-10T08:00:00"))
    check("a preview ignores the window", out["card_ready"] and len(out["card"]["rows"]) == 4)
    app, cfg, out, logs, reg, bp = run("t5c", {"only_key": "MF-501"})
    check("--key reviews one story only", out["scope_keys"] == ["MF-501"] and [r[0] for r in out["card"]["rows"]] == ["MF-501"] and out["card"]["key"] == "25:estimate:MF-501")
    app, cfg, out, logs, reg, bp = run("t5d", {"only_key": "MF-999"})
    check("an unknown key is said, not guessed", out["items_checked"] == 0 and "not a work item" in out["card"]["notes"][0])
    app, cfg, out, logs, reg, bp = run("t5e", stand=de.Stand(start="2026-12-15T08:00:00"), initial={})
    check("on the start day the window is open", out["in_window"] is True)


def test_model_checks():
    app, cfg, off, logs, reg, bp = run("t6")
    check("the model is not called unless switched on", logs["models"] == [])
    app, cfg, on, logs, reg, bp = run("t6b", {"llm_checks": True})
    check("when on, the mid-tier model is called once", logs["models"] == [("invest_judgment", reg.model_for("drafter"))])
    check("the model never changes a gap or a suggestion", on["invest_findings"] == off["invest_findings"] and on["suggestions"] == off["suggestions"])
    rows = {r[0]: r for r in on["card"]["rows"]}
    check("its view is labelled advisory and sits in the remarks", "Advisory (model, for discussion)" in rows["MF-504"][5] and "prescribes the alert screen" in rows["MF-504"][5])
    check("a story only the model is concerned about is listed, with nothing but the advice", "MF-505" in rows and rows["MF-505"][4] == "-" and "No benefit is stated" in rows["MF-505"][5])
    check("the card says the model's part is advice", "come from a model as advice" in on["card"]["text"])
    reg, bp, ctx, logs = de.build(llm=lambda m, t, p: "looks fine to me")
    try:
        compile_app(bp, reg, IMPLS, ctx).invoke({**BASE, "llm_checks": True}, {"configurable": {"thread_id": "t6c"}})
        ok = False
    except ValueError as e:
        ok = "object or a list" in str(e)
    check("an answer in the wrong shape stops the run", ok)


def test_waiver_and_no_sprint():
    app, cfg, out, logs, reg, bp = run("t7", rules_path=rules_with_waiver())
    check("a waived gap is left off the card", [r[0] for r in out["card"]["rows"]] == ["MF-501", "MF-503", "MF-504"])
    stand = de.Stand(with_sprint=False)
    app, cfg, out, logs, reg, bp = run("t7b", stand=stand)
    check("no sprint pauses at the input gate and builds nothing", out["__interrupt__"][0].value["key"] == "input_ok" and "card" not in out and not stand.history_calls)
    reg, bp, ctx, logs = de.build()
    ctx._send_card = None
    app = compile_app(bp, reg, IMPLS, ctx)
    cfg = {"configurable": {"thread_id": "t7c"}}
    app.invoke(BASE, cfg)
    try:
        app.invoke(Command(resume={"post_ok": True}), cfg)
        ok = False
    except RuntimeError as e:
        ok = "no card sender" in str(e)
    check("approving a post with no sender configured fails loudly", ok)


if __name__ == "__main__":
    try:
        agent_bridge.module("estimate_review")
    except ImportError as e:
        raise SystemExit(f"SKIP: {e}")
    test_blueprint_and_project_code()
    test_suggestions()
    test_card()
    test_post_once()
    test_window_preview_only_key()
    test_model_checks()
    test_waiver_and_no_sprint()
    print("ALL PASSED")
