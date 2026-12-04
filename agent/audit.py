"""Run history / audit log: one JSON file per run in runs/."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

RUNS_DIR = Path(__file__).resolve().parent.parent / "runs"


def record_run(agent: str, team: str, rules_version: str, rules_source: str, inputs: dict, findings: list[dict],
               report_path: str | None = None) -> Path:
    RUNS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    p = RUNS_DIR / f"{stamp}_{agent}_{team}.json"
    n = 1
    while p.exists():  # two runs of the same agent and team in one second must not overwrite each other
        n += 1
        p = RUNS_DIR / f"{stamp}_{n}_{agent}_{team}.json"
    p.write_text(json.dumps({
        "agent": agent, "team": team, "time": datetime.now().isoformat(timespec="seconds"),
        "rules_version": rules_version, "rules_source": rules_source, "inputs": inputs,
        "findings": findings, "report": report_path,
    }, indent=2, default=str), encoding="utf-8")
    return p
