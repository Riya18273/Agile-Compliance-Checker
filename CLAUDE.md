# CLAUDE.md

Guidance for Claude Code in the **Agile Compliance Assistant** repo. Design: `docs/HLD.md` (section 23 = what is built and known gaps).

## What this is
Agile Compliance Assistant: agents for Agile coaches on Jira and Confluence. Three parts:
- **PRD/PPD to Story** (formerly FRS-to-Stories) (LangGraph, `run.py`): reads an FRS from Confluence space TPE, verifies the template, writes INVEST stories, ranks, estimates (Fibonacci), splits stories above the threshold, adds Scrum Master advice, waits for human approval, exports Markdown/JSON.
- **Compliance agents** (`python -m agent.cli`): Sprint Planning Compliance and Daily Scrum Updates, plain rule checks over Jira data. The LLM only phrases an optional summary (`--explain`).
- **Automation layer**: `python -m agent.cli run` reads live Jira (and Confluence), builds each skill's real messages and posts them to Microsoft Teams channels (one workflow webhook per channel), on a schedule kept in the team rules. A heartbeat alerts when no run happened. `agent/confluence_writer.py` is the only Confluence writer.

Skills live in `.claude/skills/<name>/SKILL.md` (15 of them; acceptance-criteria-drafter is written but not built, sla-and-linked-ticket-watch has its code built (jobs sla_breach_watch and closed_ticket_open_link, switched off for the scheduled run until previewed), story-estimate-invest-review has its code-only INVEST part built, and need the Claude API and, for the first, a Jira write token). Only frs-to-stories, sprint-planning-compliance, daily-scrum-health, sprint-metrics, mom-action-tracker, release-overdue-watch and release-documentation-compliance (`agent/release_docs.py`, `python -m agent.cli docs`) have code; quarterly-release-planner has its planning core in `agent/release_plan.py` (tested, not yet wired to Jira, Teams or the CLI); the others are designed, not built. To learn how a skill is written, read `docs/HOW-TO-WRITE-A-SKILL.md`.

## Commands
```
pip install -r requirements.txt
python -m unittest discover -s tests                      # no network, no API key needed
python -m agent.doctor --team <team> --board <id>         # checks Jira/Confluence access and custom field ids
python -m agent.cli planning --team <team> --board <id> [--explain]
python -m agent.cli daily    --team <team> --board <id> [--explain]
python -m agent.cli releases --team <team> --project <KEY> [--send]   # releases past their date and not marked released; dry run unless --send
python -m agent.cli docs     --team <team> --project <KEY> [--send]   # required release documents in the Confluence index; dry run unless --send
python -m agent.cli run --team <team> --board <id> --project <KEY> [--jobs a,b] [--preview] [--apply]   # real messages from live Jira; dry run unless --apply; --preview posts each once marked as a preview
python -m agent.cli dismiss --team <team> --key <job:item> [--reason ...] [--undo|--list]   # dismiss a reminder such as retro_pending:5 (a local record)
python -m agent.cli heartbeat --team <team> [--apply]                 # alert the Escalation channel if no real run is recorded today
python -m agent.cli teams-status --team <team>                        # per skill and channel: posted or not, from our own records
python -m agent.cli teams-test --team <team> [--channel KEY] [--apply]   # a harmless test card per channel
python -m agent.cli teams-send --team <team> --items FILE [--apply]   # post items from a JSON file through the schedule ladder
python -m agent.cli confluence-publish --team <team> --bundle DIR [--space KEY] [--create-space] [--refresh] [--apply]   # pages and CSV/Excel attachments to an ALLOWED space; --refresh updates listed pages as a new version; dry run unless --apply
python run.py --title "<FRS title>" --team <team>
```
Settings come from environment variables or a local `.env` file (copy `.env.example`; `.env` is git-ignored and read only by `agent/env.py`; a variable set in the shell wins). Variables: `JIRA_BASE_URL JIRA_EMAIL JIRA_API_TOKEN`, `CONFLUENCE_BASE_URL CONFLUENCE_EMAIL CONFLUENCE_API_TOKEN`, `ANTHROPIC_API_KEY`, `RELEASE_NOTIFY_WEBHOOK_URL` (only for `releases --send`), `TEAMS_WEBHOOK_DAILY/WEEKLY/RELEASE/ESCALATION` (one Workflows address per channel; each is a secret), `CONFLUENCE_WRITE_TOKEN` (only for `confluence-publish --apply`), optional `AGENT_MODEL_SMALL/MID/STRONG`.

## Layout
- `agent/nodes.py, graph.py, state.py` FRS graph. `agent/checks.py` pure rule checks. `agent/rules.py` team rules loader (one source for split threshold and point scale). `agent/jira.py`, `agent/confluence.py` read-only clients over `agent/retry.py`. `agent/models.py` model tiers. `agent/audit.py` one JSON per run in `runs/`. `agent/doctor.py` connection check. `agent/cli.py` router and reports. `agent/release_docs.py` release documents: title matching, timeline (day 7, 14, 15), state, messages, Excel (pure functions; the Confluence listing is `confluence.descendants`). `agent/release_plan.py` quarterly release planning core: quarter dates, 14-day sprints, capacity, scope with dependency closure, sprint fill, feature coverage (pure functions). `agent/teams_card.py` builds the Teams Adaptive Card (tables) for a release plan; it sends nothing.
- Automation: `agent/env.py` loads `.env`. `agent/runner.py` builds the messages (jobs: daily_scrum_updates, sprint_start_summary, worklog_vs_capacity, sprint_metrics, mom_action_tracker, retro_pending, estimate_review, sla_breach_watch, closed_ticket_open_link, sprint_planning_compliance, sprint_closure_watch, hygiene_watch, overdue_release, release_documents, release_plan, weekly_summary, data_quality). `agent/teams_sender.py` routes them per channel, builds Adaptive Cards, keeps the post counters (`runs/teams_posts.json`) and follows the ladder in `schedule.jobs` (for example 5 daily posts, then escalation every 2 days, 4 times). `agent/heartbeat.py` records real runs. `agent/confluence_pages.py` builds pages and attachments; `agent/confluence_writer.py` publishes them. `scripts/` has the Windows Task Scheduler setup.
- `rules/team-rules.example.yaml` is the only committed rules file; real `rules/<team>.yaml` are git-ignored.

## Design rules (keep these when changing code)
1. **Rule that can be code is code.** The LLM explains and recommends; it never decides compliance.
2. **Rules as data.** A finding is a deviation from the team's own agreed rule in `rules/<team>.yaml`.
3. **Evidence for every finding** (issue key, field/value, page version). No evidence, no finding.
4. **Reads are read-only; every outbound action is opt-in.** The Jira and Confluence readers issue GET requests only, and nothing writes to Jira. Outbound actions: Teams posts (`teams-send`, `run`, `heartbeat`, `teams-test`: dry run unless `--apply`, counters stop repeats) and Confluence writes (`confluence-publish`: dry run unless `--apply`, only spaces on `confluence_writes.allowed_spaces`, its own write token, never overwrites). Secrets live only in `.env` or the shell: never in files, reports, logs or messages. Error text is cleaned before it reaches a report.
5. **Team-level only.** No individual scoring, ranking or talk-time analysis. (The MOM action tracker shows the owner written in the meeting notes next to each action; it never counts or ranks people.)
6. **Advisory.** Estimates and sprint plans are suggestions; the team decides.
7. Every run writes an audit JSON, including gap reports and rejections.

## Testing notes
- Tests mock HTTP and the LLM; `tests/test_frs_rules.py` stubs `langgraph` and `bs4` only if not installed.
- Run live so far (Dec 2026): the doctor, the Jira and Confluence readers, the Teams posts to all four channels, and the Confluence writer on a test space. The Claude API has never been run. Say so when reporting results, and do not claim live behaviour from mocked tests.
- Rule blocks that no check reads yet are listed in `agent/rules.py` (`UNBUILT_RULES`); the doctor warns about them.
- Jira custom field ids differ per site (`jira.story_points_field`, `flagged_field`, `acceptance_criteria_field`). Run the doctor before trusting reports.

## Do not commit
Tokens, `.env` files, `runs/`, `reports/`, `output/`, real team rules files. FRS text and Jira data may be confidential.
