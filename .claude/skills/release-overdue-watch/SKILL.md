---
name: release-overdue-watch
description: Find Jira releases (versions) whose release date has passed but are still not marked as released, and notify the Scrum Master. Use for the daily release check, or when asked "are any releases overdue / not marked as released?".
---

# Release Overdue Watch

Detects releases that should have shipped but were never marked as released, and reminds the Scrum Master.

## Inputs
- Team (selects `rules/<team>.yaml`) and the Jira project key.
- Rules (`release:` block): `grace_days` (0), `fail_after_days` (3), `remind_every_days` (1), `scrum_master` (name used in the message).
- Notification target: the environment variable `RELEASE_NOTIFY_WEBHOOK_URL` (a Teams, Slack or Power Automate incoming webhook). Never put it in a file.

## Steps
1. **Read** the project's versions from Jira (read-only).
2. **Check (code, not the LLM):** a release is overdue when it is not released, not archived, has a release date, and `today - releaseDate > grace_days`. Severity is `warn`, or `fail` once it is `fail_after_days` or more overdue.
3. **Waivers:** a release with an active waiver in the team rules (rule `release_overdue`, issue `PROJECT:Version name`) is reported as waived and never notified.
4. **De-duplicate:** do not notify again for the same release within `remind_every_days`. Sent dates are kept in `runs/release_notifications.json`.
5. **Draft the message** with the release name, due date and days overdue, and what to do (release it in Jira if it shipped, or move the date and tell the team).
6. **Dry run by default.** Show the message and who would get it. Send only with `--send`, after the user approves.
7. **Audit:** every run writes a JSON to `runs/` with the findings, who was due a notification, and whether it was sent.

## Run
```
python -m agent.cli releases --team <team> --project <KEY>            # dry run
python -m agent.cli releases --team <team> --project <KEY> --send     # sends to the webhook
```

## Rules
- Reading Jira is read-only. The webhook message is the only outbound action in the project, and it needs `--send`.
- Say plainly when the release date is missing or the project key has no versions; do not guess.
- The message goes to the Scrum Master channel only, never to individuals' private messages, and it names releases, not people.
- Schedule it on weekday mornings only after the first dry runs have been checked with the Scrum Master.
