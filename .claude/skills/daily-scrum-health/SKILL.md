---
name: daily-scrum-health
description: Daily check of a team's active sprint for stale tickets, unescalated blockers, WIP-limit breaches and unassigned in-progress work. Use for a morning health check or when asked "what is stuck in Sprint N?".
---

# Daily Scrum Health

Read-only. Produces a short list the Scrum Master can use in or before the Daily Scrum.

## Inputs
Team name (rules file), active sprint (default: current).

## Steps
1. **Load rules**: stale-days threshold, WIP limit per person/column, blocker label/flag names.
2. **Fetch** in-progress and blocked issues with last-updated time, status history, assignee, flags/links.
3. **Detect (code):**
   - Stale: no update or status change for more than N working days.
   - Blocked for more than N days with no escalation comment/link.
   - WIP above limit (per assignee and per column).
   - In progress with no assignee, or assigned to someone marked absent.
   - Burn-down risk: remaining points vs days left, using the sprint's actual progress.
4. **Prioritise** by age and by points at risk. Cap the list (default 10) so it stays usable.
5. **Phrase** (LLM): one sentence per item with a suggested question for the stand-up, e.g. "KEY-123 has had no update for 4 days: who can unblock?"

## Output
Top items table (key, owner, days stale, reason, suggested question), plus one line on sprint risk.

## Guardrails
- Facts about tickets only. Do not rank or score individuals.
- Do not post to Jira or chat unless the user approves.
- Respect holidays/leave if provided; otherwise say the calendar was not used.

## Model tier
Detection is code. Small model for phrasing.
