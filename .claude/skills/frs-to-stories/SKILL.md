---
name: frs-to-stories
description: Turn an FRS from Confluence space TPE into a ranked, estimated, INVEST-compliant user-story backlog with Scrum Master sprint advice. Use when the user asks to verify an FRS, write stories from it, rank/estimate a backlog, or prepare sprint planning input.
---

# FRS to Stories (PO + Scrum Master workflow)

Follow the steps in order. Each step has an output and a gate. Never skip a gate,
and never invent requirements the FRS does not contain.

## Inputs
- FRS page title or page ID in Confluence space **TPE** (ask if not given).
- Optional: team velocity (points per sprint) and sprint length. Default 30 points / 2 weeks, and say so.
- If no Confluence connector is available, ask the user to paste the FRS text or attach the file.

## Step 1 - Fetch the FRS
Read the page (and child pages if the FRS is split). Record page ID, title and version.
Output: the raw text plus its source reference.

## Step 2 - Verify template and content  (GATE)
Check required sections: Purpose, Scope / Out of scope, Actors / Personas, Functional
requirements with IDs, Business rules, NFRs, Assumptions, Dependencies.
Check content quality: every requirement has an ID, is unambiguous and testable, and has
no contradictions or undefined terms ("fast", "user-friendly", "etc.").
Output: a verification table (section: found / missing; issue list with FRS reference).
**Gate:** if a required section is missing or any requirement is untestable, output the
gap report with clarifying questions and STOP. Continue only if the user says to proceed
with stated assumptions.

## Step 3 - List stories (INVEST)
Create one candidate story per cohesive requirement. Each must be:
Independent, Negotiable, Valuable (to a persona, not "build the API"), Estimable,
Small (fits in a sprint), Testable. Record the FRS reference for each.
Output: a list of ID, title, persona, FRS reference.

## Step 4 - Write each story
- "As a <persona>, I want <capability>, so that <benefit>."
- Acceptance criteria as Given / When / Then, covering the happy path, at least one
  negative case and relevant business rules.
- NFRs that apply (security, audit, performance) and open questions.
Run an INVEST self-check per story. Rewrite failures (max 2 passes), and flag what remains.

## Step 5 - Rank and map dependencies
- Score value with one method (WSJF or MoSCoW) and state which.
- Declare `depends_on` for each story. Dependencies must form a DAG. Detect cycles and
  resolve them by re-cutting the stories.
- Final order = dependency order first, value second.

## Step 6 - Estimate (Fibonacci) and split
- Suggested points from 1, 2, 3, 5, 8, 13 with a one-line rationale (complexity, risk,
  unknowns). Label these "suggested" because the team owns the final estimate.
- **If points > 5, split:**
  1. **Vertical first**: thin end-to-end slices that each deliver user value. Cut by workflow step,
     business rule, data variation, happy path vs. exception, or role.
  2. **Horizontal only as tasks** inside a slice (UI / API / DB / test). Never as separate
     stories, because they are not independently valuable.
- Re-estimate the children. Repeat up to 2 times. Anything still above 5 becomes a spike
  or goes back to the PO.

## Step 7 - Scrum Master review
- **Definition of Ready check** per story: persona, AC, FRS link, dependencies known, estimate <= 5,
  no open question blocking it. Mark Ready / Not ready with the reason.
- **Sprint suggestion**: fill sprints in rank order against velocity, never placing a story
  before its dependencies, with about 15% of capacity held back as buffer.
- **Risks and impediments**: cross-team dependencies, unclear NFRs, stories at 5 points
  with high uncertainty, and spikes needed.
- **Refinement agenda**: the questions the team should settle before planning.

## Step 8 - Approval (GATE)
Show the backlog summary table, sprint plan and open questions. Wait for explicit approval
before creating or changing anything in Jira. Output in Markdown/Excel until then.

## Output template (per story)
```
ID | Title | Rank | Points | Depends on | FRS ref
As a / I want / So that
Acceptance criteria (Given/When/Then)
NFRs / Tasks / Open questions / DoR status
```

## Rules
- Quote the FRS reference for every story. If you cannot, the story does not belong.
- Assumptions go in a separate list, never inside acceptance criteria.
- You advise, and the team and PO decide. Do not present estimates or sprint plans as final.
