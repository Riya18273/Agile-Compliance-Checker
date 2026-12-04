"""Load a team's agreed ceremony rules from rules/<team>.yaml, merged over defaults."""
from __future__ import annotations

import copy
import hashlib
from datetime import date
from pathlib import Path

import yaml

RULES_DIR = Path(__file__).resolve().parent.parent / "rules"

DEFAULTS: dict = {
    "team": "default",
    "sprint_length_days": 14,
    "jira": {  # custom field ids differ per Jira site: set these in the team file
        "story_points_field": "customfield_10016",
        "acceptance_criteria_field": None,  # None: look for Given/When/Then in the description
        "epic_link_field": None,  # None: use the parent field
        "flagged_field": "customfield_10021",  # the "Flagged" (impediment) field id on your site
        "open_question_label": "needs-clarification",
        "blocked_labels": ["blocked"],
        "in_progress_categories": ["indeterminate"],
    },
    "velocity": {"window_sprints": 3, "tolerance_pct": 10},
    "story": {
        "split_threshold": 5,
        "point_scale": [1, 2, 3, 5, 8, 13],
        "definition_of_ready": [
            "persona_or_description",
            {"acceptance_criteria_min": 2},
            "estimate_present",
            "epic_or_frs_link",
            "no_blocking_open_question",
        ],
    },
    "daily": {
        "stale_days": 3,
        "blocked_escalation_days": 2,
        "wip_limit_per_person": 2,
        "max_items_reported": 10,
        "burndown_risk_pct": 20,
    },
    "release": {
        "grace_days": 0,  # days after the release date before a release counts as overdue
        "fail_after_days": 3,  # warn until this many days overdue, fail from then on
        "remind_every_days": 1,  # do not notify the same release more often than this
        "scrum_master": "",  # name used in the message; the webhook decides who receives it
    },
    "release_documents": {  # designed, not built yet: see .claude/skills/release-documentation-compliance
        "lookback_days": 60,  # only check releases whose date is within this many days
        "reminder_days": [7, 14],  # Scrum Master reminders, days after the release date
        "escalate_after_days": 15,  # Excel to Compliance Officer and Development Lead from this day
        "min_page_chars": 200,  # a page shorter than this counts as empty
        "index_space": "",  # Confluence space key of the document index
        "index_page_title": "Release {version}",  # title of each release's index page
        "recipients": {"scrum_master": "", "compliance_officer": "", "development_lead": ""},
        "required": [
            {"name": "Network Architecture", "type": "page", "group": "Architecture and design"},
            {"name": "Functional Architecture", "type": "page", "group": "Architecture and design"},
            {"name": "High Level Design Document", "type": "folder", "group": "Architecture and design"},
            {"name": "Low Level Design Documents", "type": "folder", "group": "Architecture and design"},
            {"name": "Epic List", "type": "page", "group": "Requirements"},
            {"name": "User Story List", "type": "page", "group": "Requirements"},
            {"name": "QA - App Security Reports", "type": "page", "group": "Quality and release"},
            {"name": "Release Notes", "type": "page", "group": "Quality and release"},
            {"name": "User Manual", "type": "page", "group": "Quality and release"},
            {"name": "Knowledge Base", "type": "page", "group": "Quality and release"},
        ],
    },
    "waivers": [],
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_rules(team: str, path: Path | None = None) -> tuple[dict, str, str]:
    """Return (rules, version_hash, source). Falls back to the example file with a clear source label."""
    candidates = [path] if path else [RULES_DIR / f"{team}.yaml", RULES_DIR / "team-rules.example.yaml"]
    for p in candidates:
        if p and Path(p).exists():
            raw = Path(p).read_text(encoding="utf-8")
            rules = _merge(DEFAULTS, yaml.safe_load(raw) or {})
            return rules, hashlib.sha256(raw.encode()).hexdigest()[:10], str(p)
    return copy.deepcopy(DEFAULTS), "defaults", "built-in defaults"


def active_waiver(rules: dict, rule: str, issue_key: str | None, today: date) -> str | None:
    """Reason text if a waiver for this rule (and issue) is still valid today, else None."""
    for w in rules.get("waivers") or []:
        if w.get("rule") != rule:
            continue
        if w.get("issue") not in (None, issue_key):
            continue
        until = w.get("until")
        if until and date.fromisoformat(str(until)) < today:
            continue
        return w.get("reason", "waived")
    return None
