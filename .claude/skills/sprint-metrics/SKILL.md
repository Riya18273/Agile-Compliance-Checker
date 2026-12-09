---
name: sprint-metrics
description: Build a team scorecard for a completed Jira sprint (committed, added, completed and carried-over points, lead and cycle time, defects) with the two sprints before it as a trend, and post it once to the Weekly channel. Use after a sprint is completed, or when asked "how did the sprint go in numbers?".
---

# Sprint Metrics

Plain numbers for a closed sprint, side by side with the sprints before it. Every number is computed in code. The LLM is not involved, and nothing here judges a team.

## How to run it
```
python -m agent.cli run --team <team> --board <id> --project <KEY> --jobs sprint_metrics [--preview] [--apply]
```
Code: `agent/metrics.py` (pure functions: the numbers, the trend rows, ageing) and `metrics_items` in `agent/runner.py` (builds the message). Dry run by default. `--preview` takes the latest closed sprint even when it was completed long ago; a real run builds the scorecard only when a sprint was completed within `trigger_window_days` (7) and posts it once per sprint (key `<sprint id>:metrics`). The channel and the one-post ladder come from `schedule.jobs.sprint_metrics`.

## Inputs
- Team (selects `rules/<team>.yaml`), the board id and the project key.
- Rules, block `metrics:` `lead_and_cycle_time`, `scope_change`, `defects_vs_stories` (each switches a group of rows on or off), `trend_sprints` (how many sprints are shown side by side, default 3), `carry_over_max_pct` and `aging_days` (empty means no limit: the number is shown with no verdict).
- Also read: `jira.defect_issue_types` (defects are counted, not treated as stories) and `planning.scope_added_after_start.grace_days` (what counts as added after the start).

## What is measured
| Row | Definition |
|---|---|
| Committed points | Stories and tasks in the sprint that were added on or before the start day (plus `grace_days`). Epics, sub-tasks and defects are not work items here. |
| Added after the start | Work items first added to a sprint, or created, after the start day. |
| Completed points | Done, and the last status change is on or before the day the sprint was completed. An item finished later is carried over. |
| Completion | Completed points over committed plus added. |
| Carried over | Every other work item, in points and as a share. |
| Lead time | Creation to done, in days: median and 85th percentile, over the items completed in the sprint. |
| Cycle time | The first status change to done, in days: median and 85th percentile. |
| Defects, stories completed | Defects found in the sprint against stories completed. |

The Trend column compares the last two sprints (up, down, same). It states direction only, never good or bad.

## Steps
1. **Find the sprint** (code): the sprint completed within the trigger window, and the closed sprints before it (`trend_sprints` in all).
2. **Read the items** of each (Jira, read-only). A sprint that cannot be read is reported as a problem and left out; the error text is cleaned.
3. **Compute** the numbers per sprint. A value that cannot be measured is shown as `n/a`, never filled with a guess.
4. **Build the message:** the table, one column per sprint (headed by its end date), plus the lines below.
5. **Post once** to the Weekly channel. Nothing is written to Jira or Confluence.

## Lines under the table
- The completed over total points of the sprint.
- A line only when a limit is set and passed (`carry_over_max_pct`), or when ageing items exist (`aging_days`).
- A data gap line when items had no estimate (they count as 0 points).
- A reminder that removal from a sprint is not measured, that velocity is for planning and not for comparing teams, and that the scorecard is team level only.

## Guardrails
- Team level only: no per-person numbers, no ranking, no names.
- Removal from a sprint after the start cannot be measured (Jira lists only the items still in the sprint). Say so, never imply it.
- A first status change straight to Done gives a cycle time of 0 days: that is the data, not a fault.
- Say `n/a` or "not enough data" instead of extrapolating.
- Advisory: the team reads the numbers and decides what they mean.

## Not built
- A narrative that explains the changes (it needs the Claude API, which has never been run).
- WIP by day (it needs the full status history per day).
- Time spent against capacity is a separate job: `worklog_vs_capacity`.
