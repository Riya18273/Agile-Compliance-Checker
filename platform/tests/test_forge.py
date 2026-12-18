"""Tests of the forge: requirement -> new registry parts + logic + blueprint, reviewed and approved by a person. Run: python tests/test_forge.py"""
import copy, json, os, sys, tempfile, shutil
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("AGENT_PROJECT_ROOT", "/mnt/user-data/uploads/agile-compliance-assistant")
import yaml
import forge, studio
from engine import Registry
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

CODE = '''
def impl(state, params, ctx, role):
    need = params.get("min_scenarios", 2)
    findings = []
    closed = (state.get("sprint_set") or {}).get("closed") or []
    if not closed:
        return {"findings": []}
    for it in closed[-1]["issues"]:
        if it["type"] != "Story":
            continue
        have = (it.get("ac_text") or "").count("Given")
        if have < need:
            findings.append({"item": it["key"], "finding": f"{it['key']} has {have} scenario(s); {need} are needed", "fix": "Add Given/When/Then scenarios"})
    return {"findings": findings}
'''
TESTS = [
    {"name": "flags a story with one scenario", "state": {"sprint_set": {"closed": [{"issues": [{"key": "A-1", "type": "Story", "ac_text": "Given a\nWhen b\nThen c"}, {"key": "A-2", "type": "Story", "ac_text": "Given a\nGiven b"}]}]}},
     "params": {}, "expect": {"findings": [{"item": "A-1", "finding": "A-1 has 1 scenario(s); 2 are needed", "fix": "Add Given/When/Then scenarios"}]}},
    {"name": "a higher limit flags both, and a defect is ignored", "state": {"sprint_set": {"closed": [{"issues": [{"key": "A-2", "type": "Story", "ac_text": "Given a\nGiven b"}, {"key": "D-1", "type": "Defect"}]}]}},
     "params": {"min_scenarios": 3}, "expect": {"findings": [{"item": "A-2", "finding": "A-2 has 2 scenario(s); 3 are needed", "fix": "Add Given/When/Then scenarios"}]}},
    {"name": "no closed sprint, no findings", "state": {"sprint_set": {"closed": []}}, "params": {}, "expect": {"findings": []}},
]
BLUEPRINT = {"name": "criteria_gap_check", "version": 1,
             "state": {"team": "str", "board": "int", "preview": "bool", "rules": "dict", "rules_version": "str", "rules_source": "str", "unbuilt_rules": "list", "sprint_set": "dict", "findings": "list"},
             "nodes": [{"id": "rules", "type": "load_team_rules"}, {"id": "sprints", "type": "jira_fetch_sprint_set"},
                       {"id": "gaps", "type": "gen_thin_criteria", "params": {"min_scenarios": 2}}],
             "edges": [{"from": "START", "to": "rules"}, {"from": "rules", "to": "sprints"}, {"from": "sprints", "to": "gaps"}, {"from": "gaps", "to": "END"}]}
PART = {"name": "gen_thin_criteria", "description": "Stories in the last closed sprint with fewer acceptance scenarios than needed.",
        "params": {"min_scenarios": {"type": "int", "required": False, "description": "Fewest scenarios a story needs"}}, "reads": ["sprint_set"], "writes": ["findings"],
        "code": CODE, "tests": TESTS}
BUILD = {"summary": "Reuses the sprint reader; one new part counts the scenarios.", "needs_developer": [], "parts": [PART], "blueprint": BLUEPRINT,
         "launch": {"title": "Acceptance criteria depth check", "checks": "Every story in the last sprint has enough acceptance scenarios to test against.", "notifies": "Report only.", "demo_from": "qa_compliance_checker"}}

# ---- scan
S = forge.scan
check("good code passes the scan", S(CODE) == [])
check("os import is refused", any("import of 'os'" in p for p in S("import os\ndef impl(state, params, ctx, role):\n    return {}")))
check("open() is refused", any("'open'" in p for p in S("def impl(state, params, ctx, role):\n    return {'x': open('f').read()}")))
check("while loops are refused", any("while" in p for p in S("def impl(state, params, ctx, role):\n    while True:\n        pass")))
check("dunder routes are refused", any("__class__" in p for p in S("def impl(state, params, ctx, role):\n    return {'x': ().__class__}")))
check("getattr and eval are refused", len(S("def impl(state, params, ctx, role):\n    return {'x': getattr(state, 'a'), 'y': eval('1')}")) >= 2)
check("str.format (attribute walking) is refused", any("format" in p for p in S("def impl(state, params, ctx, role):\n    return {'x': '{0.__class__}'.format(state)}")))
check("ctx may only be asked for today", any("ctx" in p for p in S("def impl(state, params, ctx, role):\n    return {'x': ctx.fetch_sprint_set(1, 2)}")) and S("def impl(state, params, ctx, role):\n    return {'x': str(ctx.today())}") == [])
check("the wrong signature is refused", any("exactly" in p for p in S("def impl(a, b):\n    return {}")))
check("a class is refused", any("classes" in p for p in S("class A: pass\ndef impl(state, params, ctx, role):\n    return {}")))
check("a second top-level impl or none is refused", any("exactly one" in p for p in S("x = 1")))
# a module cannot be used as a back door to another module
r, le = forge.run_tests("import re\ndef impl(state, params, ctx, role):\n    return {'x': str(re.enum.sys.modules)}", [{"name": "t", "state": {}, "expect": {}}], ["x"])
check("re.enum.sys.modules is not reachable at run time", r and not r[0]["ok"] and "enum" in r[0]["why"])
r, le = forge.run_tests("def impl(state, params, ctx, role):\n    for i in range(10**12):\n        pass\n    return {}", [{"name": "t", "state": {}, "expect": {}}], [])
check("a part that never finishes is stopped", le and "did not finish" in le)
r, le = forge.run_tests("def impl(state, params, ctx, role):\n    return {'a': 1, 'oops': 2}", [{"name": "t", "state": {}, "expect": {"a": 1}}], ["a"])
check("a test fails when the part writes a field it did not declare", r and not r[0]["ok"] and "undeclared" in r[0]["why"])

dunder_part = {**PART, "code": "def impl(state, params, ctx, role):\n    x = ().__class__\n    return {'findings': []}"}
check("check_part itself rejects code that only the static scan can catch", not forge.check_part(dunder_part, Registry())["ok"] and "__class__" in str(forge.check_part(dunder_part, Registry())["problems"]))
fn = forge.impl_table([{**PART, "code": "def impl(state, params, ctx, role):\n    return {'findings': [], 'sneaky': 1}"}])["gen:gen_thin_criteria"]
try:
    fn({}, {}, type("C", (), {"today": staticmethod(lambda: None)})(), None); wrote = True
except ValueError as e:
    wrote = "did not declare" not in str(e)
check("at run time a part that writes an undeclared field is stopped", wrote is False)
# ---- check_build
REG = Registry()
rep = forge.check_build(BUILD, REG)
check("the good build passes: part tests, scan and blueprint validation", rep["ok"] and rep["parts"][0]["ok"] and len(rep["parts"][0]["tests"]) == 3 and rep["blueprint"] is not None)
bad = copy.deepcopy(BUILD); bad["parts"][0]["tests"][0]["expect"] = {"findings": []}
check("a failing test case fails the build and says which", not forge.check_build(bad, REG)["ok"] and "flags a story with one scenario" in str(forge.check_build(bad, REG)["parts"][0]["problems"]))
bad = copy.deepcopy(BUILD); bad["parts"][0]["tests"] = bad["parts"][0]["tests"][:1]
check("fewer than two test cases fails", any("two test cases" in p for p in forge.check_build(bad, REG)["parts"][0]["problems"]))
bad = copy.deepcopy(BUILD); bad["parts"][0]["name"] = "estimate_gaps"
check("a part name without the gen_ prefix fails", not forge.check_build(bad, REG)["ok"])
bad = copy.deepcopy(BUILD); bad["parts"][0]["name"] = "human_gate"
check("a part cannot reuse a shipped node type name", not forge.check_build(bad, REG)["ok"])
bad = copy.deepcopy(BUILD); bad["parts"][0]["side_effect"] = True
check("a generated part cannot be a side effect", any("side_effect" in p for p in forge.check_build(bad, REG)["parts"][0]["problems"]))
bad = copy.deepcopy(BUILD); bad["blueprint"]["state"].pop("findings")
check("the blueprint must declare the fields the part writes", not forge.check_build(bad, REG)["ok"])
bad = copy.deepcopy(BUILD); bad["blueprint"]["nodes"] = bad["blueprint"]["nodes"][:2]; bad["blueprint"]["edges"] = bad["blueprint"]["edges"][:2] + [{"from": "sprints", "to": "END"}]
check("a part the blueprint does not use fails", any("not used" in e for e in forge.check_build(bad, REG)["blueprint_errors"]))

# ---- the model loop repairs a bad first try
asked = []
def model(m, system, user, schema):
    asked.append(user)
    if len(asked) == 1:
        b = copy.deepcopy(BUILD); b["parts"][0]["code"] = "import os\n" + CODE
        return b
    return copy.deepcopy(BUILD)
build, report = forge.generate_build("Every story needs at least two acceptance scenarios", REG, model, lambda r: "CATALOG")
check("a build rejected by the scan goes back to the model with the reason and is fixed", report["ok"] and len(asked) == 2 and "import of 'os'" in asked[1])
check("the prompt tells the model what it may and may not write", "needs_developer" in forge.SYSTEM and "ctx.today()" in forge.SYSTEM and "plain JSON-like" in forge.SYSTEM)
always_bad = lambda m, s, u, sc: {**copy.deepcopy(BUILD), "parts": [{**PART, "code": "import os\n" + CODE}]}
b2, r2 = forge.generate_build("x", REG, always_bad, lambda r: "")
check("after the repairs run out the build is returned as NOT ok (never approved)", not r2["ok"])

# ---- Studio: draft, review, approve
GEN = tempfile.mkdtemp(); AUD = os.path.join(tempfile.mkdtemp(), "a.jsonl")
calls = {"build": BUILD}
st = studio.Studio("t", call_model=lambda m, s, u, sc: copy.deepcopy(calls["build"]), gen_dir=GEN, audit_path=AUD)
v = st.forge_build("Every story in the last sprint needs at least two scenarios")
check("the draft comes back with the part's code, test results and the blueprint", v["ok"] and v["parts"][0]["code"].strip().startswith("def impl") and len(v["parts"][0]["report"]["tests"]) == 3 and v["graph"] and "gen_thin_criteria" in v["yaml"])
check("nothing is active after drafting", "gen_thin_criteria" not in st.reg.node_types and not os.path.exists(os.path.join(GEN, "criteria_gap_check.yaml")) and st.forge_list()["approved"] == [] and len(st.forge_list()["drafts"]) == 1)
check("approving needs a name", "name" in st.forge_approve(v["id"], "")["errors"][0].lower() and "gen_thin_criteria" not in st.reg.node_types)
tampered = forge.load_draft(v["id"], st.forge_root); tampered["build"]["parts"][0]["code"] = CODE.replace("return {\"findings\": findings}", "import os\n    return {\"findings\": findings}")
forge.save_draft(v["id"], tampered, st.forge_root)
bad_appr = st.forge_approve(v["id"], "Riya")
check("a draft edited on disk to hold unsafe code is refused at approval (checked again, not trusted)", bad_appr["errors"] and "gen_thin_criteria" not in st.reg.node_types)
v = st.forge_build("Every story in the last sprint needs at least two scenarios")
ok = st.forge_approve(v["id"], "Riya Badlani")
check("approval registers the part, saves the blueprint and makes it launchable", not ok["errors"] and ok["name"] == "criteria_gap_check" and ok["launchable"] and "gen_thin_criteria" in st.reg.node_types and st.reg.node_types["gen_thin_criteria"]["generated"])
mdir = os.path.join(st.forge_root, "parts", "gen_thin_criteria")
man = json.load(open(os.path.join(mdir, "manifest.json")))
check("the manifest records who approved and a hash of the code", man["approved_by"] == "Riya Badlani" and len(man["sha256"]) == 64 and os.path.exists(os.path.join(mdir, "tests.json")))
bps = {b["name"]: b for b in st.list_blueprints()}
check("the new agent is listed as generated, valid, launchable, with its plain description", bps["criteria_gap_check"]["generated"] and not bps["criteria_gap_check"]["errors"] and bps["criteria_gap_check"]["launchable"]
      and bps["criteria_gap_check"]["checks"].startswith("Every story") and bps["criteria_gap_check"]["purpose"] == "check" and bps["criteria_gap_check"]["title"] == "Acceptance criteria depth check")
check("the registry lists the part as generated", any(t["name"] == "gen_thin_criteria" and t["generated"] for t in st.registry()["node_types"]))
check("a second build with the same part name is refused", "already" in " ".join(st.forge_build("again")["errors"] or st.forge_approve(st.forge_build("again")["id"], "Riya")["errors"]))
run = st.start("criteria_gap_check", "demo", {}, {})
check("the generated agent runs on its base agent's demo data and finds the stories", run["status"] == "done" and run["headline"] == "1 finding" and run["cards"] and run["cards"][0]["columns"] == ["Item", "Finding", "Fix"] and run["cards"][0]["rows"][0][0] == "MF-405")
print("   findings:", [r[1] for r in run["cards"][0]["rows"]][:4], "| headline:", run["headline"])
check("it never asked for an approval, because it has no outside step", run["status"] == "done" and run["outcome"] == "Nothing to send")
check("live mode is refused for a generated agent", "error" in st.start("criteria_gap_check", "live", {}, {}))
log = open(AUD).read()
check("the audit trail records the draft and the approval with the name", "forge_drafted" in log and "forge_approved" in log and "Riya Badlani" in log and "sk-ant" not in log)

# ---- restart: approved parts come back; changed files do not
st2 = studio.Studio("t", call_model=None, gen_dir=GEN, audit_path=AUD)
check("after a restart the approved part and agent are still there", "gen_thin_criteria" in st2.reg.node_types and st2.start("criteria_gap_check", "demo", {}, {})["status"] == "done")
open(os.path.join(mdir, "impl.py"), "a", encoding="utf-8").write("\n# edited later\n")
st3 = studio.Studio("t", call_model=None, gen_dir=GEN, audit_path=AUD)
check("a part whose code changed after approval is NOT loaded, and Readiness says so", "gen_thin_criteria" not in st3.reg.node_types and st3.forge_problems and "changed after approval" in st3.forge_problems[0]
      and any(i["name"] == "Approved generated parts load" and not i["ok"] for g in st3.health()["groups"] for i in g["items"]))
check("the agent that needs it now fails validation instead of running", st3.start("criteria_gap_check", "demo", {}, {}).get("error") or st3.start("criteria_gap_check", "demo", {}, {})["status"] == "failed")
open(os.path.join(mdir, "impl.py"), "w", encoding="utf-8").write(CODE)

# ---- needs a developer
need = copy.deepcopy(BUILD); need["needs_developer"] = ["Needs the Jira 'priority' field, which the sprint reader does not return"]
st4 = studio.Studio("t", call_model=lambda m, s, u, sc: copy.deepcopy(need), gen_dir=tempfile.mkdtemp(), audit_path=AUD)
v4 = st4.forge_build("Priority 1 stories need a second reviewer")
check("a gap that needs a developer is shown, not faked", v4["needs_developer"] == need["needs_developer"])
# ---- a bad model call
st5 = studio.Studio("t", call_model=lambda *a: (_ for _ in ()).throw(RuntimeError("credit balance is too low")), gen_dir=tempfile.mkdtemp(), audit_path=AUD)
e5 = st5.forge_build("x")
check("a model failure is reported with its reason", "credit balance" in e5["errors"][0])
check("an empty requirement is refused", st5.forge_build("  ")["errors"] == ["Describe the agent first."])
# ---- HTTP
import threading, urllib.request
from http.server import ThreadingHTTPServer
srv = ThreadingHTTPServer(("127.0.0.1", 0), studio.make_handler(st)); threading.Thread(target=srv.serve_forever, daemon=True).start()
def call(path, body=None, tok="t"):
    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}", data=json.dumps(body).encode() if body is not None else None, headers={"X-Studio-Token": tok, "Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
import urllib.error
calls["build"] = {**copy.deepcopy(BUILD), "blueprint": {**BLUEPRINT, "name": "criteria_gap_two"}, "parts": [{**PART, "name": "gen_thin_criteria_two"}]}
calls["build"]["blueprint"]["nodes"][2]["type"] = "gen_thin_criteria_two"
check("the forge API refuses a missing token", call("/api/forge", tok="x")[0] == 403 and call("/api/forge/build", {"requirement": "x"}, tok="x")[0] == 403)
c, d = call("/api/forge/build", {"requirement": "second check"})
check("the forge API drafts, lists, reads and approves", c == 200 and d["ok"] and call("/api/forge")[1]["drafts"] and call("/api/forge/draft?id=" + d["id"])[1]["parts"][0]["name"] == "gen_thin_criteria_two"
      and call("/api/forge/approve", {"id": d["id"], "by": "Riya"})[1]["name"] == "criteria_gap_two" and any(a["name"] == "gen_thin_criteria_two" for a in call("/api/forge")[1]["approved"]))
c, d = call("/api/forge/build", {"requirement": "third"})
check("a draft can be discarded and then is gone", call("/api/forge/discard", {"id": d["id"]})[1]["errors"] == [] and call("/api/forge/discard", {"id": d["id"]})[1]["errors"])
check("draft ids cannot walk out of the folder", call("/api/forge/draft?id=../../etc/passwd")[1]["errors"])
print(f"\n{n - fails}/{n} checks passed")
sys.exit(1 if fails else 0)
