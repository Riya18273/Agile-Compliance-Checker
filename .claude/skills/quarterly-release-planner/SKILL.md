---
name: quarterly-release-planner
description: After stories are created in Jira, plan the next quarterly release (start date, end date, estimated story points, scope), send the plan to the Product Owner in Microsoft Teams as a table for approval, and once the PO approves, plan the 14-day sprints for that release. Use when a batch of new stories is ready to be scheduled, at the start of a quarter, or when asked "what goes into next quarter's release?".
---

# Quarterly Release Planner

Turns created stories into a release plan the PO can approve, then into a sprint plan. It plans and proposes. The PO approves, and the team commits.

## Inputs
- Team (selects `rules/<team>.yaml`) and Jira project key.
- The quarter to plan (default: the next calendar quarter after today).
- From the rules: `sprint_length_days` (14), `release_planning` (cadence quarterly, buffer 15%, PO recipient, Teams channel), velocity window.
- Teams webhook URL in the environment variable `TEAMS_WORKFLOW_URL`. Never in a file.

## Steps
1. **Collect candidate stories (Jira, read-only).** Stories that are not done and not yet in a release (no fix version), with their estimates, ranking and dependencies. Separate them into *ready* (pass the team's Definition of Ready) and *not ready* (listed with the reason, never silently dropped).
2. **Fix the release window (code).** One release per calendar quarter: start = first day of the quarter, end = last day. Name it by the rules pattern (proposed `R2027-Q1`).
3. **Cut the quarter into sprints (code).** Sprints are `sprint_length_days` (14) calendar days, back to back from the release start. The number of whole sprints is `quarter days // 14`. The 6 to 8 spare days at the end (about half a sprint) are kept as the release hardening window for final regression and sign-off, not as a seventh sprint. Sprints stay inside the quarter: none crosses a quarter boundary, so a release owns all of its sprints and a story belongs to one release.
   | Quarter | Days | Sprints of 14 days | Spare days |
   |---|---|---|---|
   | Q1 2027 | 90 | 6 | 6 |
   | Q2 2027 | 91 | 6 | 7 |
   | Q3 2027 | 92 | 6 | 8 |
   | Q4 2027 | 92 | 6 | 8 |
   Example for Q1 2027: S1 1 Jan to 14 Jan, S2 15 Jan to 28 Jan, S3 29 Jan to 11 Feb, S4 12 Feb to 25 Feb, S5 26 Feb to 11 Mar, S6 12 Mar to 25 Mar, hardening 26 Mar to 31 Mar.
4. **Work out capacity (code).** Average velocity of the last N closed sprints (rules: window, default 3) x number of sprints x (1 - buffer, 15%). If there is no velocity history, say so and ask for a velocity; do not guess.
5. **Select the scope (code).** Take ready stories in rank order, dependencies first, until the capacity is full. A story is never included before the stories it depends on. Stories that do not fit are listed as "next release". Group the scope by epic.
   **A release must leave something that works and can be tested.** Run these four checks on the selected scope, then re-select until they pass or the leftovers are reported:
   - **5a. Dependency closure (code).** Every blocker of every story in scope (Jira "Blocks" links, shown as "is blocked by", and the FRS dependencies; epic membership and "Relates" links are not dependencies) must be done, already released, or planned in an earlier sprint of this release. If not, pull the blocker in and re-check capacity, or move the story out. Report each move with the blocking key.
   - **5b. Slice check.** A story should be a vertical slice that delivers user value on its own. Layer-only work is recognised by a marker in the title (rules: `layer_markers`, case-insensitive, spaces inside the brackets ignored; proposed: front, backend, admin, web portal, web channel, mobile). It must be linked to its counterpart ("Blocks", "Relates" or "Work item split" link, or the same epic with a link) and the counterpart must be in the same release, and in the same sprint where possible. A layer story with no linked counterpart is flagged for the PO to confirm; if the counterpart is outside the release, the story moves out.
   - **5c. Feature coverage (code).** Group by epic and classify each one: **Complete** (every open story of the epic is in this release or already released), **Working increment** (the PO has marked the slice with a label `slice-1`, `slice-2` and so on within the epic, where `slice-1` is that epic's MVP, and every story carrying that label is in scope), or **Incomplete** (neither). An incomplete epic does not ship as a feature: its stories move out. The one exception is a part the PO labels `feature-flag`, meaning it ships switched off and has been tested with the switch both on and off. The first release (the MVP) is the smallest set of stories that gives the main persona one end-to-end working flow; later releases add slices.
   - **5d. Testability (code).** Every story in scope has acceptance criteria and its test sub-tasks (TCC, TCE) from the Definition of Ready, and its tests can finish inside the release. A story without them is not ready and stays out, unless its title carries [NO-QA] in square brackets or it is labelled no-qa: it is then exempt and shown as waived in the report.
   - **5e. Enablers.** Stories labelled `enabler` (operational work such as deployments, upgrades and automation refactoring) are not user-value slices. They stay outside the slice and feature-coverage checks and get their own share of capacity (`enabler_capacity_pct`, set by the PO; if it is not set, ask, never guess). They appear in their own table in the plan. They still need an estimate, and dependency closure still applies to them.
   The checks prove that nothing the story needs is missing. They cannot prove that the feature works end to end, so the PO confirms each slice when approving the plan.
6. **Estimated story points for the release** = the sum of the points of the stories in scope. Show it next to the capacity so the PO sees the headroom or the overload. Stories without an estimate are listed and left out of the sum.
7. **Draft the plan table (Teams format).** Release name, start date, end date, number of sprints, estimated story points, capacity, scope by epic (stories, points), a feature coverage table (epic, stories in this release, stories in total, status, what works after the release), not-ready items, stories moved out by the dependency and slice checks, risks and open questions.
8. **Gate 1, dry run.** Show the card and the recipient to the coach. Send only after the coach approves.
9. **Send to the PO in Microsoft Teams** as a table (an Adaptive Card through a Teams Workflows webhook). Record: release, version of the plan, who it was sent to, when. Never send the same plan twice; a changed plan is sent as a new revision.
10. **Gate 2, PO approval.** The plan stays `sent` until the PO approves. Approval must come from the PO, recorded with who and when (for example an Approve / Request changes response). Anything else, or silence, is not approval. If the PO asks for changes, go back to step 5.
11. **Plan the sprints (only after approval).** Fill the sprints in order, rank and dependency order, against velocity minus the buffer. For each sprint: number, start date, end date, planned points, number of stories, a proposed sprint goal. Blockers go in earlier sprints than the stories they block, and a story's development and its tests (TCC then TCE) must fit in the same sprint. Each sprint should end with at least one outcome that can be demonstrated and tested; a sprint made only of enabling work gets a warning. Flag stories that are not ready.
12. **Send the sprint plan** (Teams table) to the PO and the Scrum Master after the coach approves it.
13. **Creating the release and sprints in Jira is a separate write.** Do it only after the user approves that step on its own.
14. **Audit.** One JSON per run with the inputs, the rules version, the plan, the approval record and what was sent.

## Output
- Release plan table: Release | Start | End | Sprints | Estimated points | Capacity | Scope (epics, stories, points).
- Feature coverage table: Epic | Stories in release | Stories total | Status (complete, working increment, incomplete) | What works after the release.
- Enablers table: Story | Points | Sprint, with the share of capacity they use.
- Sprint plan table (after approval): Sprint | Start | End | Points | Stories | Goal.
- Lists of not-ready stories, unestimated stories and stories pushed to the next release.

## Rules
- All dates, capacity, ordering and scope selection are code. The LLM only writes the scope summary and sprint goals.
- The plan is a proposal. Estimates and capacity are suggestions, and the team owns the commitment.
- Read-only on Jira. The Teams message is the only outbound action, and it needs the coach's approval first.
- No sprint plan before the PO's recorded approval.
- A release never contains a story whose blocker is neither done, released nor planned earlier, and never ships half a feature as if it were finished.
- Say what is missing instead of passing a check by default: no epic on a story, no dependency links, no slice marked by the PO.
- Team-level only. No individual workload or performance.
- Say plainly when data is missing (no velocity, unestimated stories, no ranking) instead of filling it in.
