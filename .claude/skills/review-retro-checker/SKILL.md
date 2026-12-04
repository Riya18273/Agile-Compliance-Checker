---
name: review-retro-checker
description: Check that Sprint Review and Retrospective followed the agreed format and that retro actions were tracked and closed. Use after a ceremony, or when asked "did last retro's actions get done?".
---

# Review / Retro Checker

Works from meeting evidence (transcript or notes) and Jira/Confluence. **Team-level only.**

## Privacy gate (before anything else)
Confirm the team agreed to transcript analysis and that the data may be processed by the chosen model. If not confirmed, work from notes and Jira only and say so.

## Inputs
Team, sprint, ceremony type (review | retro), source of evidence (meeting record, Confluence notes page).

## Steps
1. **Load rules**: expected duration, required outputs (review: demo of each done story, stakeholder feedback captured; retro: what went well / improve / actions).
2. **Verify it happened**: meeting exists, start/end time, time-box respected.
3. **Check content:**
   - Review: each completed story demonstrated or explicitly skipped; feedback and backlog changes captured.
   - Retro: improvement actions each have an owner and due date; no more than the agreed number of actions.
4. **Close the loop**: for the previous retro, list actions and their status (done / open / dropped) from Jira.
5. **Summarise** decisions and action items with the meeting timestamp as evidence.

## Output
Compliance table (rule, status, evidence), action tracker (action, owner, due, status), short summary.

## Guardrails
- No individual talk-time, sentiment or performance scoring.
- Quote at most a short phrase as evidence; do not reproduce transcripts.
- Report gaps ("no owner on action 2") instead of inventing owners.

## Model tier
Mid model for transcript analysis; small model for action-tracker formatting.
