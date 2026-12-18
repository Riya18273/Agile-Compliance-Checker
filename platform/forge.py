"""The forge: a natural-language requirement -> the missing registry parts, their logic, and a blueprint that uses them.

What the model may write: pure node implementations. A generated part reads the run's state and returns new state. It
cannot reach the network, files, environment, Jira, Teams or a model: data comes from the existing read nodes, and a
requirement that needs a new data source or a new way to send is listed as "needs a developer", never faked.

Nothing is active until a named person approves it. Before they see it, every part is
  1. scanned (allowed imports only, no dynamic code, no I/O, no unbounded loops),
  2. run against its own test cases in a separate process with a time limit,
  3. used in a blueprint that passes the engine's validation (reads/writes declared, gates, reachability).
An approved part is stored with a hash of its code. If the file changes afterwards it is refused at load time.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Callable, Optional

import yaml

import tools as toolslib
from engine import Registry, _expand, parse, validate

HERE = os.path.dirname(os.path.abspath(__file__))
GEN_ROOT = os.path.join(HERE, "generated")
PREFIX = "gen_"
MAX_REPAIRS = 2
MAX_CODE = 6000
TEST_SECONDS = 10

ALLOWED_IMPORTS = {"re", "math", "json", "datetime", "collections", "itertools", "statistics", "functools", "decimal", "fractions"}
BANNED_ATTRS = {"format", "format_map", "mro", "gi_frame", "cr_frame", "tb_frame", "f_globals", "f_locals"}
BANNED_NAMES = {"eval", "exec", "compile", "open", "__import__", "input", "globals", "locals", "vars", "getattr", "setattr", "delattr", "breakpoint",
                "exit", "quit", "memoryview", "help", "dir", "type", "super", "classmethod", "staticmethod", "property"}
ALLOWED_CTX_ATTRS = {"today"}
SAFE_BUILTINS = ("len range min max sum sorted enumerate zip any all abs round str int float bool list dict set tuple frozenset isinstance reversed map filter "
                 "repr divmod pow slice iter next ord chr hash bytes bytearray None True False Exception ValueError KeyError TypeError IndexError ZeroDivisionError "
                 "AttributeError StopIteration").split()
FORBIDDEN_FLAGS = ("side_effect", "pauses", "model_role")
PART_NAME = re.compile(r"^gen_[a-z][a-z0-9_]{2,40}$")


# ---------------------------------------------------------------- scan

def scan(code: str) -> list[str]:
    """Static checks on a part's source. Returns problems; an empty list means it may be tested."""
    if not isinstance(code, str) or not code.strip():
        return ["the code is empty"]
    if len(code) > MAX_CODE:
        return [f"the code is {len(code)} characters; the limit is {MAX_CODE}"]
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"the code does not parse: {e.msg} (line {e.lineno})"]
    problems: list[str] = []
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    impls = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "impl"]
    if len(impls) != 1:
        problems.append("the code must define exactly one top-level function: def impl(state, params, ctx, role)")
    elif [a.arg for a in impls[0].args.args] != ["state", "params", "ctx", "role"]:
        problems.append("impl must take exactly (state, params, ctx, role)")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    problems.append(f"import of '{a.name}' is not allowed (allowed: {', '.join(sorted(ALLOWED_IMPORTS))})")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS or node.level:
                problems.append(f"import from '{node.module}' is not allowed")
            if any(a.name == "*" for a in node.names):
                problems.append("'import *' is not allowed")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            problems.append("global and nonlocal are not allowed")
        elif isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith, ast.Yield, ast.YieldFrom)):
            problems.append("async code and generators are not allowed")
        elif isinstance(node, ast.While):
            problems.append("'while' loops are not allowed: loop over the data with 'for'")
        elif isinstance(node, ast.ClassDef):
            problems.append("classes are not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in BANNED_ATTRS:
                problems.append(f"attribute '{node.attr}' is not allowed")
            if isinstance(node.value, ast.Name) and node.value.id == "ctx" and node.attr not in ALLOWED_CTX_ATTRS:
                problems.append(f"ctx.{node.attr} is not allowed: a generated part may only call ctx.today()")
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES:
                problems.append(f"'{node.id}' is not allowed")
            if node.id.startswith("__"):
                problems.append(f"'{node.id}' is not allowed")
            if node.id == "ctx" and isinstance(node.ctx, ast.Load) and not (isinstance(parents.get(node), ast.Attribute) and parents[node].attr in ALLOWED_CTX_ATTRS):
                problems.append("ctx may only be used as ctx.today()")
    return sorted(set(problems))


# ---------------------------------------------------------------- restricted execution

def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):          # noqa: A002
    if name.split(".")[0] not in ALLOWED_IMPORTS or level:
        raise ImportError(f"import of '{name}' is not allowed")
    import types
    mod = __import__(name, globals, locals, (), 0)
    # A proxy with only the public non-module names: `re.enum.sys.modules[...]` style routes to other modules are not reachable.
    public = {k: v for k, v in vars(mod).items() if not k.startswith("_") and not isinstance(v, types.ModuleType)}
    missing = [f for f in (fromlist or ()) if f not in public]
    if missing:
        raise ImportError(f"cannot import {missing} from '{name}'")
    return types.SimpleNamespace(**public)


def build_impl(code: str):
    """Compile an already-scanned part into its function, with a reduced set of builtins."""
    import builtins
    safe = {n: getattr(builtins, n) for n in SAFE_BUILTINS if hasattr(builtins, n)}
    safe["__import__"] = _guarded_import
    ns = {"__builtins__": safe, "__name__": "generated_part"}
    exec(compile(code, "<generated part>", "exec"), ns)                                      # noqa: S102 - scanned and restricted above
    return ns["impl"]


class Today:
    """The only thing a generated part can take from ctx."""
    def __init__(self, fn):
        self._fn = fn

    def today(self):
        return self._fn()


def plain(v, depth=0):
    """State as a generated part sees it: JSON-like data. Objects (a Jira issue, a sprint) become dicts, dates become ISO text."""
    import dataclasses
    import datetime as dt
    if depth > 12:
        return str(v)
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict):
        return {str(k): plain(x, depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [plain(x, depth + 1) for x in v]
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {f.name: plain(getattr(v, f.name), depth + 1) for f in dataclasses.fields(v)}
    if hasattr(v, "__dict__"):
        return {k: plain(x, depth + 1) for k, x in vars(v).items() if not k.startswith("_")}
    return str(v)


def checked_impl(name: str, code: str, writes_for: Callable[[dict], list[str]], today_fn):
    """The function the engine calls: copies the state in, and refuses an answer that is not a dict of declared fields."""
    fn = build_impl(code)

    def run(state, params, ctx, role):
        out = fn(plain(dict(state)), plain(dict(params)), Today(today_fn(ctx)), role)
        if not isinstance(out, dict):
            raise ValueError(f"{name} must return a dict of state updates, not {type(out).__name__}")
        allowed = set(writes_for(params))
        extra = set(out) - allowed
        if extra:
            raise ValueError(f"{name} wrote fields it did not declare: {sorted(extra)}")
        json.dumps(out, default=str)
        return out
    return run


def _today_of(ctx):
    return getattr(ctx, "today", None) or (lambda: __import__("datetime").date.today())


# ---------------------------------------------------------------- tests in a separate process

_SANDBOX = r'''
import json, sys, datetime
sys.path.insert(0, sys.argv[1])
import forge
req = json.load(sys.stdin)
res = []
try:
    fn = forge.build_impl(req["code"])
except Exception as e:
    print(json.dumps({"load_error": f"{type(e).__name__}: {e}"})); sys.exit(0)
class Ctx:
    def today(self): return datetime.date(2026, 12, 15)
for t in req["tests"]:
    try:
        out = fn(json.loads(json.dumps(t.get("state", {}))), json.loads(json.dumps(t.get("params", {}))), forge.Today(Ctx().today), None)
        if not isinstance(out, dict):
            res.append({"name": t["name"], "ok": False, "why": "returned " + type(out).__name__ + ", not a dict"}); continue
        json.dumps(out, default=str)
        bad = [k for k, v in t.get("expect", {}).items() if json.loads(json.dumps(out.get(k), default=str)) != v]
        extra = sorted(set(out) - set(req["writes"]))
        why = ("; ".join([f"{k}: expected {t['expect'][k]!r}, got {out.get(k)!r}" for k in bad] + ([f"wrote undeclared fields {extra}"] if extra else [])))
        res.append({"name": t["name"], "ok": not why, "why": why})
    except Exception as e:
        res.append({"name": t["name"], "ok": False, "why": f"{type(e).__name__}: {str(e)[:200]}"})
print(json.dumps({"results": res}))
'''


def run_tests(code: str, tests: list[dict], writes: list[str]) -> tuple[list[dict], Optional[str]]:
    """(results, load_error). Runs in its own interpreter with a time and memory limit; a hang or crash fails the part."""
    if not tests:
        return [], "the part has no test cases"
    payload = json.dumps({"code": code, "tests": tests, "writes": writes})
    pre = None
    try:
        import resource  # noqa: F401

        def pre():                                                                                  # pragma: no cover - runs in the child
            import resource as r
            r.setrlimit(r.RLIMIT_CPU, (TEST_SECONDS, TEST_SECONDS))
            r.setrlimit(r.RLIMIT_AS, (1 << 30, 1 << 30))
    except ImportError:                                                                             # Windows has no resource module; the timeout still applies
        pre = None
    try:
        p = subprocess.run([sys.executable, "-I", "-c", _SANDBOX, HERE], input=payload, capture_output=True, text=True, timeout=TEST_SECONDS,
                           preexec_fn=pre if pre and os.name == "posix" else None)
    except subprocess.TimeoutExpired:
        return [], f"the tests did not finish in {TEST_SECONDS} seconds"
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return [], "the tests crashed: " + (p.stderr.strip().splitlines() or ["no output"])[-1][:200]
    return out.get("results", []), out.get("load_error")


# ---------------------------------------------------------------- spec checks

def part_problems(part: dict, reg: Registry) -> list[str]:
    """Everything wrong with a proposed part except its code and tests."""
    out: list[str] = []
    name = part.get("name", "")
    if not PART_NAME.match(name or ""):
        out.append(f"part name '{name}' must look like gen_<what_it_does> (lowercase, digits, underscores)")
    elif name in reg.node_types and not reg.node_types[name].get("generated"):
        out.append(f"'{name}' is already a registered node type")
    for fld in FORBIDDEN_FLAGS:
        if part.get(fld):
            out.append(f"a generated part cannot set {fld}: parts that send, wait for a person or call a model need a developer")
    if not str(part.get("description", "")).strip():
        out.append(f"{name}: a description is required")
    params = part.get("params") or {}
    if not isinstance(params, dict) or any(not isinstance(v, dict) or v.get("type") not in ("str", "int", "float", "bool", "list", "dict") for v in params.values()):
        out.append(f"{name}: params must map a name to {{type: str|int|float|bool|list|dict, required, description}}")
    for k in ("reads", "writes"):
        if not isinstance(part.get(k, []), list) or not all(isinstance(x, str) for x in part.get(k, [])):
            out.append(f"{name}: {k} must be a list of field names")
    if not part.get("writes"):
        out.append(f"{name}: a part must write at least one state field")
    if len(part.get("tests") or []) < 2:
        out.append(f"{name}: give at least two test cases (one normal, one edge case)")
    return out


def spec_of(part: dict) -> dict:
    return {"impl": "gen:" + part["name"], "generated": True, "description": part["description"].strip(), "params": part.get("params") or {},
            "reads": list(part.get("reads") or []), "writes": list(part.get("writes") or [])}


def extend(reg: Registry, parts: list[dict], tools: Optional[list[dict]] = None) -> Registry:
    """A copy of the registry with the parts and tools added (draft or approved)."""
    r = copy.copy(reg)
    r.node_types = {**reg.node_types, **{p["name"]: spec_of(p) for p in parts}}
    r.tools = {**reg.tools, **{t["name"]: t for t in (tools or [])}}
    return r


def check_part(part: dict, reg: Registry) -> dict:
    problems = part_problems(part, reg)
    problems += scan(part.get("code", ""))
    results, load_error = ([], None)
    if not problems:
        results, load_error = run_tests(part["code"], part.get("tests") or [], list(part.get("writes") or []))
        if load_error:
            problems.append(load_error)
        problems += [f"test '{r['name']}' failed: {r['why']}" for r in results if not r["ok"]]
    return {"name": part.get("name"), "problems": problems, "tests": results, "ok": not problems}


def check_tool(spec: dict, reg: Registry) -> dict:
    """A tool is checked as data: well formed, and rendered from its example arguments so the review shows the exact request."""
    problems = toolslib.tool_problems(spec, existing=set(reg.tools))
    request = None
    if not problems:
        try:
            request = toolslib.review_request(spec)
        except toolslib.ToolError as e:
            problems.append(f"{spec.get('name')}: {e}")
    return {"name": spec.get("name"), "problems": problems, "request": request, "writes_outside": toolslib.is_write(spec) if spec.get("method") else False, "ok": not problems}


def check_build(build: dict, reg: Registry) -> dict:
    """Full check of a proposed build: every part, then the blueprint with the parts added to the registry."""
    parts = build.get("parts") or []
    tool_specs = build.get("tools") or []
    names = [p.get("name") for p in parts]
    reports = [check_part(p, reg) for p in parts]
    treports = [check_tool(t, reg) for t in tool_specs]
    errors: list[str] = []
    if len(set(names)) != len(names):
        errors.append("two parts share a name")
    if len({t.get("name") for t in tool_specs}) != len(tool_specs):
        errors.append("two tools share a name")
    bp, bperrs = (None, ["no blueprint was proposed"]) if not build.get("blueprint") else parse(build["blueprint"])
    if bp is not None and not any(r["problems"] for r in reports) and not any(r["problems"] for r in treports):
        bperrs = validate(bp, extend(reg, parts, tool_specs))
    unused = [n for n in names if bp is not None and n not in {x.type for x in bp.nodes}]
    if unused:
        bperrs = list(bperrs) + [f"parts not used by the blueprint: {unused}"]
    used_tools = {x.params.get("tool") for x in bp.nodes if x.type == "call_tool"} if bp is not None else set()
    unused_t = [t.get("name") for t in tool_specs if t.get("name") not in used_tools]
    if unused_t:
        bperrs = list(bperrs) + [f"tools not used by the blueprint: {unused_t}"]
    return {"parts": reports, "tools": treports, "blueprint": bp, "blueprint_errors": bperrs, "errors": errors,
            "ok": all(r["ok"] for r in reports) and all(r["ok"] for r in treports) and not bperrs and not errors}


# ---------------------------------------------------------------- the model call

SYSTEM = """You build agents from a requirement. Call submit_build once.
1. Reuse existing node types wherever they do the work. Read the catalog first.
2. For logic that does not exist, write a new PART: a pure Python function that reads the run's state and returns a dict of new state.
   - Name it gen_<what_it_does>. Declare params, reads (state fields it uses) and writes (state fields it returns). It may only return declared writes.
   - Code: exactly one top-level `def impl(state, params, ctx, role):`, plus helpers if needed. Imports only from: re, math, json, datetime, collections, itertools, statistics, functools, decimal, fractions. Do not use str.format; use f-strings.
   - No I/O, network, files, environment, classes, while loops, dynamic code or dunder attributes. The only use of ctx is ctx.today().
   - A part cannot fetch data, send a message, pause for a person or call a model. Get data from existing read nodes in the catalog; send through existing gated nodes.
   - Give at least two tests per part: state and params in, expected values for the fields that matter.
3. For anything that must reach an outside system (read OR write: create a ticket, post a message, call an API), define a TOOL: data, not code. Fields:
   name (tool_<what_it_does>), description, method (GET HEAD POST PUT PATCH DELETE), url (https://host/path/{arg}, or {base}/path when the host comes from a setting),
   allowed_hosts (the exact host), base_env (only with {base}), auth {type: none|bearer|basic|header, env: [TOOL_<NAME>...], header}, args {name: {type, in: path|query|body, required, description}},
   body (optional object; values may be "{arg}"), response {pick: {out_name: "a.b.0.c"}}, example_args, sample (what a demo run returns), max_calls, timeout.
   Credentials: only settings named TOOL_<NAME> (the person adds them to .env; you never see them). Never reuse another secret. Any method but GET or HEAD changes an outside system:
   put a human_gate before it. Use the tool in the blueprint with a call_tool node: params tool, inputs (state fields sent as arguments of the same name), constants, output.
   Use a tool only when an existing node does not already do the job. Never invent an API you are not sure of: if the requirement does not give you the address and the call, list that in needs_developer.
4. If the requirement needs something no part or tool can do (a new data source, a new field Jira does not return, a new place to send), list it in needs_developer with the reason. Do not fake it.
5. Return the blueprint (a mapping with name, version, state, nodes, edges) that wires reused nodes and your parts together. Declare every field a node reads or writes in state.
   Checks write their result to a state field `findings`: a list of {item, finding, fix} (plain text each) so the Compliance Agent page can show it.
   Put a human gate before any step that changes an outside system, and bound every loop with a budget rule.
6. State values reach a part as plain JSON-like data: objects become dicts and dates become ISO text (2026-12-15 or 2026-12-15T09:00:00). Write tests with the same shapes.
   sprint_set = {"closed": [{"sprint": {id, name, state, start, end, ...}, "issues": [ISSUE...], "error": ""}], "active": {same shape}}.
   ISSUE = {key, summary, type, status, status_category (new|indeterminate|done), points (number or null), assignee (text or null), description, ac_text,
   labels [text], links [{type, direction, key, status_category}], subtask_types [text], parent (key or null), time_spent_seconds, epic, updated, created}.
   rules = the team's rules mapping (may be empty); read from it with .get and defaults.
7. Return launch: title, checks (one plain sentence on what the agent does), notifies (one plain sentence on what it changes or who hears about it, or 'Nothing outside this report'), demo_from (the existing agent whose sample data this can run on, or an empty string if it needs none, for example an agent that only uses tools), and inputs: the state fields the person fills in to start it, each {key, label, type: text|number|bool, default}."""

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "What was reused and what is new, in two or three sentences"},
        "needs_developer": {"type": "array", "items": {"type": "string"}},
        "parts": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "description": {"type": "string"},
            "params": {"type": "object"}, "reads": {"type": "array", "items": {"type": "string"}}, "writes": {"type": "array", "items": {"type": "string"}},
            "code": {"type": "string"},
            "tests": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "state": {"type": "object"}, "params": {"type": "object"}, "expect": {"type": "object"}}, "required": ["name", "state", "expect"]}}},
            "required": ["name", "description", "code", "tests", "writes"]}},
        "tools": {"type": "array", "items": {"type": "object"}},
        "blueprint": {"type": "object"},
        "launch": {"type": "object", "properties": {"title": {"type": "string"}, "checks": {"type": "string"}, "notifies": {"type": "string"}, "demo_from": {"type": "string"},
                                                    "inputs": {"type": "array", "items": {"type": "object"}}}},
    },
    "required": ["summary", "parts", "blueprint"],
}


def generate_build(requirement: str, reg: Registry, call_model: Callable[[str, str, str, dict], dict], catalog_fn, model_role: str = "architect"):
    """Returns (build, report). `build` is the model's last proposal, `report` the checks on it. Repairs go back to the model with every error."""
    prompt = f"{catalog_fn(reg)}\n\nEXISTING AGENTS (for launch.demo_from): see names used in the catalog's blueprints.\n\nREQUIREMENT:\n{requirement}"
    errors: list[str] = []
    build, report = None, None
    for _ in range(MAX_REPAIRS + 1):
        user = prompt if not errors else prompt + "\n\nYour last build was rejected:\n- " + "\n- ".join(errors) + "\nReturn a corrected build."
        build = call_model(reg.model_for(model_role), SYSTEM, user, SCHEMA)
        report = check_build(build, reg)
        errors = report["blueprint_errors"] + report["errors"] + [f"{r['name']}: {p}" for r in report["parts"] + report["tools"] for p in r["problems"]]
        if report["ok"]:
            break
    return build, report


# ---------------------------------------------------------------- storage: drafts and approved parts

def _ids(root):
    os.makedirs(root, exist_ok=True)
    return root


def digest(part: dict) -> str:
    h = hashlib.sha256()
    h.update(json.dumps({"spec": spec_of(part), "code": part["code"]}, sort_keys=True).encode())
    return h.hexdigest()


def save_draft(draft_id: str, record: dict, root: str = GEN_ROOT) -> None:
    d = _ids(os.path.join(root, "drafts"))
    with open(os.path.join(d, draft_id + ".json"), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=1, default=str)


def load_draft(draft_id: str, root: str = GEN_ROOT) -> Optional[dict]:
    if not re.fullmatch(r"[a-f0-9]{8,16}", draft_id or ""):
        return None
    p = os.path.join(root, "drafts", draft_id + ".json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def list_drafts(root: str = GEN_ROOT) -> list[dict]:
    d = os.path.join(root, "drafts")
    out = []
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith(".json"):
            try:
                r = json.load(open(os.path.join(d, f), encoding="utf-8"))
                out.append({"id": f[:-5], "requirement": r.get("requirement", "")[:200], "parts": [p["name"] for p in r["build"].get("parts", [])] + [t["name"] for t in r["build"].get("tools", [])], "created": r.get("created")})
            except (ValueError, KeyError):
                continue
    return list(reversed(out))


def delete_draft(draft_id: str, root: str = GEN_ROOT) -> bool:
    if not re.fullmatch(r"[a-f0-9]{8,16}", draft_id or ""):
        return False
    p = os.path.join(root, "drafts", draft_id + ".json")
    if os.path.exists(p):
        os.remove(p)
        return True
    return False


def approve_parts(parts: list[dict], by: str, requirement: str, root: str = GEN_ROOT) -> list[str]:
    """Write approved parts (code, spec, tests and a manifest with the code hash). The caller has already re-checked them."""
    base = _ids(os.path.join(root, "parts"))
    written = []
    for p in parts:
        d = os.path.join(base, p["name"])
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "impl.py"), "w", encoding="utf-8").write(p["code"])
        yaml.safe_dump({p["name"]: {k: v for k, v in spec_of(p).items() if k != "generated"}}, open(os.path.join(d, "part.yaml"), "w", encoding="utf-8"), sort_keys=False)
        json.dump(p.get("tests") or [], open(os.path.join(d, "tests.json"), "w", encoding="utf-8"), indent=1)
        json.dump({"name": p["name"], "sha256": digest(p), "approved_by": by, "approved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
                   "requirement": requirement[:500]}, open(os.path.join(d, "manifest.json"), "w", encoding="utf-8"), indent=1)
        written.append(p["name"])
    return written


def load_approved(root: str = GEN_ROOT) -> tuple[list[dict], list[dict], list[str]]:
    """(parts, manifests, problems). A part whose files changed since approval, or that no longer scans, is refused and reported."""
    base = os.path.join(root, "parts")
    parts, manifests, problems = [], [], []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, name)
        try:
            spec = yaml.safe_load(open(os.path.join(d, "part.yaml"), encoding="utf-8"))[name]
            code = open(os.path.join(d, "impl.py"), encoding="utf-8").read()
            man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
            part = {"name": name, "code": code, "description": spec["description"], "params": spec.get("params") or {}, "reads": spec.get("reads") or [], "writes": spec.get("writes") or []}
            if digest(part) != man.get("sha256"):
                problems.append(f"{name}: its files changed after approval, so it is not loaded. Review it again.")
                continue
            sp = scan(code)
            if sp:
                problems.append(f"{name}: {sp[0]}")
                continue
            parts.append(part)
            manifests.append(man)
        except (OSError, KeyError, ValueError, TypeError) as e:
            problems.append(f"{name}: cannot be read ({type(e).__name__})")
    return parts, manifests, problems


def tool_digest(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()


def approve_tools(tool_specs: list[dict], by: str, requirement: str, root: str = GEN_ROOT) -> list[str]:
    base = _ids(os.path.join(root, "tools"))
    for t in tool_specs:
        d = os.path.join(base, t["name"])
        os.makedirs(d, exist_ok=True)
        yaml.safe_dump(t, open(os.path.join(d, "tool.yaml"), "w", encoding="utf-8"), sort_keys=False)
        json.dump({"name": t["name"], "sha256": tool_digest(t), "approved_by": by, "approved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
                   "writes_outside": toolslib.is_write(t), "host": (urllib_host(t)), "requirement": requirement[:500]}, open(os.path.join(d, "manifest.json"), "w", encoding="utf-8"), indent=1)
    return [t["name"] for t in tool_specs]


def urllib_host(t: dict) -> str:
    import urllib.parse
    return urllib.parse.urlsplit(str(t.get("url", ""))).hostname or ("(from " + str(t.get("base_env")) + ")" if t.get("base_env") else "")


def load_approved_tools(root: str = GEN_ROOT) -> tuple[list[dict], list[dict], list[str]]:
    """(tools, manifests, problems). A tool whose file changed since approval, or that no longer passes its checks, is refused and reported."""
    base = os.path.join(root, "tools")
    out, mans, problems = [], [], []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, name)
        try:
            spec = yaml.safe_load(open(os.path.join(d, "tool.yaml"), encoding="utf-8"))
            man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
            if tool_digest(spec) != man.get("sha256"):
                problems.append(f"{name}: its file changed after approval, so it is not loaded. Review it again.")
                continue
            p = toolslib.tool_problems(spec)
            if p:
                problems.append(p[0])
                continue
            out.append(spec)
            mans.append(man)
        except (OSError, KeyError, ValueError, TypeError) as e:
            problems.append(f"{name}: cannot be read ({type(e).__name__})")
    return out, mans, problems


def impl_table(parts: list[dict]) -> dict:
    """Implementation functions for approved parts, keyed like the registry's impl field."""
    out = {}
    for p in parts:
        out["gen:" + p["name"]] = checked_impl(p["name"], p["code"], lambda params, p=p: _expand(p["writes"], params), _today_of)
    return out
