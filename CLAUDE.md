# CLAUDE.md

Guidance for Claude Code in the **Agile Compliance Assistant** repo. Design: `docs/HLD.md` (section 23 = what is built and known gaps).

## What this is
Agile Compliance Assistant: agents for Agile coaches on Jira and Confluence. Two parts:
- **FRS-to-Stories** (LangGraph, `run.py`): reads an FRS from Confluence space TPE, verifies the template, writes INVEST stories, ranks, estimates (Fibonacci), splits stories above the threshold, adds Scrum Master advice, waits for human approval, exports Markdown/JSON.
- **Compliance agents** (`python -m agent.cli`): Sprint Planning Compliance and Daily Scrum Health, plain rule checks over Jira data. The LLM only phrases an optional summary (`--explain`).

Skills live in `.claude/skills/<name>/SKILL.md` (11 of them). Only frs-to-stories, sprint-planning-compliance, daily-scrum-health, release-overdue-watch and release-documentation-compliance (`agent/release_docs.py`, `python -m agent.cli docs`) have code; quarterly-release-planner has its planning core in `agent/release_plan.py` (tested, not yet wired to Jira, Teams or the CLI); the others are designed, not built. To learn how a skill is written, read `docs/HOW-TO-WRITE-A-SKILL.md`.

## Commands
```
pip install -r requirements.txt
python -m unittest discover -s tests                      # no network, no API key needed
python -m agent.doctor --team <team> --board <id>         # checks Jira/Confluence access and custom field ids
python -m agent.cli planning --team <team> --board <id> [--explain]
python -m agent.cli daily    --team <team> --board <id> [--explain]
python -m agent.cli releases --team <team> --project <KEY> [--send]   # releases past their date and not marked released; dry run unless --send
python -m agent.cli docs     --team <team> --project <KEY> [--send]   # required release documents in the Confluence index; dry run unless --send
python run.py --title "<FRS title>" --team <team>
```
Env vars (never in files): `JIRA_BASE_URL JIRA_EMAIL JIRA_API_TOKEN`, `CONFLUENCE_BASE_URL CONFLUENCE_EMAIL CONFLUENCE_API_TOKEN`, `ANTHROPIC_API_KEY`, `RELEASE_NOTIFY_WEBHOOK_URL` (only for `releases --send`), optional `AGENT_MODEL_SMALL/MID/STRONG`.

## Layout
- `agent/nodes.py, graph.py, state.py` FRS graph. `agent/checks.py` pure rule checks. `agent/rules.py` team rules loader (one source for split threshold and point scale). `agent/jira.py`, `agent/confluence.py` read-only clients over `agent/retry.py`. `agent/models.py` model tiers. `agent/audit.py` one JSON per run in `runs/`. `agent/doctor.py` connection check. `agent/cli.py` router and reports. `agent/release_docs.py` release documents: title matching, timeline (day 7, 14, 15), state, messages, Excel (pure functions; the Confluence listing is `confluence.descendants`). `agent/release_plan.py` quarterly release planning core: quarter dates, 14-day sprints, capacity, scope with dependency closure, sprint fill, feature coverage (pure functions). `agent/teams_card.py` builds the Teams Adaptive Card (tables) for a release plan; it sends nothing.
- `rules/team-rules.example.yaml` is the only committed rules file; real `rules/<team>.yaml` are git-ignored.

## Design rules (keep these when changing code)
1. **Rule that can be code is code.** The LLM explains and recommends; it never decides compliance.
2. **Rules as data.** A finding is a deviation from the team's own agreed rule in `rules/<team>.yaml`.
3. **Evidence for every finding** (issue key, field/value, page version). No evidence, no finding.
4. **Read-only.** Clients issue GET requests only. Any write to Jira or Confluence needs explicit human approval and its own design. The one outbound action is the release notification (`agent/notify.py`): dry run by default, sent only with `--send`, never twice within `remind_every_days`.
5. **Team-level only.** No individual scoring, ranking or talk-time analysis.
6. **Advisory.** Estimates and sprint plans are suggestions; the team decides.
7. Every run writes an audit JSON, including gap reports and rejections.

## Testing notes
- Tests mock HTTP and the LLM; `tests/test_frs_rules.py` stubs `langgraph` and `bs4` only if not installed.
- Nothing has been run against a real Jira, Confluence or Claude API yet. Say so when reporting results, and do not claim live behaviour from mocked tests.
- Jira custom field ids differ per site (`jira.story_points_field`, `flagged_field`, `acceptance_criteria_field`). Run the doctor before trusting reports.

## Do not commit
Tokens, `.env` files, `runs/`, `reports/`, `output/`, real team rules files. FRS text and Jira data may be confidential.
