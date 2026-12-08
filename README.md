# Agile Compliance Assistant

Agents for Agile coaches on Jira and Confluence: FRS-to-Stories, Sprint Planning Compliance, Daily Scrum Updates (more designed in `.claude/skills`). Suggested repository name: `agile-compliance-assistant`.

Skills: `.claude/skills/*/SKILL.md` (Claude Code picks them up in this folder). Project guidance for Claude: `CLAUDE.md`. Design: `docs/HLD.docx`. Rules per team: `rules/<team>.yaml` (copy `team-rules.example.yaml`).

## Setup
    pip install -r requirements.txt
    # env: JIRA_BASE_URL JIRA_EMAIL JIRA_API_TOKEN  (read-only token)
    #      CONFLUENCE_BASE_URL CONFLUENCE_EMAIL CONFLUENCE_API_TOKEN
    #      ANTHROPIC_API_KEY (only for --explain and the FRS agent)
    # optional: AGENT_MODEL_SMALL / AGENT_MODEL_MID / AGENT_MODEL_STRONG

## Run
    python -m agent.cli planning --team <team> --board <id> [--sprint-state future] [--explain]
    python -m agent.cli daily    --team <team> --board <id> [--explain]
    python -m agent.cli route "what is stuck?" --team <team> --board <id>
    python -m agent.cli releases --team <team> --project <KEY> [--send]   # overdue, not-yet-released versions; --send needs RELEASE_NOTIFY_WEBHOOK_URL
    python run.py --title "<FRS title>" --team <team>   # PRD/PPD to Story, formerly FRS-to-Stories (LangGraph); split threshold and point scale come from rules/<team>.yaml
    python -m unittest discover -s tests         # rule-check tests (no network)

Reports go to `reports/`, audit JSON to `runs/`. Everything is read-only.

## Before first real use
Set `jira.story_points_field` (and `acceptance_criteria_field` if you have one) in your team rules file:
custom field ids differ per Jira site. Check the first reports with the pilot team.

## Automatic runs (Microsoft Teams)
Copy `.env.example` to `.env` and fill in your own values (it is git-ignored). Then:

    python -m agent.doctor --team <team> --board <id> --space <KEY>       # check access first
    python -m agent.cli run --team <team> --board <id> --project <KEY>     # dry run: shows the real messages
    python -m agent.cli run --team <team> --board <id> --project <KEY> --preview --apply   # post each once, marked as a preview
    python -m agent.cli teams-status --team <team>                         # per skill and channel: posted or not

The schedule, the channels and the post limits are in your team rules (`schedule`, `notifications`).
`scripts/install_tasks.ps1` sets up Windows Task Scheduler: a run at 12:00 and a heartbeat at 14:00 on working days.
It stays a dry run until you create `scripts/apply.flag`.
