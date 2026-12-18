"""Bridge to the project's own agent package (agent/checks.py, agent/rules.py, agent/jira.py).

Registry nodes call that code directly, so the platform never holds a second copy of a rule.
The project root is the folder that contains agent/checks.py: AGENT_PROJECT_ROOT if set,
otherwise the folder above this one (platform/ sits inside the project).
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def project_root() -> str:
    for cand in (os.environ.get("AGENT_PROJECT_ROOT"), os.path.dirname(HERE)):
        if cand and os.path.exists(os.path.join(cand, "agent", "checks.py")):
            return cand
    raise ImportError(
        "Cannot find the project's agent/ folder. Put platform/ inside the project, "
        "or set AGENT_PROJECT_ROOT to the folder that contains agent/checks.py.")


def agent():
    """Returns (checks, rules, jira) modules from the project's agent package."""
    root = project_root()
    if root not in sys.path:
        sys.path.insert(0, root)
    from agent import checks, jira, rules
    return checks, rules, jira


def module(name: str):
    """Another module of the project's agent package, for example module("estimate_review"). Imported from the project, never copied."""
    agent()
    import importlib
    return importlib.import_module(f"agent.{name}")
