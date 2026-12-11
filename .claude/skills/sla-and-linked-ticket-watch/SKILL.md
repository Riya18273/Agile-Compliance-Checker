---
name: sla-and-linked-ticket-watch
description: Watch the service desk projects in Jira (Incident Request, Service Request, Query). Highlight tickets whose SLA has elapsed (breached) and that are not closed yet, and list service desk tickets that were closed while the linked development ticket is still open (Incident to Bug, Service Request to Technical Task, Query to Technical Query). Use for the daily SLA check, or when asked "which tickets have breached SLA?" or "which incidents were closed without closing their bug?".
---

# SLA and Linked Ticket Watch

Status (11 Dec 2026):
- **Built** as two jobs, `sla_breach_watch` and `closed_ticket_open_link`, with their cards, rules and 15 unit tests. Read-only: it writes nothing to Jira.
- **Dry-run on live data, MFSD only, with the resolution rule:** 3 of 124 open tickets have a breached SLA and none is due or elapsed today (that rule is covered by unit tests only, until a ticket falls due today); 8 tickets closed in the last 30 days with the linked Bug or Technical Task still without a resolution. The DOSD-135 card was previewed once to Daily and Escalation.
- **Switched off for the scheduled run** (`enabled: false` in the rules) until each card has been previewed and the team has confirmed the rows. `--jobs <job>` still runs it by hand.
- The Jira fields and link types below were read from the live site on 11 Dec 2026 (read-only).

Two lists, two jobs (each has its own card, channel and ladder):
1. **SLA elapsed, ticket not closed** (`sla_breach_watch`). The service desk ticket is still open and a Jira SLA clock on it has breached.
2. **Closed, but the linked development ticket is not** (`closed_ticket_open_link`). The support ticket was closed while the Bug, Technical Task or Technical Query that it is linked to is still open.

## How it will run
```
python -m agent.cli run --team <team> --board <id> --project <KEY> --jobs sla_breach_watch,closed_ticket_open_link [--key <ISSUE>] [--preview] [--apply]
```
Code: `agent/service_desk.py` (pure functions), `sla_items` and `closed_link_items` in `agent/runner.py` (the cards), `JiraClient.search` (a GET search), `Context.service_desk`. `--key` limits a run to one ticket. Dry run unless `--apply`. `--preview --apply` posts each card once, marked as a preview.

## When a ticket counts as open (decided by the team, 11 Dec 2026)
A ticket is **open until its resolution is set**, whatever its status is called: "Waiting For Agent", "Dev. Done" or "In Production" without a resolution are still open. This applies to the service desk tickets and to the linked development tickets. The searches use `resolution is EMPTY` (open) and `resolution is not EMPTY AND resolutiondate >= <window>` (closed). The link object carries no resolution, so one extra read-only search (`key in (...)`) fetches it for the linked development tickets. If a ticket's resolution cannot be read, its status category stands in.

## What the live data looks like (checked 11 Dec 2026)
- **Service desk projects:** MFSD (MobiFin Support Board) and DOSD (Digital Onboarding Service Desk). Their types: Incident Request, Service Request, Query, plus Environment Incident Request and Post-Incident review.
- **Development projects:** MFSL4 and DOL4, which hold Bug, Technical Task and Technical Query.
- **SLA fields (Jira Service Management):** `customfield_10081` Panamax Time to Resolution, `customfield_10136` Panamax Time to First Responce, `customfield_10105` Panamax Time To Restore. Each holds the running clock (`ongoingCycle`) with `breached`, `breachTime`, `goalDuration`, `elapsedTime`, `remainingTime` and `paused`, and the finished clocks (`completedCycles`). Example: DOSD-135 is an Incident Request still Open with `breached: true`, goal 480 h, 915 h elapsed.
- **Links already in use:** Incident Request to Bug uses `Blocks` (the Bug "blocks" the incident); Service Request to Technical Task uses `Problem/Incident`; Query to Technical Query uses `Relates`. The link type is not consistent, so the rule matches on the issue types at the two ends, never on the link name.
- The link object returned with each ticket already carries the linked issue's type and status, so no second request per link is needed.

## Inputs
- Team (selects `rules/<team>.yaml`), board id, project key (the board and project pick the Sprint jobs; this job uses its own projects below), optionally one issue key.
- Rules, new block `service_desk:` (all values are data):
  - `projects` (`[MFSD]` in the m5r rules since 11 Dec, at the team's request; `[MFSD, DOSD]` in the example), `types` (`[Incident Request, Service Request, Query]`).
  - `highlight_today` (true): an SLA due today or elapsed today is listed first and highlighted, with the time (see step 2).
  - `sla_fields` (a list of `{field: customfield_10081, name: Time to resolution}` and the two others) and `at_risk_pct` (warn when the remaining time is under this share of the goal, 20).
  - `pairs`: `Incident Request: Bug`, `Service Request: Technical Task`, `Query: Technical Query`. The development ticket counts at the end of any link type.
  - `closed_lookback_days` (30: only tickets closed within this window are checked, so old history does not flood the card) and `max_rows` (10).
  - The ladders in `schedule.jobs`: `sla_breach_watch` (Daily, 5 posts, then Escalation every 2 days, 4 times) and `closed_ticket_open_link` (Weekly, every 7 days until the development ticket is done). Both have `enabled: false` for now.
- Environment: the Jira read variables only.

## Steps
1. **Read the open tickets (Jira, read-only).** `project in (<projects>) AND issuetype in (<types>) AND resolution is EMPTY`, with the status, priority, created date, links and the SLA fields.
2. **Find the elapsed SLAs (code).** For each ticket, each configured SLA whose running clock has `breached = true`. Evidence per row: the SLA name, the goal, the time elapsed, how long past the goal, and the breach time. A paused clock is shown as paused and flagged only if it is already breached. **Due today and elapsed today:** a clock whose goal time falls on today's date is highlighted in the Due column ("Due today 17:30" when it has not breached yet, "Elapsed today 08:15" when it has) and its ticket is listed first, even when plenty of the goal remains. A paused clock is never "due today". The time is Jira's breach time as returned (India time on this site); today is the date on the machine that runs the job. If remaining time is under `at_risk_pct` of the goal and the clock has not breached, the row is `at risk` (a warning, listed after the breached rows).
3. **Read the closed tickets (Jira, read-only).** The same projects and types, with a resolution set and `resolutiondate` within `closed_lookback_days`, with the links.
4. **Find the open development tickets (code).** For each closed ticket, each link whose other end is of the paired development type (`pairs`) and that has no resolution. Evidence: both keys, the status of the development ticket and the date the support ticket was closed.
5. **Build two cards.** Each is a table with the key as a link, no people. Breached rows are highlighted.
   - SLA card: Key, Type, Priority, Status, SLA, Over the goal by, Linked dev ticket.
   - Closed-with-open-ticket card: Key, Type, Closed on, Linked ticket, its status.
   If a list is empty no card is built (a daily "all clear" card would repeat and escalate). The run report says how many tickets were checked, so silence is never mistaken for a failed run.
6. **Post to the channel** in the rules. The SLA list repeats daily until the ticket is closed, then escalates by the ladder (for example 5 daily posts, then Escalation every 2 days), like the other jobs. The closed-with-open-ticket list is posted weekly. A ticket stops appearing once it is closed (list 1) or once its development ticket is done (list 2). A ticket in list 1 can be dismissed with `python -m agent.cli dismiss --team <team> --key sla_breach_watch:<TICKET>`; the run report prints the command.

## Output layout
SLA card (the Status and SLA cells of a breached row are highlighted):

| Key | Type | Priority | Status | SLA | Time | Due | Linked development ticket |
|---|---|---|---|---|---|---|---|
| MFSD-12499 | Service Request | P4 | Open | Panamax Time to First Responce (elapsed) | 163 h over the 24 h goal | Elapsed 7 d ago | none |

A ticket can show several SLAs separated by `;` (resolution, first response, restore). The SLA cell of a breached clock is highlighted. A nearly-out-of-time clock reads "(nearly out of time)" with the hours left.

Closed-with-open-ticket card:

| Key | Type | Closed on | Linked ticket | Its status |
|---|---|---|---|---|
| MFSD-12072 | Incident Request | 30 Nov 2026 | MFSL4-2918 (Bug) | Waiting For Agent |

## Rules
- Code reads the SLA state, matches the pairs and decides what is listed. The SLA state comes from Jira's own SLA clock; this skill never recalculates a deadline.
- Read-only: nothing is written to Jira. The card is the only outbound action and follows the dry run, the channel and the no-repeat rules.
- Every row shows its evidence. No evidence, no row.
- Team level: the card lists tickets. It never shows or ranks assignees or reporters.
- Advisory: an elapsed SLA or a dangling Bug is a prompt to look, not a verdict. Some tickets close correctly without the development ticket.
- Say what is unknown: a ticket without an SLA field value, a project the token cannot read. Never list it as breached or clean.
- Privacy: only the key, type, priority, status, the SLA numbers and the linked ticket's key, type and status. No title, description, comments or people.

## Options (not built)
- `missing_linked_ticket`: an Incident Request (or Service Request, Query) open for more than N days with no linked development ticket at all.
- The reverse: the development ticket is closed while the support ticket is still open.
- Include Environment Incident Request and Post-Incident review types.

## Test plan (one ticket at a time)
1. **Unit tests with fake Jira data:** breached, not breached, paused, at risk, no SLA value, a closed ticket with an open Bug, with a closed Bug, with no link, a link to a wrong type, the closed-lookback window, the empty card.
2. **Dry run with `--key DOSD-135`** (open, breached, 915 h against a goal of 480 h): the card lists it with 435 h over the goal. **Done 11 Dec, before the project was narrowed to MFSD** (add DOSD to `projects` to repeat it). A person still confirms it against the ticket in Jira.
3. **Dry run of the closed list**: it found 8 tickets, for example MFSD-12072 (Incident Request, closed 30 Nov) linked to MFSL4-2918 (Bug, status Waiting For Agent). The team confirmed (11 Dec) that "Waiting For Agent" means the Bug is still open: open until the resolution is set.
4. **Preview each card once** (`--preview --apply`) and read how it looks in the Daily channel.
5. **The whole project, dry run**, then the real post, then the schedule.

## Not covered
- Whether the SLA goals themselves are right: they come from Jira.
- The business hours calendar: Jira's SLA clock already applies it.
- An SLA that breached earlier and is now finished (a completed clock) on a ticket that is still open: only the running clock is read.
- A ticket in a finished-looking status without a resolution counts as open (the team's rule), so its SLA is still listed. If the team wants such tickets left out, the fix is to set their resolution in Jira.
- Which person should act. The skill names tickets only.
- A ticket moved between projects, or links made in the other direction by tooling outside Jira.
