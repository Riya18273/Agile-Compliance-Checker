"""Blueprint engine: registries, validation and compilation to LangGraph.

A blueprint is data. It can only use node types, rules and model roles that exist in
the registries, so a natural-language requirement can change the graph's shape but
cannot introduce new code.
"""
from __future__ import annotations

import os
from collections import defaultdict, deque
from typing import Any, Callable, Optional, TypedDict

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

HERE = os.path.dirname(os.path.abspath(__file__))
START_NAME, END_NAME = "START", "END"


# ---------- Registries ----------

def _load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


class Registry:
    def __init__(self, base: str = os.path.join(HERE, "registry")):
        self.node_types = _load_yaml(os.path.join(base, "node_types.yaml"))
        self.rules = _load_yaml(os.path.join(base, "rules.yaml"))
        self.models = _load_yaml(os.path.join(base, "models.yaml")).get("roles", {})
        self.tasks = _load_yaml(os.path.join(base, "prompts.yaml")).get("tasks", {})
        self.tools: dict = {}            # data-defined calls to outside systems (see tools.py); approved generated tools are added here

    def model_for(self, role: str) -> str:
        spec = self.models[role]
        return os.environ.get(spec["env"], spec["model"])

    def role_of(self, node) -> Optional[str]:
        """The model role a node uses: its own `role` param (generic model nodes) or the one fixed by its type."""
        spec = self.node_types.get(node.type, {})
        return node.params.get("role") or spec.get("model_role")


# ---------- Blueprint schema ----------

class Node(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    type: str
    params: dict[str, Any] = {}


class When(BaseModel):
    rule: str
    args: dict[str, Any] = {}


class Edge(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    from_: str = Field(alias="from")
    to: str
    when: Optional[When] = None
    default: bool = False


class Blueprint(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{2,60}$")
    version: int = 1
    state: dict[str, str]
    nodes: list[Node] = Field(min_length=1)
    edges: list[Edge] = Field(min_length=1)


# ---------- Validation (fail closed) ----------

def _rule_ok(rule_name: str, args: dict, reg: Registry, state: dict) -> Optional[str]:
    rule = reg.rules.get(rule_name)
    if rule is None:
        return f"unknown rule '{rule_name}'"
    spec = rule.get("args", {})
    for k, t in spec.items():
        if k not in args:
            return f"rule '{rule_name}' needs args.{k}"
        v = args[k]
        if t == "int" and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
            return f"rule '{rule_name}': args.{k} must be a positive integer"
        if t == "field" and v not in state:
            return f"rule '{rule_name}': args.{k} '{v}' is not a state field"
    for k in args:
        if k not in spec:
            return f"rule '{rule_name}': unexpected arg '{k}'"
    return None


def node_side_effect(node, reg: "Registry") -> bool:
    """True if the node changes an outside system: its type says so, or it calls a tool whose method is not GET or HEAD."""
    spec = reg.node_types.get(node.type, {})
    if spec.get("side_effect"):
        return True
    if spec.get("tool_param"):
        tool = reg.tools.get(node.params.get(spec["tool_param"]))
        return bool(tool) and str(tool.get("method", "GET")).upper() not in ("GET", "HEAD")
    return False


def _expand(names, params) -> list[str]:
    """Field names a node reads or writes. {key} and {output} come from one param, {inputs} from a list param."""
    key, output = params.get("key", "approved"), params.get("output", "")
    out: list[str] = []
    for n in names:
        if n == "{inputs}":
            out += [str(f) for f in params.get("inputs", [])]
        else:
            out.append(n.replace("{key}", key).replace("{output}", str(output)))
    return out


def validate(bp: Blueprint, reg: Registry) -> list[str]:
    errs: list[str] = []
    ids = [n.id for n in bp.nodes]
    if len(ids) != len(set(ids)):
        errs.append("duplicate node ids")
    if any(i in (START_NAME, END_NAME) for i in ids):
        errs.append("node ids START and END are reserved")
    known = set(ids) | {START_NAME, END_NAME}
    by_id = {n.id: n for n in bp.nodes}

    for n in bp.nodes:
        spec = reg.node_types.get(n.type)
        if spec is None:
            errs.append(f"{n.id}: unknown node type '{n.type}'")
            continue
        allowed = spec.get("params", {})
        for k, v in n.params.items():
            if k not in allowed:
                errs.append(f"{n.id}: param '{k}' is not allowed for type '{n.type}'")
        for k, meta in allowed.items():
            if meta.get("required") and k not in n.params:
                errs.append(f"{n.id}: missing required param '{k}'")
            if meta.get("registry") and k in n.params:
                known_names = {"tasks": reg.tasks, "models": reg.models, "tools": reg.tools}[meta["registry"]]
                if n.params[k] not in known_names:
                    errs.append(f"{n.id}: param '{k}' = '{n.params[k]}' is not in the {meta['registry']} registry")
        used = _expand(spec.get("writes", []) + spec.get("reads", []), n.params)
        for flag, names in spec.get("writes_if", {}).items():
            if n.params.get(flag):
                used += _expand(names, n.params)
        for f in used + list(n.params.get("patch_fields", [])):
            if f not in bp.state:
                errs.append(f"{n.id}: field '{f}' is used by type '{n.type}' but is not declared in state")
        role = reg.role_of(n)
        if role and role not in reg.models:
            errs.append(f"{n.id}: model role '{role}' is not in the model registry")

    starts = [e for e in bp.edges if e.from_ == START_NAME]
    if len(starts) != 1:
        errs.append("exactly one edge must start from START")
    for e in bp.edges:
        if e.from_ not in known or e.to not in known:
            errs.append(f"edge {e.from_} -> {e.to}: unknown node")
        if e.from_ == END_NAME:
            errs.append("no edges may start from END")
        if e.when and e.default:
            errs.append(f"edge {e.from_} -> {e.to}: an edge cannot be both conditional and default")
        if e.when:
            msg = _rule_ok(e.when.rule, e.when.args, reg, bp.state)
            if msg:
                errs.append(f"edge {e.from_} -> {e.to}: {msg}")

    out = defaultdict(list)
    for e in bp.edges:
        out[e.from_].append(e)
    for src, edges in out.items():
        if src == END_NAME:
            continue
        defaults = [e for e in edges if e.default or e.when is None]
        if len(defaults) != 1:
            errs.append(f"{src}: needs exactly one default (unconditioned) outgoing edge, found {len(defaults)}")
    for n in bp.nodes:
        if n.id not in out:
            errs.append(f"{n.id}: has no outgoing edge")

    # Reachability from START
    seen, q = set(), deque([START_NAME])
    while q:
        cur = q.popleft()
        for e in out.get(cur, []):
            if e.to not in seen:
                seen.add(e.to); q.append(e.to)
    for n in bp.nodes:
        if n.id not in seen:
            errs.append(f"{n.id}: not reachable from START")

    # Side effects must be preceded by a human gate on every path
    gate_ids = {n.id for n in bp.nodes if reg.node_types.get(n.type, {}).get("pauses")}
    for n in bp.nodes:
        if node_side_effect(n, reg):
            if _reachable_without_gate(out, gate_ids, n.id):
                errs.append(f"{n.id}: side effect reachable from START without a human gate")

    # Every cycle must pass through a budgeted (bounded) edge
    unbounded = {}
    for e in bp.edges:
        if e.when and e.when.rule and reg.rules.get(e.when.rule, {}).get("op") == "budget":
            continue
        unbounded.setdefault(e.from_, []).append(e.to)
    if _has_cycle(unbounded):
        errs.append("a loop has no budget: every cycle must pass through a budget-limited edge")

    return errs


def _reachable_without_gate(out, gates, target) -> bool:
    """True if target can be reached from START along a path with no human gate."""
    q, seen = deque([START_NAME]), {START_NAME}
    while q:
        cur = q.popleft()
        if cur == target:
            return True
        if cur in gates and cur != START_NAME:
            continue
        for e in out.get(cur, []):
            if e.to not in seen:
                seen.add(e.to); q.append(e.to)
    return False


def _has_cycle(adj: dict) -> bool:
    WHITE, GREY, BLACK = 0, 1, 2
    color = defaultdict(int)

    def dfs(u):
        color[u] = GREY
        for v in adj.get(u, []):
            if color[v] == GREY:
                return True
            if color[v] == WHITE and dfs(v):
                return True
        color[u] = BLACK
        return False

    return any(color[u] == WHITE and dfs(u) for u in list(adj))


def parse(data: dict) -> tuple[Optional[Blueprint], list[str]]:
    try:
        return Blueprint.model_validate(data), []
    except ValidationError as exc:
        return None, [f"schema: {err['loc']} {err['msg']}" for err in exc.errors()]


# ---------- Compilation ----------

def _rule_fn(rule_name: str, args: dict, reg: Registry) -> Callable[[dict], bool]:
    rule = reg.rules[rule_name]
    field = args.get("field", rule.get("field"))
    counter = args.get("counter", rule.get("counter"))

    def check(state: dict) -> bool:
        v = state.get(field)
        op = rule["op"]
        if op == "non_empty":
            return bool(v)
        if op == "empty":
            return not v
        if op == "equals":
            return v == rule["value"]
        if op == "budget":
            # counter counts attempts already made; at most `budget` loops are allowed
            return bool(v) and state.get(counter, 0) <= args["budget"]
        raise ValueError(f"unknown rule operator {op}")

    return check


def compile_blueprint(bp: Blueprint, reg: Registry, impls: dict, ctx: Any):
    """Build a LangGraph StateGraph from a validated blueprint."""
    from langgraph.graph import END, START, StateGraph

    errs = validate(bp, reg)
    if errs:
        raise ValueError("blueprint is invalid:\n  " + "\n  ".join(errs))

    State = TypedDict("State", {k: Any for k in bp.state}, total=False)
    builder = StateGraph(State)

    for n in bp.nodes:
        spec = reg.node_types[n.type]
        impl = impls[spec["impl"]]
        role = reg.role_of(n)

        def make(impl=impl, params=dict(n.params), role=role):
            def run(state):
                return impl(state, params, ctx, role)
            return run

        builder.add_node(n.id, make())

    out = defaultdict(list)
    for e in bp.edges:
        out[e.from_].append(e)

    for src, edges in out.items():
        s = START if src == START_NAME else src
        conditional = [e for e in edges if e.when is not None]
        default = [e for e in edges if e.when is None or e.default]
        if not conditional:
            builder.add_edge(s, END if default[0].to == END_NAME else default[0].to)
            continue
        rules = [(_rule_fn(e.when.rule, e.when.args, reg), e.to) for e in conditional]
        fallback = default[0].to
        path_map = {t: (END if t == END_NAME else t) for _, t in rules}
        path_map[fallback] = END if fallback == END_NAME else fallback

        def route(state, rules=rules, fallback=fallback):
            for check, target in rules:
                if check(state):
                    return target
            return fallback

        builder.add_conditional_edges(s, route, path_map)

    return builder


def compile_app(bp: Blueprint, reg: Registry, impls: dict, ctx: Any, checkpointer=None):
    from langgraph.checkpoint.memory import InMemorySaver
    return compile_blueprint(bp, reg, impls, ctx).compile(checkpointer=checkpointer or InMemorySaver())
