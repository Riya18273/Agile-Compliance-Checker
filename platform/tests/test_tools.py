"""Tests of tools (outside calls as data), the runner, the gate rule, and the forge writing tools. Run: python tests/test_tools.py"""
import copy, json, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("AGENT_PROJECT_ROOT", "/mnt/user-data/uploads/agile-compliance-assistant")
import yaml
import forge, studio, tools
from engine import Registry, parse, validate
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

WRITE = {"name": "tool_create_ticket", "description": "Create a ticket in the tracker.", "method": "POST", "url": "https://tracker.example.com/api/tickets/{project}",
         "allowed_hosts": ["tracker.example.com"], "auth": {"type": "bearer", "env": ["TOOL_TRACKER_TOKEN"]},
         "args": {"project": {"type": "str", "in": "path", "required": True}, "summary": {"type": "str", "in": "body", "required": True}, "urgent": {"type": "bool", "in": "body", "required": False}},
         "body": {"title": "{summary}", "urgent": "{urgent}", "source": "agent"}, "response": {"pick": {"id": "data.id"}},
         "example_args": {"project": "OPS", "summary": "Disk full"}, "sample": {"data": {"id": "T-1"}}, "max_calls": 3, "timeout": 10}
READ = {"name": "tool_find_tickets", "description": "Search tickets.", "method": "GET", "url": "{base}/api/search", "base_env": "TOOL_TRACKER_BASE",
        "auth": {"type": "header", "header": "X-Api-Key", "env": ["TOOL_TRACKER_KEY"]}, "args": {"q": {"type": "str", "in": "query", "required": True}, "limit": {"type": "int", "in": "query", "required": False}},
        "example_args": {"q": "disk"}, "sample": {"items": [{"id": "T-1"}]}}
P = tools.tool_problems
def bad(**kw):
    s = copy.deepcopy(WRITE); s.update(kw); return P(s)
check("a well formed write tool and read tool pass", P(WRITE) == [] and P(READ) == [])
check("http is refused", any("https" in p for p in bad(url="http://tracker.example.com/api/{project}")))
check("a host not in allowed_hosts is refused", any("allowed_hosts" in p for p in bad(allowed_hosts=["other.example.com"])))
check("an IP address host is refused", any("IP address" in p or "not allowed" in p for p in bad(url="https://10.0.0.5/api/{project}", allowed_hosts=["10.0.0.5"])))
check("localhost is refused", any("not allowed" in p for p in bad(url="https://localhost/api/{project}", allowed_hosts=["localhost"])))
check("a user name or port in the url is refused", bad(url="https://u:p@tracker.example.com/api/{project}") and bad(url="https://tracker.example.com:8443/api/{project}"))
check("an argument in the host is refused", bad(url="https://{project}.example.com/x", allowed_hosts=["x.example.com"]))
check("a credential setting must be named TOOL_...: the Jira, Anthropic or Teams secrets cannot be reused", any("TOOL_" in p for p in bad(auth={"type": "bearer", "env": ["ANTHROPIC_API_KEY"]})) and any("TOOL_" in p for p in bad(auth={"type": "bearer", "env": ["JIRA_API_TOKEN"]})))
check("a base setting must be named TOOL_... too", any("TOOL_" in p for p in P({**READ, "base_env": "JIRA_BASE_URL"})))
check("auth needs the right number of settings", bad(auth={"type": "basic", "env": ["TOOL_A"]}) and bad(auth={"type": "bearer", "env": []}))
check("an unsafe auth header name is refused", bad(auth={"type": "header", "header": "Host", "env": ["TOOL_X1"]}))
check("a GET with a body argument is refused", P({**READ, "args": {**READ["args"], "b": {"type": "str", "in": "body"}}}))
check("a path placeholder must be a declared path argument", bad(url="https://tracker.example.com/api/{nope}"))
check("a sample answer is required", any("sample" in p for p in P({k: v for k, v in WRITE.items() if k != "sample"})) and any("example_args" in p for p in P({k: v for k, v in WRITE.items() if k != "example_args"})))
check("a bad method is refused", any("method" in p for p in bad(method="TRACE")))
check("limits are bounded", bad(max_calls=500) and bad(timeout=999))
check("a tool name needs the tool_ prefix", bad(name="create_ticket"))
# ---- render
R = lambda spec, args, env=None: tools.render(spec, args, env or {})
r = R(WRITE, {"project": "OPS", "summary": "Disk full", "urgent": True})
check("the request is built: path, typed body, fixed values", r["method"] == "POST" and r["url"] == "https://tracker.example.com/api/tickets/OPS" and r["body"] == {"title": "Disk full", "urgent": True, "source": "agent"} and "urgent" not in R(WRITE, {"project": "OPS", "summary": "s"})["body"])
check("a path argument is encoded and cannot change the path or host", R(WRITE, {"project": "../../admin?x=1#", "summary": "s"})["url"] == "https://tracker.example.com/api/tickets/..%2F..%2Fadmin%3Fx%3D1%23")
check("query arguments are encoded", R(READ, {"q": "a b&c=d", "limit": 5}, {"TOOL_TRACKER_BASE": "https://api.example.com"})["url"] == "https://api.example.com/api/search?q=a+b%26c%3Dd&limit=5")
def raises(f):
    try: f(); return False
    except tools.ToolError: return True
check("a missing, extra or wrongly typed argument is refused", raises(lambda: R(WRITE, {"summary": "x"})) and raises(lambda: R(WRITE, {"project": "a", "summary": "x", "zzz": 1})) and raises(lambda: R(WRITE, {"project": "a", "summary": 5})) and raises(lambda: R(READ, {"q": "x", "limit": True}, {"TOOL_TRACKER_BASE": "https://api.example.com"})))
check("a base setting that is not https, an IP or has credentials is refused", raises(lambda: R(READ, {"q": "x"}, {"TOOL_TRACKER_BASE": "http://api.example.com"})) and raises(lambda: R(READ, {"q": "x"}, {"TOOL_TRACKER_BASE": "https://10.1.1.1"})) and raises(lambda: R(READ, {"q": "x"}, {"TOOL_TRACKER_BASE": "https://u:p@api.example.com"})) and raises(lambda: R(READ, {"q": "x"}, {})))
check("even a spec that skipped validation cannot reach a host outside allowed_hosts", raises(lambda: R({**WRITE, "url": "https://evil.example.com/{project}"}, {"project": "a", "summary": "x"})))
rv = tools.review_request(WRITE)
check("the review shows the exact request, the credential's NAME and that it changes an outside system", rv["method"] == "POST" and "TOOL_TRACKER_TOKEN" in rv["credential"] and rv["writes_outside"] and rv["body"]["title"] == "Disk full")
check("pick walks nested data and lists", tools.pick({"a": {"b": [{"c": 7}]}}, {"x": "a.b.0.c", "y": "a.z"}) == {"x": 7, "y": None})

# ---- runner
log, secret = [], "s3cr3t-token-value"
def transport(req, headers, timeout):
    log.append((req, headers, timeout)); return 201, json.dumps({"data": {"id": "T-9"}, "echo": secret}).encode()
audit = []
env = {"TOOL_TRACKER_TOKEN": secret, "TOOL_TRACKER_BASE": "https://api.example.com", "TOOL_TRACKER_KEY": "key-abcdef"}
TL = {WRITE["name"]: WRITE, READ["name"]: READ}
demo = tools.ToolRunner(TL, "demo", env=env, transport=transport, audit=lambda e, **k: audit.append((e, k)))
d = demo.call("tool_create_ticket", {"project": "OPS", "summary": "x"})
check("demo runs never use the network and return the sample", not log and d["dry_run"] and d["data"] == WRITE["sample"] and "demo" in d["reason"])
live_ro = tools.ToolRunner(TL, "live", allow_writes=False, env=env, transport=transport, audit=lambda e, **k: audit.append((e, k)), run_label="r1")
w = live_ro.call("tool_create_ticket", {"project": "OPS", "summary": "x"})
check("a live outside change is NOT sent unless the box is ticked: it is shown as a dry run", not log and w["dry_run"] and w["write"] and "not allowed" in w["reason"] and w["request"]["url"].endswith("/OPS"))
rd = live_ro.call("tool_find_tickets", {"q": "disk"})
check("a live read is sent, with the credential in the header and a timeout", len(log) == 1 and log[0][1] == {"X-Api-Key": "key-abcdef"} and log[0][2] == 15 and not rd["dry_run"])
live = tools.ToolRunner(TL, "live", allow_writes=True, env=env, transport=transport, audit=lambda e, **k: audit.append((e, k)), run_label="r2")
w = live.call("tool_create_ticket", {"project": "OPS", "summary": "x"})
check("with the box ticked a live write is sent with a bearer header and the answer is picked", w["dry_run"] is False and w["data"] == {"id": "T-9"} and log[-1][1] == {"Authorization": f"Bearer {secret}"} and log[-1][0]["method"] == "POST")
check("the audit records tool, method, host, status and no secret", all(secret not in json.dumps(k) and "key-abcdef" not in json.dumps(k) for e, k in audit) and any(k.get("host") == "tracker.example.com" and k.get("status") == 201 for e, k in audit))
check("the call limit per run is enforced", raises(lambda: [live.call("tool_create_ticket", {"project": "OPS", "summary": "x"}) for _ in range(3)]))
nosec = tools.ToolRunner(TL, "live", allow_writes=True, env={}, transport=transport)
try: nosec.call("tool_create_ticket", {"project": "OPS", "summary": "x"}); msg = ""
except tools.ToolError as e: msg = str(e)
check("a missing credential names the setting and says where to add it", "TOOL_TRACKER_TOKEN" in msg and ".env" in msg)
def failing(req, headers, timeout): return 500, f"oops {secret} {headers.get('Authorization','')}".encode()
try: tools.ToolRunner(TL, "live", allow_writes=True, env=env, transport=failing).call("tool_create_ticket", {"project": "OPS", "summary": "x"}); msg = ""
except tools.ToolError as e: msg = str(e)
check("an HTTP error is reported with the status and the secret scrubbed", "HTTP 500" in msg and secret not in msg and "***" in msg)
check("an unknown tool is refused", raises(lambda: demo.call("tool_nope", {})))
import socket
real = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [(2, 1, 6, "", ("10.0.0.7", 443))]
try: tools._default_transport({"url": "https://tracker.example.com/x", "method": "GET", "body": None}, {}, 5); msg = ""
except tools.ToolError as e: msg = str(e)
socket.getaddrinfo = real
check("a host that resolves to a private address is refused by the real transport", "private address" in msg)

# ---- the engine: a write tool needs a gate, a read tool does not
BP = lambda gate: {"name": "ticket_flow", "version": 1, "state": {"summary": "str", "go": "bool", "created": "dict", "found": "dict"},
    "nodes": [{"id": "find", "type": "call_tool", "params": {"tool": "tool_find_tickets", "constants": {"q": "disk"}, "output": "found"}},
              {"id": "ok", "type": "human_gate", "params": {"prompt": "Create the ticket?", "key": "go", "record_by": False}},
              {"id": "create", "type": "call_tool", "params": {"tool": "tool_create_ticket", "inputs": ["summary"], "constants": {"project": "OPS"}, "output": "created"}}],
    "edges": ([{"from": "START", "to": "find"}, {"from": "find", "to": "ok"}, {"from": "ok", "to": "create", "when": {"rule": "flag_true", "args": {"field": "go"}}}, {"from": "ok", "to": "END", "default": True}, {"from": "create", "to": "END"}]
              if gate else [{"from": "START", "to": "find"}, {"from": "find", "to": "create"}, {"from": "create", "to": "END"}, {"from": "ok", "to": "END"}])}
REG = forge.extend(Registry(), [], [WRITE, READ])
bp_ok, e1 = parse(BP(True)); bp_no, e2 = parse(BP(False))
check("with a gate before the write the blueprint is valid", not e1 and validate(bp_ok, REG) == [])
check("a write tool reachable without a gate is rejected by the validator", any("without a human gate" in e for e in validate(bp_no, REG)))
bp_read, _e = parse({"name": "read_only_flow", "version": 1, "state": {"found": "dict"}, "nodes": [{"id": "find", "type": "call_tool", "params": {"tool": "tool_find_tickets", "constants": {"q": "disk"}, "output": "found"}}],
                     "edges": [{"from": "START", "to": "find"}, {"from": "find", "to": "END"}]})
check("a read tool needs no gate", validate(bp_read, REG) == [])
check("an unknown tool name is rejected", any("tools registry" in e for e in validate(parse({**BP(True), "nodes": [{**BP(True)["nodes"][0], "params": {"tool": "tool_nope", "output": "found"}}] + BP(True)["nodes"][1:]})[0], REG)))

# ---- the forge writes a tool; Studio runs it
BUILD = {"summary": "No existing node creates tickets, so one tool is defined and used behind a gate.", "needs_developer": [], "parts": [], "tools": [WRITE],
         "blueprint": {"name": "disk_ticket", "version": 1, "state": {"summary": "str", "go": "bool", "go_by": "str", "created": "dict"},
                       "nodes": [{"id": "ok", "type": "human_gate", "params": {"prompt": "Create this ticket?", "key": "go", "record_by": True}},
                                 {"id": "create", "type": "call_tool", "params": {"tool": "tool_create_ticket", "inputs": ["summary"], "constants": {"project": "OPS"}, "output": "created"}}],
                       "edges": [{"from": "START", "to": "ok"}, {"from": "ok", "to": "create", "when": {"rule": "flag_true", "args": {"field": "go"}}}, {"from": "ok", "to": "END", "default": True}, {"from": "create", "to": "END"}]},
         "launch": {"title": "Disk ticket", "checks": "Creates an ops ticket for a disk problem you describe.", "notifies": "Creates a ticket in the tracker after you approve.", "demo_from": "",
                    "inputs": [{"key": "summary", "label": "What is wrong", "type": "text", "default": "Disk full on server 4"}, {"key": "bogus", "label": "x", "type": "text"}]}}
rep = forge.check_build(BUILD, Registry())
check("a build with a tool passes: the tool is checked and the blueprint validated with it", rep["ok"] and rep["tools"][0]["ok"] and rep["tools"][0]["writes_outside"] and rep["tools"][0]["request"]["url"].endswith("/OPS"))
b2 = copy.deepcopy(BUILD); b2["blueprint"]["edges"] = [{"from": "START", "to": "create"}, {"from": "create", "to": "END"}, {"from": "ok", "to": "END"}]
check("a build that writes without a gate is not ok", not forge.check_build(b2, Registry())["ok"])
b3 = copy.deepcopy(BUILD); b3["tools"][0]["auth"] = {"type": "bearer", "env": ["JIRA_API_TOKEN"]}
check("a build whose tool reuses an existing secret is not ok", not forge.check_build(b3, Registry())["ok"])
b4 = copy.deepcopy(BUILD); b4["blueprint"]["nodes"] = b4["blueprint"]["nodes"][:1]; b4["blueprint"]["edges"] = [{"from": "START", "to": "ok"}, {"from": "ok", "to": "END"}]
check("a tool the blueprint does not use is not ok", any("tools not used" in e for e in forge.check_build(b4, Registry())["blueprint_errors"]))
GEN, AUD = tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "a.jsonl")
st = studio.Studio("t", call_model=lambda *a: copy.deepcopy(BUILD), gen_dir=GEN, audit_path=AUD)
v = st.forge_build("Create an ops ticket when I report a disk problem")
check("the draft lists the tool, its exact request and that it changes an outside system", v["ok"] and v["tools"][0]["report"]["request"]["host"] == "tracker.example.com" and v["writes_outside"] == ["tool_create_ticket"])
a0 = st.forge_approve(v["id"], "Riya")
check("approving a write tool needs a separate confirmation", a0["errors"] and "outside system" in a0["errors"][0] and "tool_create_ticket" not in st.reg.tools)
ap = st.forge_approve(v["id"], "Riya", True)
check("with the confirmation the tool and agent are registered", not ap["errors"] and ap["tools"] == ["tool_create_ticket"] and "tool_create_ticket" in st.reg.tools and ap["launchable"])
bp = {b["name"]: b for b in st.list_blueprints()}["disk_ticket"]
check("the agent needs no base agent: it is launchable, has its own input form (undeclared fields dropped) and says what it may change", bp["launchable"] and bp["live"] and [i["key"] for i in bp["inputs"]] == ["summary"] and "tracker.example.com" in bp["post_label"] and bp["posts"])
check("the registry lists the tool with host, credential NAME and write flag", any(t["name"] == "tool_create_ticket" and t["writes_outside"] and t["credential"] == "TOOL_TRACKER_TOKEN" and t["host"] == "tracker.example.com" for t in st.registry()["tools"]))
run = st.start("disk_ticket", "demo", {"summary": "Disk full on server 4"}, {})
check("a demo run pauses at the gate before any call", run["status"] == "paused" and run["pending"]["node"] == "ok" and "created" not in run["result"])
r2 = st.resume(run["id"], {"go": True, "by": "Riya"})
check("after approval the demo run 'calls' the tool without the network and says nothing was sent", r2["status"] == "done" and r2["outcome"] == "Demo: nothing sent" and r2["cards"][0]["title"] == "Calls to outside systems" and r2["cards"][0]["rows"][0][1].startswith("POST https://tracker.example.com/api/tickets/OPS"))
# live with a fake transport
sent = []
def fake_tx(req, headers, timeout): sent.append((req, headers)); return 201, json.dumps({"data": {"id": "T-7"}}).encode()
tools_default = tools._default_transport; tools._default_transport = fake_tx
os.environ["TOOL_TRACKER_TOKEN"] = "live-secret-value-123"
try:
    lv = st.start("disk_ticket", "live", {"summary": "Disk full"}, {"post": False}); lv2 = st.resume(lv["id"], {"go": True, "by": "Riya"})
    check("live without the box ticked: the approved call is shown, not sent", lv2["status"] == "done" and not sent and lv2["outcome"] == "Dry run: nothing sent")
    lv = st.start("disk_ticket", "live", {"summary": "Disk full"}, {"post": True}); lv2 = st.resume(lv["id"], {"go": True, "by": "Riya"})
    check("live with the box ticked: the call is sent once with the credential, and the run says so", lv2["status"] == "done" and len(sent) == 1 and sent[0][1] == {"Authorization": "Bearer live-secret-value-123"} and lv2["outcome"] == "Sent: an outside system was changed")
    dn = st.resume(st.start("disk_ticket", "live", {"summary": "x"}, {"post": True})["id"], {"go": False, "by": "Riya"})
    check("declining the gate sends nothing", len(sent) == 1 and dn["outcome"] != "Sent: an outside system was changed")
finally:
    tools._default_transport = tools_default
log = open(AUD).read()
check("the audit records the approval with write confirmation and the calls, and never a secret", "forge_approved" in log and '"confirmed_writes": true' in log and "tool_call" in log and "live-secret-value-123" not in log)
dump = json.dumps(st.runs[lv["id"]]["state"], default=str) + json.dumps(st.view(st.runs[lv["id"]]), default=str)
check("a secret never appears in a run's state or view", "live-secret-value-123" not in dump)
mdir = os.path.join(st.forge_root, "tools", "tool_create_ticket")
y = yaml.safe_load(open(os.path.join(mdir, "tool.yaml"))); y["url"] = "https://evil.example.com/{project}"; y["allowed_hosts"] = ["evil.example.com"]
yaml.safe_dump(y, open(os.path.join(mdir, "tool.yaml"), "w"))
st2 = studio.Studio("t", call_model=None, gen_dir=GEN, audit_path=AUD)
check("a tool file edited after approval (new host) is NOT loaded and Readiness says so", "tool_create_ticket" not in st2.reg.tools and st2.forge_problems and "changed after approval" in st2.forge_problems[0])
check("the agent that needs it cannot start", "error" in st2.start("disk_ticket", "demo", {"summary": "x"}, {}) or st2.start("disk_ticket", "demo", {"summary": "x"}, {})["status"] == "failed")
print(f"\n{n - fails}/{n} checks passed")
sys.exit(1 if fails else 0)
