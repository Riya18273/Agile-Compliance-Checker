---
name: refinement-auditor
description: Score backlog readiness for the next two sprints (INVEST, estimates, acceptance criteria, dependencies) and produce a refinement agenda. Use before backlog refinement or when asked "is our backlog ready?".
---

# Refinement Auditor

Read-only. Reuses the INVEST, estimate and split logic of `frs-to-stories`, applied to stories that already exist in Jira.

## Inputs
Jira project/board, team name, horizon (default: stories ranked to fill the next 2 sprints at current velocity).

## Steps
1. **Select** the top of the backlog covering the horizon.
2. **Check each story (code first, LLM for quality):**
   - Persona and benefit present; acceptance criteria in Given/When/Then form with a negative case.
   - Estimate present, on the Fibonacci scale, at or below the split threshold.
   - Dependencies identified, no cycles, none on unrefined items.
   - FRS/Confluence link present.
   - INVEST review for Independent, Valuable, Small, Testable (LLM, structured output).
3. **Score readiness**: % ready for the horizon, with the reasons for each not-ready story.
4. **Agenda**: order the refinement session by (value x blocked-by-this), listing the question the team must answer per story. Propose splits (vertical first; horizontal work as tasks) for oversized items.

## Output
Readiness score, not-ready table (key, reasons, suggested action), proposed refinement agenda with time-boxes.

## Guardrails
- Suggested points and splits are proposals. The team decides.
- Never rewrite stories in Jira. Offer rewritten text in the report only.

## Model tier
Mid model for INVEST and acceptance-criteria quality; small model for formatting.
