"""Natural-language requirement -> validated blueprint.

The architect model proposes a blueprint as a tool call. The result must pass the
schema and the registry validation. Failures go back to the model for repair, up
to MAX_REPAIRS times. Nothing that fails validation is returned.
"""
from __future__ import annotations

import json
from typing import Callable, Optional

from engine import Blueprint, Registry, parse, validate

MAX_REPAIRS = 2


def catalog(reg: Registry) -> str:
    lines = ["NODE TYPES (use only these):"]
    for name, spec in reg.node_types.items():
        params = ", ".join(f"{k}{' (required)' if m.get('required') else ''}" for k, m in spec.get("params", {}).items()) or "none"
        extra = []
        if spec.get("model_role"): extra.append(f"model_role={spec['model_role']}")
        if spec.get("pauses"): extra.append("pauses for a human")
        if spec.get("side_effect"): extra.append("side effect: needs a human gate before it")
        io = f" reads={spec.get('reads', [])} writes={spec.get('writes', [])}" if spec.get("reads") or spec.get("writes") else ""
        lines.append(f"- {name}: {spec.get('description','')} params: {params}. {'; '.join(extra)}{io}")
    lines.append("\nRULES (use only these names in edges):")
    for name, r in reg.rules.items():
        target = f"field={r['field']}" if "field" in r else "field chosen by args"
        args = ", ".join(f"{k}:{t}" for k, t in r.get("args", {}).items()) or "none"
        lines.append(f"- {name}: op={r['op']} {target}. args: {args}")
    if getattr(reg, "tools", None):
        lines.append("\nTOOLS (use with a call_tool node):")
        for name, t in reg.tools.items():
            args = ", ".join(f"{k}:{v['type']}" for k, v in (t.get("args") or {}).items())
            lines.append(f"- {name}: {t.get('description', '')} [{t.get('method')}{' - changes an outside system, needs a human gate' if str(t.get('method', 'GET')).upper() not in ('GET', 'HEAD') else ''}] args: {args}")
    lines.append("\nMODEL ROLES: " + ", ".join(reg.models))
    lines.append("\nMODEL TASKS (for llm_text, param task):")
    for name, t in reg.tasks.items():
        lines.append(f"- {name} ({t['kind']}): {t['description']}")
    lines.append("\nRULES FOR THE BLUEPRINT: exactly one START edge; every node has one default outgoing edge; "
                 "every loop passes through a rule with op=budget and args.budget; side effects follow a human gate; "
                 "every field a node reads or writes must be declared in state (a {key}, {inputs} or {output} in reads/writes "
                 "is filled from that node's own params).")
    return "\n".join(lines)


SYSTEM = """You design agent workflows as blueprints. Read the requirement and return one blueprint
by calling the submit_blueprint tool. Use only the node types, rules and model roles in the catalog.
Include a human gate before any step that changes an external system. Bound every loop with a budget rule.
Do not invent node types, rules or code."""


def generate_blueprint(requirement: str, reg: Registry,
                       call_model: Callable[[str, str, str, dict], dict],
                       model_role: str = "architect") -> tuple[Optional[Blueprint], list[str]]:
    """Returns (blueprint, []) on success or (None, errors) after repairs run out."""
    schema = Blueprint.model_json_schema(by_alias=True)
    prompt = f"{catalog(reg)}\n\nREQUIREMENT:\n{requirement}"
    errors: list[str] = []
    for attempt in range(MAX_REPAIRS + 1):
        user = prompt if not errors else prompt + "\n\nYour last blueprint was rejected:\n- " + "\n- ".join(errors) + "\nReturn a corrected blueprint."
        data = call_model(reg.model_for(model_role), SYSTEM, user, schema)
        bp, errs = parse(data)
        if bp is not None:
            errs = validate(bp, reg)
        if not errs:
            return bp, []
        errors = errs
    return None, errors


def anthropic_call(model: str, system: str, user: str, schema: dict) -> dict:
    """Production call: forces one tool call that must match the blueprint schema."""
    import anthropic
    client = anthropic.Anthropic()
    tool = {"name": "submit_blueprint", "description": "Submit the blueprint.", "input_schema": schema}
    resp = client.messages.create(model=model, max_tokens=8000, system=system, tools=[tool],
                                  tool_choice={"type": "tool", "name": "submit_blueprint"},
                                  messages=[{"role": "user", "content": user}])
    block = next(b for b in resp.content if b.type == "tool_use" and b.name == "submit_blueprint")
    return dict(block.input)
