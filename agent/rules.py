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
    "sprint_length_days": 14,  # calendar days (the last 8 sprints on the Tech board ran 13 to 14); a quarter fits 6 sprints + 6 to 8 spare days
    "jira": {  # custom field ids differ per Jira site: set these in the team file
        "story_points_field": "customfield_10016",
        "acceptance_criteria_field": None,  # None: look for Given/When/Then in the description
        "epic_link_field": None,  # None: use the parent field
        "flagged_field": "customfield_10021",  # the "Flagged" (impediment) field id on your site
        "open_question_label": "needs-clarification",
        "blocked_labels": ["blocked"],
        "in_progress_categories": ["indeterminate"],
        "defect_issue_types": ["Defect"],  # sub-task types that hold defects: never checked as stories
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
    "release_documents": {  # built: agent/release_docs.py, python -m agent.cli docs
        "lookback_days": 60,  # only check releases whose date is within this many days
        "reminder_days": [7, 14],  # Scrum Master reminders, days after the release date
        "escalate_after_days": 15,  # Excel to Compliance Officer and Development Lead from this day
        "min_page_chars": 200,  # a page shorter than this counts as empty
        "index_space": "",  # Confluence space key of the document index
        "index_root_id": "",  # id of the folder/page that holds the required items
        "index_root_type": "folder",  # folder or page
        "doc_title_prefix": "{version} - ",  # per-release child pages start with this
        "release_name_pattern": "",  # regex on Jira version names that need documents; empty = all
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
    "release_planning": {  # designed, not built yet: see .claude/skills/quarterly-release-planner
        "cadence": "quarterly",  # one release per calendar quarter
        "buffer_pct": 15,  # share of velocity held back as buffer
        "approver": "po",  # the Product Owner approves the release plan before any sprint is planned
        "channel": "teams",  # plan is sent as a table to Microsoft Teams (webhook URL in TEAMS_WORKFLOW_URL)
        "recipients": {"product_owner": ""},
        "release_name_pattern": "R{year}-Q{quarter}",  # proposed
        "slice_label_prefix": "slice-",  # slice-1 = the epic's MVP, slice-2 the next slice, and so on
        "layer_markers": ["front", "backend", "admin", "web portal", "web channel", "mobile"],  # found in story titles
        "dependency_link_types": ["Blocks"],  # shown in Jira as "is blocked by"; epic and Relates links are not dependencies
        "partial_feature_label": "feature-flag",  # an unfinished part may ship only with this label (off by default)
        "enabler_label": "enabler",  # operational work (deployments, upgrades, refactoring): outside the slice checks
        "enabler_capacity_pct": None,  # share of capacity kept for enablers; set by the PO, the planner asks if unset
    },
    "waivers": [],
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


KNOWN_DOR = {  # every Definition of Ready item the checks understand; anything else is a configuration error
    "persona_or_description", "acceptance_criteria_min", "estimate_present", "epic_or_frs_link",
    "no_blocking_open_question", "assignee_present", "fix_version_present", "component_present",
    "no_time_logged_before_sprint_tagging", "required_subtasks",
}


def dor_item(dor: list, name: str) -> tuple[bool, dict]:
    """Is this Definition of Ready item listed, and with which parameters?
    Items are plain names or one-key mappings: `- acceptance_criteria_min: 2` gives {"value": 2},
    `- component_present: {except_types: [Epic]}` gives that mapping. Looked up by name, never by position."""
    for d in dor or []:
        if d == name:
            return True, {}
        if isinstance(d, dict) and name in d:
            v = d[name]
            return True, (v if isinstance(v, dict) else {"value": v})
    return False, {}


def validate_rules(rules: dict, source: str = "") -> None:
    """Fail loudly on Definition of Ready items the checks do not know, instead of ignoring them silently."""
    unknown = []
    for d in rules.get("story", {}).get("definition_of_ready", []) or []:
        for key in ([d] if isinstance(d, str) else list(d) if isinstance(d, dict) else [repr(d)]):
            if key not in KNOWN_DOR:
                unknown.append(key)
    if unknown:
        raise ValueError(f"Unknown definition_of_ready item(s) in {source or 'rules'}: {unknown}. "
                         f"Known items: {sorted(KNOWN_DOR)}")


UNBUILT_RULES = [  # rule blocks that can be written in a team file but that no check reads yet
    "planning.summary_on_start", "planning.subtask", "planning.scope_added_after_start",
    "planning.open_defects_at_sprint_end", "planning.worklog_vs_capacity",
    "daily.summary", "release_documents.scope_in_version_description", "release_documents.completion_summary",
    "release_documents.warn_if_missing", "frs.template_applies_to", "refinement",
    "sprint.max_carry_count", "sprint.patch_before_base", "sprint.duplicate_titles", "metrics", "time", "retro", "review",
]


def unbuilt_rules(rules: dict) -> list[str]:
    """Rule blocks present in these rules that no check implements yet, so they have no effect."""
    out = []
    for dotted in UNBUILT_RULES:
        node = rules
        for part in dotted.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node is not None:
            out.append(dotted)
    return out


def load_rules(team: str, path: Path | None = None) -> tuple[dict, str, str]:
    """Return (rules, version_hash, source). Falls back to the example file with a clear source label."""
    candidates = [path] if path else [RULES_DIR / f"{team}.yaml", RULES_DIR / "team-rules.example.yaml"]
    for p in candidates:
        if p and Path(p).exists():
            raw = Path(p).read_text(encoding="utf-8")
            rules = _merge(DEFAULTS, yaml.safe_load(raw) or {})
            validate_rules(rules, str(p))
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
