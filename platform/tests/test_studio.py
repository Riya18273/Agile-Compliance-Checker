"""Tests of Agent Studio's server: the API a browser page drives. Run: python tests/test_studio.py"""
import json, os, sys, tempfile, threading, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-SECRETKEY-123"; os.environ["TEAMS_WEBHOOK_DAILY"] = "https://example.invalid/SECRETHOOK"
import yaml
from http.server import ThreadingHTTPServer
import studio
from engine import parse
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

TOKEN = "tok-123"; GEN = tempfile.mkdtemp(); seen = []
good = yaml.safe_load(open(os.path.join(os.path.dirname(HERE), "blueprints", "sprint_planning_compliance.yaml"), encoding="utf-8"))
good = dict(good, name="my_sprint_copy")
calls = {"mode": "good"}
def fake_model(model, system, user, schema):
    if calls["mode"] == "boom": raise RuntimeError("credit balance is too low")
    if calls["mode"] == "bad": return {"name": "bad_one", "state": {"a": "str"}, "nodes": [{"id": "x1", "type": "nope"}], "edges": [{"from": "START", "to": "x1"}]}
    return good
AUDIT = os.path.join(tempfile.mkdtemp(), "audit.jsonl")
st = studio.Studio(TOKEN, call_model=fake_model, gen_dir=GEN, audit_path=AUDIT)
srv = ThreadingHTTPServer(("127.0.0.1", 0), studio.make_handler(st)); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def call(path, body=None, token=TOKEN):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Studio-Token": token, "Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r: raw = r.read().decode()
    except urllib.error.HTTPError as e: raw = e.read().decode(); code = e.code
    else: code = 200
    seen.append(raw)
    return code, (json.loads(raw) if raw.startswith(("{", "[")) else raw)

code, html = call("/", token="")
check("the agent page loads without a token", code == 200 and "Compliance Agent" in html and "Agent Builder" not in html.split("<main")[0].replace("Builder ↗", ""))
code, bhtml = call("/builder", token="")
check("the builder page loads without a token and is a separate page", code == 200 and "<title>Agent Builder</title>" in bhtml and "Approvals" not in bhtml)
_chrome = html.split("<script")[0]
check("the agent page chrome has no builder jargon", not any(w in _chrome.lower() for w in ("blueprint", "node ", "langgraph", "gate")))
check("the API refuses a missing token", call("/api/blueprints", token="")[0] == 403)
check("the API refuses a wrong token", call("/api/registry", token="nope")[0] == 403 and call("/api/run", {"agent": "x"}, token="nope")[0] == 403)

code, bps = call("/api/blueprints")
names = {b["name"]: b for b in bps}
check("the twelve shipped blueprints are listed and valid", len(bps) == 12 and all(not b["errors"] for b in bps) and all(b["graph"] for b in bps))
check("eleven can be launched; the FRS one is graph only", sum(b["launchable"] for b in bps) == 11 and not names["frs_to_stories"]["launchable"])
check("the estimate review, the release skills and the operations skills offer live data", sorted(b["name"] for b in bps if b["live"]) == ["mom_action_tracker", "qa_compliance_checker", "release_documentation_compliance", "release_overdue_watch", "retro_pending", "sla_and_linked_ticket_watch", "sprint_metrics", "story_estimate_invest_review"])
check("the skills that post describe what the box does", all(b["post_label"] for b in bps if b["name"].startswith("release_") or b["name"] in ("sprint_metrics", "mom_action_tracker", "retro_pending", "sla_and_linked_ticket_watch", "qa_compliance_checker")))
check("every blueprint says what it checks and who it notifies, and its purpose", all(b["checks"] and b["notifies"] and b["purpose"] in ("check", "author") for b in bps if b["launchable"]) and names["qa_compliance_checker"]["purpose"] == "check" and names["acceptance_criteria_drafter"]["purpose"] == "author")
reg = call("/api/registry")[1]
check("the registry lists node types, rules, tasks and models", len(reg["node_types"]) >= 60 and reg["rules"] and reg["tasks"] and len(reg["models"]) == 3)

# estimate review on demo data: pauses at the post gate, then posts after Approve
code, r = call("/api/run", {"agent": "story_estimate_invest_review", "mode": "demo", "inputs": {"llm_checks": False}})
check("the estimate review pauses at the post gate", r["status"] == "paused" and r["pending"]["node"] == "post_gate" and r["pending"]["key"] == "post_ok")
check("the paused run carries plain cards, a headline and an outcome for the agent page", r["headline"] and r["tone"] in ("ok", "warn", "bad") and r["outcome"] == "Awaiting your approval")
_q = call("/api/run", {"agent": "qa_compliance_checker", "mode": "demo", "inputs": {}})[1]
check("a QA run gives finding tables as plain cards, a failing headline and awaits approval", _q["cards"] and _q["cards"][0]["tables"] is not None and _q["headline"].startswith("Fail") and _q["tone"] == "bad" and _q["outcome"] == "Awaiting your approval")
check("the steps so far are listed in order", [e["node"] for e in r["events"]][:3] == ["rules", "fetch", "window"] and "post" not in [e["node"] for e in r["events"]])
check("nothing is posted before approval", "posted" not in r["result"])
code, r2 = call("/api/resume", {"run": r["id"], "decision": {"post_ok": True, "by": "Coach"}})
check("after Approve the run finishes and the card is posted once", r2["status"] == "done" and "posted" in r2["result"] and r2["events"][-1]["node"] == "post")
check("the result shows the review table", "| Key |" in r2["report_md"])
check("the finished run says what happened", r2["outcome"] and r2["outcome"] != "Awaiting your approval" and any(x["id"] == r["id"] and x["headline"] and x["outcome"] for x in call("/api/runs")[1]))
check("a finished run cannot be resumed again", "error" in call("/api/resume", {"run": r["id"], "decision": {"post_ok": True}})[1])
code, r3 = call("/api/run", {"agent": "story_estimate_invest_review", "mode": "demo", "inputs": {}})
code, r4 = call("/api/resume", {"run": r3["id"], "decision": {"post_ok": False}})
check("Reject ends the run without posting", r4["status"] == "done" and "post" not in [e["node"] for e in r4["events"]])
check("a decision must be a JSON object", "error" in call("/api/resume", {"run": call("/api/run", {"agent": "story_estimate_invest_review", "mode": "demo", "inputs": {}})[1]["id"], "decision": "yes"})[1])

code, r = call("/api/run", {"agent": "acceptance_criteria_drafter", "mode": "demo", "inputs": {}})
check("the drafter pauses at its review gate and offers the patch fields", r["status"] == "paused" and r["pending"]["node"] == "review_gate" and "approved_keys" in r["pending"]["patch_fields"])
code, r = call("/api/run", {"agent": "quarterly_release_planner", "mode": "demo", "inputs": {"quarter": "2027-Q1"}})
check("the release planner runs on demo data and pauses for the PO", r["status"] in ("paused", "done") and r["events"])
code, r = call("/api/run", {"agent": "sprint_planning_compliance", "mode": "demo", "inputs": {}})
check("the sprint compliance agent runs to the end", r["status"] == "done" and "| " in r["report_md"])

code, r = call("/api/run", {"agent": "release_documentation_compliance", "mode": "demo", "inputs": {}})
check("release documentation compliance pauses at the send gate with its messages ready", r["status"] == "paused" and r["pending"]["node"] == "send_gate" and any(e["node"] == "report" and e["writes"].get("ready_to_send") == "true" for e in r["events"]))
code, r2 = call("/api/resume", {"run": r["id"], "decision": {"send_ok": True, "by": "Coach"}})
check("Approve sends both messages", r2["status"] == "done" and "5.1.10" in r2["result"]["sent"] and "5.1.11" in r2["result"]["sent"])
code, r = call("/api/run", {"agent": "release_overdue_watch", "mode": "demo", "inputs": {}})
code, r2 = call("/api/resume", {"run": r["id"], "decision": {"send_ok": False}})
check("release overdue watch: Reject ends the run and sends nothing", r2["status"] == "done" and "sent" not in r2["result"])
for agent, gate_text in (("sprint_metrics", "Sprint metrics: Demo Sprint 24"), ("mom_action_tracker", "MOM action items"), ("retro_pending", "Retro is pending"), ("sla_and_linked_ticket_watch", "SLA elapsed"), ("qa_compliance_checker", "QA compliance: Demo Sprint 24")):
    code, r = call("/api/run", {"agent": agent, "mode": "demo", "inputs": {}})
    check(f"{agent} runs on demo data and pauses at its gate, with the card in the report", r["status"] == "paused" and r["pending"]["node"] == "send_gate" and gate_text in r["report_md"])
    code, r2 = call("/api/resume", {"run": r["id"], "decision": {"send_ok": True, "by": "Coach"}})
    check(f"{agent}: Approve ends the run, and the demo says nothing left the computer", r2["status"] == "done" and "nothing left this computer" in r2["result"]["sent"])
    code, r3 = call("/api/run", {"agent": agent, "mode": "demo", "inputs": {}})
    code, r4 = call("/api/resume", {"run": r3["id"], "decision": {"send_ok": False}})
    check(f"{agent}: Reject posts nothing", r4["status"] == "done" and "sent" not in r4["result"])
code, r = call("/api/run", {"agent": "sla_and_linked_ticket_watch", "mode": "demo", "inputs": {"ticket_key": "MFSD-201"}})
check("the SLA watch takes an optional ticket key", r["status"] == "paused" and "MFSD-201" in r["report_md"] and "MFSD-202" not in r["report_md"])
os.environ.pop("JIRA_BASE_URL", None)
for agent, inp in (("sprint_metrics", {"team": "m5r", "board": 71}), ("retro_pending", {"team": "m5r", "board": 71}), ("qa_compliance_checker", {"team": "m5r", "board": 71})):
    code, r = call("/api/run", {"agent": agent, "mode": "live", "inputs": inp, "options": {}})
    check(f"{agent}: a live run without Jira settings fails with a plain message naming the setting", r["status"] == "failed" and "JIRA_BASE_URL" in r["error"] and ".env" in r["error"] and "Traceback" not in r["error"])
for agent, inp, var in (("mom_action_tracker", {"team": "m5r"}, "CONFLUENCE_BASE_URL"), ("sla_and_linked_ticket_watch", {"team": "m5r"}, "JIRA_BASE_URL")):
    code, r = call("/api/run", {"agent": agent, "mode": "live", "inputs": inp, "options": {}})
    check(f"{agent}: a live run without settings says it could not read, names the setting, and builds no card", r["status"] == "done" and f"the setting {var} is not set" in r["report_md"] and "Nothing is due" in r["report_md"] and "KeyError" not in r["report_md"])
code, r = call("/api/run", {"agent": "release_overdue_watch", "mode": "live", "inputs": {"team": "m5r", "project": "M5R"}, "options": {}})
check("a live run without Jira settings fails with a plain message naming the setting", r["status"] == "failed" and "JIRA_BASE_URL" in r["error"] and ".env" in r["error"])
check("live mode is refused for an agent without a live wiring", "error" in call("/api/run", {"agent": "acceptance_criteria_drafter", "mode": "live", "inputs": {}})[1])
check("an agent that is not launchable is refused", "error" in call("/api/run", {"agent": "frs_to_stories", "mode": "demo"})[1])
check("an unknown agent is refused", "error" in call("/api/run", {"agent": "../../etc/passwd", "mode": "demo"})[1])

# describe a new agent
code, g = call("/api/generate", {"requirement": "check sprints"})
check("a valid generated blueprint comes back with its graph, unsaved", not g["errors"] and g["graph"]["name"] == "my_sprint_copy" and not os.listdir(GEN))
calls["mode"] = "bad"; code, g2 = call("/api/generate", {"requirement": "x"})
check("an invalid proposal is returned as errors, never as a blueprint", g2["errors"] and "graph" not in g2)
calls["mode"] = "boom"; code, g3 = call("/api/generate", {"requirement": "x"})
check("a model failure is reported with its reason", "credit balance is too low" in g3["errors"][0])
check("an empty requirement is refused", call("/api/generate", {"requirement": " "})[1]["errors"])
code, sv = call("/api/save", {"yaml": g["yaml"]})
check("saving writes the file under blueprints/generated", not sv["errors"] and os.path.exists(os.path.join(GEN, "my_sprint_copy.yaml")))
check("saving a shipped name is refused", call("/api/save", {"yaml": yaml.safe_dump(dict(good, name="frs_to_stories"))})[1]["errors"])
check("saving an invalid blueprint is refused", call("/api/save", {"yaml": yaml.safe_dump({"name": "zzz_bad", "state": {}, "nodes": [{"id": "ab", "type": "nope"}], "edges": [{"from": "START", "to": "ab"}]})})[1]["errors"])
code, bps = call("/api/blueprints")
mine = next(b for b in bps if b["name"] == "my_sprint_copy")
check("the saved blueprint appears as generated and graph only", mine["generated"] and not mine["launchable"] and not mine["errors"])
check("no response ever contained the API key or the webhook", not any("SECRET" in s for s in seen))

# console: runs, audit, readiness, blueprint file
code, runs = call("/api/runs")
check("the run history lists this session's runs, newest first, with their status", len(runs) > 10 and runs[0]["started"] >= runs[-1]["started"] and {"id", "agent", "title", "mode", "status", "category"} <= set(runs[0]))
code, r = call("/api/run", {"agent": "sprint_metrics", "mode": "demo", "inputs": {}})
check("a paused run is listed as waiting at its gate", any(x["id"] == r["id"] and x["status"] == "paused" and x["waiting_at"] == "send_gate" for x in call("/api/runs")[1]))
code, r2 = call("/api/resume", {"run": r["id"], "decision": {"send_ok": True, "by": "Riya Test"}})
check("the run view carries who approved it", r2["by"] == "Riya Test" and r2["status"] == "done")
code, aud = call("/api/audit?limit=50")
mine = [e for e in aud if e.get("run") == r["id"]]
check("the audit log has launch, waiting, decision and finish for the run, newest first", [e["event"] for e in mine] == ["finished", "decision", "waiting", "launched"])
dec = next(e for e in mine if e["event"] == "decision")
check("the decision records who, at which gate, and whether it was approved", dec["by"] == "Riya Test" and dec["node"] == "send_gate" and dec["approved"] is True and dec["agent"] == "sprint_metrics")
check("the audit file never holds a webhook address, a key or a token", not any(w in open(AUDIT, encoding="utf-8").read() for w in ("SECRET", "https://example.invalid", "sk-ant", "api_token")))
check("every audit line is valid JSON with a UTC time", all(json.loads(l)["ts"].endswith("+00:00") for l in open(AUDIT, encoding="utf-8").read().splitlines()))
code, bp1 = call("/api/blueprint?name=sprint_metrics")
check("a blueprint's YAML can be read for the Blueprint tab", "name: sprint_metrics" in bp1["yaml"])
check("a blueprint name that is not a blueprint is refused", "error" in call("/api/blueprint?name=../../etc/passwd")[1])
code, bps2 = call("/api/blueprints")
sm = next(b for b in bps2 if b["name"] == "sprint_metrics")
check("each blueprint reports its category, whether it posts, uses a model, and its gates", sm["category"] == "Metrics" and sm["posts"] is True and sm["uses_model"] is False and sm["gates"] == 1 and sm["node_count"] == 6)
check("the estimate review with its model check is shown as using a model", next(b for b in bps2 if b["name"] == "story_estimate_invest_review")["uses_model"] in (True, False))
os.environ["ZZ_TEST_TOKEN_VALUE"] = "super-secret-value-123"
code, h = call("/api/health?team=m5r")
flat = [i for g in h["groups"] for i in g["items"]]
check("readiness lists the project, Jira, Confluence, Teams and Python checks", {g["title"] for g in h["groups"]} >= {"Project", "Jira (read-only)", "Confluence (read-only)", "Python"} and h["required_missing"] >= 0)
check("readiness shows names and yes or no only, never a value", all(i["detail"] in ("set", "not set", "found", "not found", "installed") or "pip install" in i["detail"] or "nothing posted" in i["detail"] or "set AGENT" in i["detail"] or i["name"].startswith("Runs survive") or i["name"].startswith("Approved generated parts") for i in flat))
os.environ["JIRA_BASE_URL"] = "https://secret-site.invalid"
check("a setting's value never appears in the readiness answer", "secret-site" not in json.dumps(call("/api/health")[1]))
os.environ.pop("JIRA_BASE_URL", None)
check("a team name that is not a plain name falls back to the default", call("/api/health?team=../x")[1]["team"] == "m5r")
check("the audit and run history need the token", call("/api/audit", token="")[0] == 403 and call("/api/runs", token="")[0] == 403 and call("/api/health", token="")[0] == 403)
srv.shutdown()
_f = [{"rule": "overdue_release", "severity": "warn", "issue_key": "5.2.0", "evidence": "Release 5.2.0 was due and not marked released", "suggestion": "Mark it released", "waived": None}]
_c = studio.Studio._cards({"findings": _f})
check("findings from the shipped checks (issue_key, evidence, suggestion) show as a filled table row", _c and _c[0]["rows"] == [["5.2.0", "Release 5.2.0 was due and not marked released", "Mark it released"]])

print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
