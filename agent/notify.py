"""Overdue-release notification. This is the only part of the project that sends anything outward,
so it is opt-in: nothing is sent unless the caller passes --send and RELEASE_NOTIFY_WEBHOOK_URL is set.
The webhook (Teams / Slack / Power Automate) decides who actually receives the message."""
from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path

import requests

ENV_URL = "RELEASE_NOTIFY_WEBHOOK_URL"
STATE_FILE = Path(__file__).resolve().parent.parent / "runs" / "release_notifications.json"


def load_state(path: Path = STATE_FILE) -> dict[str, str]:
    """{release key: ISO date of the last notification}. Missing or unreadable file = nothing sent yet."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict[str, str], path: Path = STATE_FILE) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def select_due(findings: list, state: dict[str, str], rules: dict, today: date) -> list:
    """Findings that should be notified now: not waived, and not already notified within remind_every_days."""
    gap = timedelta(days=rules["release"]["remind_every_days"])
    due = []
    for f in findings:
        if f.waived:
            continue
        last = state.get(f.issue_key or "")
        if last and today - date.fromisoformat(last) < gap:
            continue
        due.append(f)
    return due


def build_message(team: str, project: str, findings: list, scrum_master: str, today: date) -> dict:
    lines = [f"Hi {scrum_master or 'Scrum Master'},", "",
             f"These releases for team {team} (Jira project {project}) are past their release date "
             "and are still not marked as released:", ""]
    lines += [f"- {f.evidence}" for f in findings]
    lines += ["", "If a release has shipped, mark it as released in Jira. If it has not, move the release date "
                  "and tell the team why. If this is expected, add a waiver for rule release_overdue in "
                  f"rules/{team}.yaml.", "", f"Automated reminder from Agile Compliance Assistant, {today.isoformat()}."]
    return {"title": f"{len(findings)} overdue release(s) in {project}", "text": "\n".join(lines)}


def mark_sent(state: dict[str, str], findings: list, today: date) -> None:
    for f in findings:
        state[f.issue_key or ""] = today.isoformat()


def webhook_url() -> str | None:
    return os.environ.get(ENV_URL) or None


def send(payload: dict, url: str | None = None, post=requests.post) -> None:
    """POST the message to the webhook. Raises if no URL is configured or the webhook refuses it."""
    url = url or webhook_url()
    if not url:
        raise RuntimeError(f"{ENV_URL} is not set; cannot send")
    post(url, json=payload, timeout=15).raise_for_status()
