---
name: sprint-metrics
description: Compute sprint and flow metrics from Jira (velocity, scope change, carry-over, cycle time, WIP) and produce a one-page team scorecard with trends. Use at sprint end or when asked for team metrics.
---

# Sprint Metrics

Deterministic numbers first; the LLM only explains them.

## Inputs
Team, sprint (default: last closed), number of sprints for trend (default 6). Data from Jira directly or from the ETL tables in `Jira_ETL_master` output.

## Metrics (all computed in code)
- Committed vs completed points; completion %.
- Velocity (last N) and 3-sprint average.
- Scope change: points added / removed after sprint start.
- Carry-over: stories not finished and moved on.
- Cycle time and lead time (median, 85th percentile).
- WIP by day; items aging beyond the team's threshold.
- Defects raised vs stories completed (if issue types allow).

## Steps
1. Pull data, state the period and any data gaps (missing estimates, no status history).
2. Compute metrics and trends. Never fill gaps with guesses.
3. **Explain** (LLM): what changed vs the previous sprints, likely reasons that the data supports, and one or two coaching questions.

## Output
Scorecard table with trend arrows, 3-5 sentence narrative, data-quality notes.

## Guardrails
- Team-level metrics only. No per-person rankings.
- Say "not enough data" instead of extrapolating.
- Velocity is for planning, not for comparing teams. State this in the report.

## Model tier
Code for numbers; small model for narrative.
