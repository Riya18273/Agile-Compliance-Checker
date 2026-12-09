"""Dismissed reminders. A reminder (for example 'Retro is pending') can be dismissed by the coach, and it is then never posted again. The record is a local file,
runs/dismissed.json, next to the post counters: nothing is sent anywhere and nothing is written to Jira or Confluence. A dismissal is by reminder key (the job name
and the item key, for example retro_pending:5) and can be undone. A Teams webhook is one-way, so the dismissal is done with the command
python -m agent.cli dismiss --team <team> --key <key>, which every such reminder prints in its text."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

STATE_FILE = Path(__file__).resolve().parent.parent / "runs" / "dismissed.json"


def load(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"items": {}}


def save(state: dict, path: Path | None = None) -> None:
    path = path or STATE_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def is_dismissed(state: dict, key: str) -> bool:
    return key in (state.get("items") or {})


def add(state: dict, key: str, today: date, reason: str = "") -> None:
    """Dismiss a reminder. The reason is free text from the person who dismissed it: keep it short and free of secrets."""
    state.setdefault("items", {})[key] = {"date": today.isoformat(), "reason": reason[:200]}


def remove(state: dict, key: str) -> bool:
    return (state.get("items") or {}).pop(key, None) is not None


def command(team: str, key: str) -> str:
    """The exact command that dismisses a reminder, for the text of the message."""
    return f'python -m agent.cli dismiss --team {team or "<team>"} --key {key} --reason "<why>"'
