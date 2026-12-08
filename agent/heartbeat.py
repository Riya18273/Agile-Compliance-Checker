"""Run heartbeat: automation must never fail silently. Every real run (not a preview, not a dry run) is recorded in runs/heartbeat.json.
The heartbeat check, scheduled after the daily run, looks for a record from today and posts an alert to the Escalation channel when there is none.
A PC that was off, a task that did not start or an expired token all show up as the same thing: no run today."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .teams_sender import DAYS

STATE_FILE = Path(__file__).resolve().parent.parent / "runs" / "heartbeat.json"
KEEP = 60


def load(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"runs": []}


def save(state: dict, path: Path | None = None) -> None:
    path = path or STATE_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def record(state: dict, today: date, jobs: list[str], failed: list[str]) -> None:
    """One applied run on `today`. Only job names and the day are kept."""
    state.setdefault("runs", []).append({"date": today.isoformat(), "jobs": list(jobs), "failed": list(failed)})
    state["runs"] = state["runs"][-KEEP:]


def last_run(state: dict) -> dict | None:
    runs = state.get("runs") or []
    return max(runs, key=lambda r: r["date"]) if runs else None


def check(state: dict, today: date, working_days: list[str]) -> tuple[str, str]:
    """('rest' | 'ok' | 'missing', detail). 'missing' means a working day with no recorded run."""
    if DAYS[today.weekday()] not in working_days:
        return "rest", "not a working day"
    if any(r["date"] == today.isoformat() for r in state.get("runs") or []):
        return "ok", "a run is recorded for today"
    last = last_run(state)
    return "missing", "no run is recorded for today; last recorded run: " + (last["date"] if last else "none")
