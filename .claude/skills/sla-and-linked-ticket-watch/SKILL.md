---
name: sla-and-linked-ticket-watch
description: Watch the service desk projects in Jira (Incident Request, Service Request, Query). Highlight tickets whose SLA has elapsed (breached) and that are not closed yet, and list service desk tickets that were closed while the linked development ticket is still open (Incident to Bug, Service Request to Technical Task, Query to Technical Query). Use for the daily SLA check, or when asked "which tickets have breached SLA?" or "which incidents were closed without closing their bug?".
---

# SLA and Linked Ticket Watch

Status: **designed, not built yet.** Read-only: it writes nothing to Jira. The Jira fields and link types below were read from the live site on 11 Dec 2026 (read-only). Build and test it one ticket at a time (see "Test plan").

Two lists, one job:
1. **SLA elapsed, ticket not closed.** The service desk ticket is still open and a Jira SLA clock on it has breached.
2. **Closed, but the linked development ticket is not.** The support ticket was closed while the Bug, Technical Task or Technical Query that it is linked to is still open.

## How it will run
```
python -m agent.cli run --team <team> --board <id> --project <KEY> --jobs service_desk_watch [--key <ISSUE>] [--preview] [--apply]
```
Code will live in `agent/service_desk.py` (pure functions) and `service_desk_items` in `agent/runner.py` (the two cards). `--key` limits a run to one ticket. Dry run unless `--apply`. A new `Context` reader fetches the service desk issues; the existing Jira client is used with GET requests only.

## What the live data looks like (checked 11 Dec 2026)
- **Service desk projects:** MFSD (MobiFin Support Board) and DOSD (Digital Onboarding Service Desk). Their types: Incident Request, Service Request, Query, plus Environment Incident Request and Post-Incident review.
- **Development projects:** MFSL4 and DOL4, which hold Bug, Technical Task and Technical Query.
- **SLA fields (Jira Service Management):** `customfield_10081` Panamax Time to Resolution, `customfield_10136` Panamax Time to First Responce, `customfield_10105` Panamax Time To Restore. Each holds the running clock (`ongoingCycle`) with `breached`, `breachTime`, `goalDuration`, `elapsedTime`, `remainingTime` and `paused`, and the finished clocks (`completedCycles`). Example: DOSD-135 is an Incident Request still Open with `breached: true`, goal 480 h, 915 h elapsed.
- **Links already in use:** Incident Request to Bug uses `Blocks` (the Bug "blocks" the incident); Service Request to Technical Task uses `Problem/Incident`; Query to Technical Query uses `Relates`. The link type is not consistent, so the rule matches on the issue types at the two ends, never on the link name.
- The link object returned with each ticket already carries the linked issue's type and status, so no second request per link is needed.

## Inputs
- Team (selects `rules/<team>.yaml`), board id, project key (the board and project pick the Sprint jobs; this job uses its own projects below), optionally one issue key.
- Rules, new block `service_desk:` (all values are data):
  - `projects` (`[MFSD, DOSD]`), `types` (`[Incident Request, Service Request, Query]`).
  - `sla_fields` (a list of `{field: customfield_10081, name: Time to resolution}` and the two others) and `at_risk_pct` (warn when the remaining time is under this share of the goal, 20).
  - `pairs`: `Incident Request: Bug`, `Service Request: Technical Task`, `Query: Technical Query`. The development ticket counts at the end of any link type.
  - `closed_lookback_days` (30: only tickets closed within this window are checked, so old history does not flood the card), `max_rows` (10), `channel` (daily) and the ladder in `schedule.jobs.service_desk_watch`.
  - `missing_linked_ticket` (off by default, see "Options").
- Environment: the Jira read variables only.

## Steps
1. **Read the open tickets (Jira, read-only).** `project in (<projects>) AND issuetype in (<types>) AND statusCategory != Done`, with the status, priority, created date, links and the SLA fields.
2. **Find the elapsed SLAs (code).** For each ticket, each configured SLA whose running clock has `breached = true`. Evidence per row: the SLA name, the goal, the time elapsed, how long past the goal, and the breach time. A paused clock is shown as paused and flagged only if it is already breached. If remaining time is under `at_risk_pct` of the goal and the clock has not breached, the row is `at risk` (a warning, listed after the breached rows).
3. **Read the closed tickets (Jira, read-only).** The same projects and types, `statusCategory = Done` and `resolutiondate` within `closed_lookback_days`, with the links.
4. **Find the open development tickets (code).** For each closed ticket, each link whose other end is of the paired development type (`pairs`) and whose status category is not done. Evidence: both keys, the status of the development ticket and the date the support ticket was closed.
5. **Build two cards.** Each is a table with the key as a link, no people. Breached rows are highlighted.
   - SLA card: Key, Type, Priority, Status, SLA, Over the goal by, Linked dev ticket.
   - Closed-with-open-ticket card: Key, Type, Closed on, Linked ticket, its status.
   If a list is empty, the card says so ("No tickets with an elapsed SLA"), so silence is never mistaken for a failed run.
6. **Post to the channel** in the rules. The SLA list repeats daily until the ticket is closed, then escalates by the ladder (for example 5 daily posts, then Escalation every 2 days), like the other jobs. The closed-with-open-ticket list is posted weekly. A ticket stops appearing once it is closed (list 1) or once its development ticket is done (list 2), or when it is dismissed with `python -m agent.cli dismiss`.

## Output layout
SLA card (the Status and SLA cells of a breached row are highlighted):

| Key | Type | Priority | Status | SLA | Over the goal by | Linked dev ticket |
|---|---|---|---|---|---|---|
| DOSD-135 | Incident Request | P4 | Open | Time to resolution (goal 480 h) | 435 h | none |

Closed-with-open-ticket card:

| Key | Type | Closed on | Linked ticket | Its status |
|---|---|---|---|---|
| MFSD-12400 | Incident Request | 8 Dec | MFSL4-210 (Bug) | In Progress |

## Rules
- Code reads the SLA state, matches the pairs and decides what is listed. The SLA state comes from Jira's own SLA clock; this skill never recalculates a deadline.
- Read-only: nothing is written to Jira. The card is the only outbound action and follows the dry run, the channel and the no-repeat rules.
- Every row shows its evidence. No evidence, no row.
- Team level: the card lists tickets. It never shows or ranks assignees or reporters.
- Advisory: an elapsed SLA or a dangling Bug is a prompt to look, not a verdict. Some tickets close correctly without the development ticket.
- Say what is unknown: a ticket without an SLA field value, a project the token cannot read. Never list it as breached or clean.
- Privacy: only the key, type, priority, status and a short title. No ticket description or comments.

## Options (off by default)
- `missing_linked_ticket`: an Incident Request (or Service Request, Query) open for more than N days with no linked development ticket at all.
- The reverse: the development ticket is closed while the support ticket is still open.
- Include Environment Incident Request and Post-Incident review types.

## Test plan (one ticket at a time)
1. **Unit tests with fake Jira data:** breached, not breached, paused, at risk, no SLA value, a closed ticket with an open Bug, with a closed Bug, with no link, a link to a wrong type, the closed-lookback window, the empty card.
2. **Dry run with `--key DOSD-135`** (open, breached, 915 h against a goal of 480 h): the SLA card should list it with 435 h over the goal. A person confirms against the ticket in Jira.
3. **Dry run with `--key` on a closed ticket that has an open linked Bug**, found with a JQL search first. A person confirms the Bug is really open.
4. **Preview each card once** (`--preview --apply`) and read how it looks in the Daily channel.
5. **The whole project, dry run**, then the real post, then the schedule.

## Not covered
- Whether the SLA goals themselves are right: they come from Jira.
- The business hours calendar: Jira's SLA clock already applies it.
- Which person should act. The skill names tickets only.
- A ticket moved between projects, or links made in the other direction by tooling outside Jira.
