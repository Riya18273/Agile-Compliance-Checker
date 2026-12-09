"""Story review at sprint start, part 1: the INVEST gaps that code can find. Pure functions: issues and rules in, findings out.
  Independent: an issue that blocks the story is not done.        Estimable: the story has no points, or points that are not on the agreed scale.
  Small: the points are above the split threshold.                 Testable: fewer acceptance criteria than the Definition of Ready asks for.
Negotiable and Valuable are judgments that code cannot make: they are not checked here (they need the Claude API and are not built).
Every finding names the story and quotes the data that triggered it. Advisory: the team decides."""
from __future__ import annotations

from datetime import date

from .checks import Finding, _waive, count_criteria, work_items
from .jira import Issue
from .rules import dor_item

LETTERS = {"independent": "Independent", "estimable": "Estimable", "small": "Small", "testable": "Testable"}


def _on(rules: dict, letter: str) -> bool:
    return bool(((rules.get("estimate_review") or {}).get("invest") or {}).get(letter, True))


def invest_findings(issues: list[Issue], rules: dict, today: date) -> list[Finding]:
    """One finding per gap, rule `invest_<letter>`, severity warn. The Definition of Ready is read for the number of criteria; a rule the team has not
    switched on is not enforced."""
    story = rules["story"]
    dor = story.get("definition_of_ready", []) or []
    min_ac = dor_item(dor, "acceptance_criteria_min")[1].get("value", 2) if dor_item(dor, "acceptance_criteria_min")[0] else 0
    out: list[Finding] = []
    for i in work_items(issues, rules):
        if _on(rules, "independent"):
            for l in i.links:
                if "block" in l["phrase"].lower() and l["direction"] == "inward" and l["status_category"] != "done":
                    out.append(Finding("invest_independent", "warn", i.key, f"Blocked by {l['key']}, which is not done", "Resequence it, or finish the blocker first"))
        if _on(rules, "estimable"):
            if i.points is None:
                out.append(Finding("invest_estimable", "warn", i.key, "No story points", "Estimate it with the team"))
            elif i.points not in story["point_scale"]:
                out.append(Finding("invest_estimable", "warn", i.key, f"{i.points:g} points is not on the agreed scale {story['point_scale']}", "Re-estimate on the agreed scale"))
        if _on(rules, "small") and i.points is not None and i.points > story["split_threshold"]:
            out.append(Finding("invest_small", "warn", i.key, f"{i.points:g} points, above the split threshold of {story['split_threshold']}", "Split it into thin end-to-end slices"))
        if _on(rules, "testable") and min_ac and count_criteria(i) < min_ac:
            out.append(Finding("invest_testable", "warn", i.key, f"{count_criteria(i)} acceptance criteria, {min_ac} needed", "Add Given/When/Then criteria including a negative case"))
    return [_waive(f, rules, today) for f in out]


def gaps_by_story(findings: list[Finding]) -> dict[str, list[Finding]]:
    """The findings of each story, in the order I, E, S, T, for the card. Waived findings are left out."""
    order = {f"invest_{k}": n for n, k in enumerate(LETTERS)}
    out: dict[str, list[Finding]] = {}
    for f in findings:
        if f.issue_key and not f.waived:
            out.setdefault(f.issue_key, []).append(f)
    return {k: sorted(v, key=lambda f: order.get(f.rule, 9)) for k, v in out.items()}
