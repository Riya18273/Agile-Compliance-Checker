---
name: coaching-report
description: Combine the outputs of the other agents into a per-team or multi-team coaching report with trends, maturity score and suggested coaching actions. Use at sprint end, monthly, or for a PMO roll-up.
---

# Coaching Report

Consumes stored results from `sprint-planning-compliance`, `daily-scrum-health`, `refinement-auditor`, `review-retro-checker` and `sprint-metrics`. It does not re-query Jira except to fill gaps.

## Inputs
Team(s), period (sprint or month), audience (coach | PMO | leadership).

## Steps
1. **Collect** the latest run results per team from the run history. List which ceremonies have no data.
2. **Maturity score** per ceremony from the rules the team agreed (pass rate and trend over the last N sprints). Show the formula.
3. **Findings**: top recurring violations with evidence links; improvements since last period.
4. **Coaching actions**: at most 3 per team, each with the evidence, the suggested conversation and a measurable target (e.g. "DoR pass rate 60% -> 80% in 2 sprints").
5. **Follow-up**: status of previous coaching actions (done / in progress / not started).
6. **Audience tailoring**: coach version has detail and evidence; leadership version has trends and risks only.

## Output
Report page (Markdown, optionally Confluence page after approval): scorecard, trends, findings, actions, follow-ups.

## Guardrails
- Publish to Confluence only after the coach approves.
- No individual-level conclusions. Team and process only.
- Cite the run (date, sprint) behind every number.

## Model tier
Mid model for synthesis and recommendations; code for scores and trends.
