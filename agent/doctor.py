"""Connection and configuration check. Read-only. Prints PASS / WARN / FAIL lines, never secrets.
  python -m agent.doctor --team <team> --board <id> [--space KEY]
Exit code 1 if any check FAILs."""
from __future__ import annotations

import argparse
import os
import re
import sys

from . import env
from .rules import load_rules, unbuilt_rules

REQUIRED_JIRA = ["JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"]
REQUIRED_CONF = ["CONFLUENCE_BASE_URL", "CONFLUENCE_EMAIL", "CONFLUENCE_API_TOKEN"]


def _pct(n: int, total: int) -> str:
    return f"{n}/{total} ({n / total:.0%})" if total else "0/0"


def check_jira(get, board: int, rules: dict) -> list[tuple[str, str]]:
    """`get(path, params=None) -> dict` is the Jira GET function (injected so this is testable)."""
    out: list[tuple[str, str]] = []
    cfg = rules["jira"]

    try:
        get("/rest/api/3/myself")
        out.append(("PASS", "Jira authentication works"))
    except Exception as e:  # noqa: BLE001
        return [("FAIL", f"Jira authentication failed: {e}. Check JIRA_BASE_URL, email and token")]

    try:
        b = get(f"/rest/agile/1.0/board/{board}")
        out.append(("PASS", f"Board {board} readable: '{b.get('name')}' ({b.get('type')})"))
    except Exception as e:  # noqa: BLE001
        return out + [("FAIL", f"Cannot read board {board}: {e}")]

    counts = {}
    sprints = {}
    for state in ("active", "future", "closed"):
        try:
            vals = get(f"/rest/agile/1.0/board/{board}/sprint", {"state": state, "maxResults": 50}).get("values", [])
            counts[state] = len(vals)
            sprints[state] = vals
        except Exception as e:  # noqa: BLE001
            out.append(("FAIL", f"Cannot list {state} sprints: {e}"))
    if counts:
        status = "PASS" if counts.get("active") or counts.get("future") else "WARN"
        out.append((status, "Sprints: " + ", ".join(f"{k}={v}" for k, v in counts.items())))
        if counts.get("closed", 0) < rules["velocity"]["window_sprints"]:
            out.append(("WARN", f"Fewer than {rules['velocity']['window_sprints']} closed sprints: "
                                "velocity will be missing or unreliable"))

    try:
        fields = get("/rest/api/3/field")
        def ids(pattern):
            return [f["id"] for f in fields if re.search(pattern, f.get("name", ""), re.I)]
        for label, pattern, key in (("Story points", r"^story point", "story_points_field"),
                                    ("Flagged", r"^flagged$", "flagged_field"),
                                    ("Acceptance criteria", r"acceptance criteria", "acceptance_criteria_field")):
            found, configured = ids(pattern), cfg.get(key)
            if configured and configured in {f["id"] for f in fields}:
                out.append(("PASS", f"{label} field '{configured}' exists"))
            elif configured:
                out.append(("FAIL", f"{label} field '{configured}' (rules: jira.{key}) not found. "
                                    f"Candidates on this site: {found or 'none'}"))
            elif found:
                out.append(("WARN", f"{label}: no field configured; candidates {found} (set jira.{key})"))
            else:
                out.append(("WARN", f"{label}: no field configured or found; checks will use fallbacks"))
    except Exception as e:  # noqa: BLE001
        out.append(("WARN", f"Could not list fields ({e}); field ids not verified"))

    sample = (sprints.get("active") or sprints.get("closed") or sprints.get("future") or [None])[-1]
    if not sample:
        return out + [("WARN", "No sprint to sample issues from")]
    try:
        fl = ["summary", "status", "description", cfg["story_points_field"]]
        if cfg.get("acceptance_criteria_field"):
            fl.append(cfg["acceptance_criteria_field"])
        issues = get(f"/rest/agile/1.0/sprint/{sample['id']}/issue",
                     {"fields": ",".join(fl), "maxResults": 50}).get("issues", [])
        n = len(issues)
        out.append(("PASS" if n else "WARN", f"Sampled sprint '{sample['name']}': {n} issues"))
        if n:
            pts = sum(1 for i in issues if i["fields"].get(cfg["story_points_field"]) is not None)
            desc = sum(1 for i in issues if i["fields"].get("description"))
            out.append(("PASS" if pts / n >= 0.5 else "WARN",
                        f"Issues with story points: {_pct(pts, n)}"
                        + ("" if pts / n >= 0.5 else " (low: wrong field id, or estimates missing?)")))
            out.append(("PASS" if desc / n >= 0.5 else "WARN", f"Issues with a description: {_pct(desc, n)}"))
    except Exception as e:  # noqa: BLE001
        out.append(("FAIL", f"Cannot read issues of sprint {sample['id']}: {e}"))
    return out


def check_confluence(get, space: str) -> list[tuple[str, str]]:
    try:
        res = get("/rest/api/content", {"spaceKey": space, "type": "page", "limit": 1}).get("results", [])
        return [("PASS" if res else "WARN", f"Confluence space {space} readable ({'pages found' if res else 'no pages returned'})")]
    except Exception as e:  # noqa: BLE001
        return [("FAIL", f"Confluence space {space} not readable: {e}")]


def check_env() -> list[tuple[str, str]]:
    out = []
    for group, names, level in (("Jira", REQUIRED_JIRA, "FAIL"), ("Confluence", REQUIRED_CONF, "WARN")):
        missing = [n for n in names if not os.environ.get(n)]
        out.append((level, f"{group} env vars missing: {', '.join(missing)}") if missing
                   else ("PASS", f"{group} env vars set"))
    out.append(("PASS", "ANTHROPIC_API_KEY set") if os.environ.get("ANTHROPIC_API_KEY")
               else ("WARN", "ANTHROPIC_API_KEY not set: --explain and the FRS agent will not work"))
    try:
        import langchain_anthropic, langgraph  # noqa: F401
        out.append(("PASS", "langgraph and langchain-anthropic installed"))
    except ImportError as e:
        out.append(("WARN", f"{e.name} not installed (needed for --explain and the FRS agent): pip install -r requirements.txt"))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(prog="agent.doctor")
    ap.add_argument("--team", required=True)
    ap.add_argument("--board", type=int, required=True)
    ap.add_argument("--space", help="Confluence space to check; default: release_documents.index_space from the team rules")
    a = ap.parse_args()
    loaded = env.load_env()
    rules, ver, src = load_rules(a.team)
    results = [("PASS" if "example" not in src and src != "built-in defaults" else "WARN",
                f"Rules loaded from {src} @ {ver}" + ("" if "example" not in src and src != "built-in defaults"
                                                      else f": create rules/{a.team}.yaml for the team"))]
    unbuilt = unbuilt_rules(rules)
    if unbuilt:
        results.append(("WARN", f"{len(unbuilt)} rule block(s) are recorded but no check reads them yet, so they have no effect: " + ", ".join(unbuilt)))
    if env.ENV_FILE.exists():
        results.append(("PASS" if env.gitignore_covers_env() else "FAIL",
                        f"Loaded {len(loaded)} variable(s) from .env" + ("" if env.gitignore_covers_env() else ": .gitignore does not list .env, so it could be committed")))
    from . import teams_sender
    for x, y in teams_sender.duplicate_webhooks(rules):
        results.append(("FAIL", f"The {x} and {y} Teams channels use the same webhook address"))
    for n in env.shadowed():
        results.append(("WARN", f"{n} is set in this PowerShell window with a different value than .env: the window's value wins. Run: Remove-Item Env:{n}"))
    for n in env.duplicates():
        results.append(("WARN", f"{n} is defined on more than one line of .env: only the last line is used"))
    dl = ((rules.get("schedule") or {}).get("jobs", {}).get("overdue_release") or {}).get("download") or {}
    if dl.get("refresh") and not os.environ.get("CONFLUENCE_WRITE_TOKEN"):
        results.append(("WARN", "CONFLUENCE_WRITE_TOKEN is not set (" + env.diagnose_missing("CONFLUENCE_WRITE_TOKEN") + "): the Overdue releases page cannot be refreshed, so its card will show no download link"))
    for n in env.malformed_urls():
        results.append(("FAIL", f"{n} does not look like https://host/path: check for a missing slash, a typo or stray spaces"))
    for n in env.placeholders():
        results.append(("FAIL", f"{n} still has the example value from .env.example: put your real value in .env"))
    results += check_env()
    if not all(os.environ.get(n) for n in REQUIRED_JIRA):
        results.append(("FAIL", "Skipping Jira checks: env vars missing"))
    else:
        from .jira import JiraClient
        results += check_jira(JiraClient()._get, a.board, rules)
    if all(os.environ.get(n) for n in REQUIRED_CONF):
        from . import confluence
        space = a.space or (rules.get("release_documents") or {}).get("index_space")
        if space:
            results += check_confluence(confluence._get, space)
        else:
            results.append(("INFO", "Confluence space not checked: pass --space or set release_documents.index_space in the team rules"))
    results.append(("INFO", "Token scope cannot be verified here: confirm it is read-only in Atlassian account settings"))
    for status, msg in results:
        print(f"[{status}] {msg}")
    fails = sum(1 for s, _ in results if s == "FAIL")
    warns = sum(1 for s, _ in results if s == "WARN")
    print(f"\n{fails} fail, {warns} warn")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
