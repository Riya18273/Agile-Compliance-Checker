---
name: sprint-planning-compliance
description: Audit a Jira sprint against the team's agreed planning rules (Definition of Ready, capacity vs velocity, sprint goal, dependencies). Use before or right after Sprint Planning, or when asked "is Sprint N compliant / ready to start?".
---

# Sprint Planning Compliance

Read-only. Compare the sprint with the team's rules in `rules/<team>.yaml`. A violation means a rule the team agreed to, never your opinion.

## Inputs
Jira board/sprint ID (or "next sprint"), team name (selects the rules file). Ask if missing.

## Steps
1. **Load rules** for the team. If none exist, use `rules/team-rules.example.yaml` and say so.
2. **Fetch** sprint issues with: type, status, points, assignee, description, acceptance criteria field, linked issues, labels, epic.
3. **Check, in code where possible:**
   - Sprint goal present.
   - Committed points <= average velocity of the last 3 sprints (+ tolerance from rules).
   - Each story meets Definition of Ready: persona/description, acceptance criteria, estimate set and <= split threshold, no blocking open question, epic/FRS link
   - Optional DoR items, switched on in the team rules by name (an unknown name is an error, never silently ignored):
     `assignee_present`, `fix_version_present`, `component_present` (never epics or sub-tasks),
     `required_subtasks` (each story has SDT, TCC and TCE sub-tasks: Scrum Development Task, Test Case Creation, Test Case Execution; a story marked [NO-QA] in square brackets in its title, or labelled no-qa, is exempt and shown as waived),
     `no_time_logged_before_sprint_tagging` (no work log dated before the issue was first added to a sprint; carried-over stories are measured against their first sprint).
   - Dependencies: no story depends on an issue outside the sprint that is not done.
   - Unassigned work, stories larger than the threshold, items with no estimate.
4. **Explain** (LLM): for each violation give the evidence (issue key + field) and a one-line suggested fix.
5. **Score**: pass / pass with warnings / fail, with counts per rule.

## Output
Markdown table: rule, status, evidence (issue keys), suggested fix. Then a short summary the coach can read aloud.

## Guardrails
- Never edit Jira. Suggestions only.
- Every finding cites an issue key. No key, no finding.
- Allow waivers listed in the rules file and show them as "waived", not as violations.

## Model tier
Checks are code. Use the small model for wording the explanations; escalate to the mid model only for ambiguous acceptance-criteria quality.
