---
name: story-estimate-invest-review
description: When a sprint starts, review each story in it for a story point estimate that looks wrong against similar finished stories, and for INVEST gaps (Independent, Negotiable, Valuable, Estimable, Small, Testable), then post one card with the key, the points now, the suggested points, the INVEST gaps and the reason. Use on the day a sprint starts, or when asked "are these estimates right?" or "do these stories meet INVEST?".
---

# Story Estimate and INVEST Review

Status:
- **Built (9 Dec 2026):** the INVEST gaps from code (Independent, Estimable, Small, Testable), the card, and `--key` to review one story. Tested with fake data, and dry-run on one real story (M5R-8903): the card showed "Testable: 0 acceptance criteria, 2 needed". It has not been posted to Teams yet.
- **Not built:** the suggested points from similar finished stories, and the Claude parts (Negotiable, Valuable, a second opinion on the points). The card therefore has no "Points suggested" column yet.

The team estimates and the team decides. This skill gives a second opinion with its evidence, and says "not enough information" instead of guessing.

## How it will run
```
python -m agent.cli run --team <team> --board <id> --project <KEY> --jobs estimate_review [--key <ISSUE>] [--preview] [--apply]
```
`--key` limits a run to one story. Code: `agent/estimate_review.py` (the INVEST checks; the comparison will be added here) and `estimate_review_items` in `agent/runner.py` (the card). The Claude part uses `agent/llm.py`, shared with the acceptance criteria drafter. Dry run by default. A real run builds the card only on the day the sprint starts (and the day after, if a run was missed) and posts it once per sprint.

## Inputs
- Team (selects `rules/<team>.yaml`), board id, project key, optionally one issue key.
- Rules, new block `estimate_review:` (all numbers are data):
  - Built: `estimate_review.max_rows` (10), `estimate_review.invest` (a switch per letter), and in `schedule.jobs.estimate_review` the channel (daily), `max_posts` (1) and `trigger_window_days` (1).
  - Not built yet: `history_sprints` (how many closed sprints to compare against, 6), `min_comparables` (3), `steps_apart_to_flag` (2: how many steps on the point scale the suggestion must differ to be shown).
  - `invest:` one switch per letter (`independent`, `negotiable`, `valuable`, `estimable`, `small`, `testable`), `llm_checks` (negotiable and valuable, off until the Claude API is in use).
- Also read: `story.point_scale` (the point scale), `story.split_threshold` (the size above which a story must be split), the Definition of Ready (`min` criteria) and `release_planning.dependency_link_types`.
- Environment: the Jira read variables. `ANTHROPIC_API_KEY` only for the Claude parts.

## Steps
1. **Find the stories (Jira, read-only, code).** The sprint that started today (or yesterday), its work items (not epics, sub-tasks or defects), with the points, the criteria count, the links and the epic.
2. **INVEST from code, per story.** Each gap has a short reason that quotes the data:
   | Letter | Gap when |
   |---|---|
   | Independent | A blocking link points to an issue that is not done (names the key) |
   | Estimable | No points, or points not on the agreed scale |
   | Small | Points above the split threshold |
   | Testable | Fewer acceptance criteria than the Definition of Ready asks for |
3. **Suggested points from similar finished stories (code).** From the last `history_sprints` closed sprints, take the finished stories that are similar: same epic or component, shared words in the title, and a similar size (criteria count, number of sub-tasks). With at least `min_comparables`, the suggestion is the value on the point scale nearest to the median of their points. Shown only when it differs from the current points by `steps_apart_to_flag` or more steps. With fewer comparables the card says "not enough similar stories" and shows no number.
4. **Remarks (code first).** The reason is built from facts: "3 similar finished stories: M5R-101 8 pts, M5R-107 8 pts, M5R-112 13 pts, median 8". If time was logged on those stories, the hours per point is added.
5. **Claude, only when switched on (mid model tier).** Two jobs, both advisory and labelled as such:
   - Negotiable and Valuable, which code cannot judge: structured output with a yes or no and one sentence of reason, using only the story text.
   - An optional second opinion on the points, given your point scale and the comparable stories as reference. It is shown in a separate, labelled line and never replaces the code's suggestion.
6. **Build the card.** One table, one row per story that has a gap or a differing estimate: Key (link), Points now, Points suggested, INVEST gaps, Remarks. Stories with nothing to show are not listed. If none has anything, the card says "no estimate or INVEST concerns found" and states how many stories were checked.
7. **Post once per sprint** to the channel in the rules, with a button that opens the listed stories in Jira. Nothing is written to Jira or Confluence.

## Output layout
Built now (the Key cell is a link and the INVEST gaps cell is highlighted in red):

| Key | Title | Points now | INVEST gaps | Why |
|---|---|---|---|---|
| M5R-130 | Add currency filter | 5 | Independent, Testable | Blocked by M5R-118, which is not done; 1 acceptance criteria, 2 needed |

Planned, once the comparison is built, with the extra column:

| Key | Points now | Points suggested | INVEST gaps | Remarks |
|---|---|---|---|---|
| M5R-123 | 2 | 8 | Small | 3 similar finished stories at 8, 8 and 13 points (median 8) |

## Rules
- Code does the INVEST checks that can be code, finds the comparable stories and picks the suggestion. Claude judges only what code cannot, and only when switched on.
- Reads are read-only. The card is the only outbound action and follows the dry run, the channel and the no-repeat rules. Nothing changes in Jira: the team changes an estimate or not.
- Every suggestion shows its evidence (the stories compared). No evidence, no suggestion.
- Team level: the card lists stories. It never lists, counts or ranks people, and it does not use who estimated a story.
- A story is a proposal for discussion. The card says so.
- Say what is unknown: no comparables, no time logged, a story without a description. Never fill the gap with a guess.
- Privacy: the Claude parts send story text to the Claude API. Use them only after the team has agreed to that.

## Test plan (one story at a time)
1. **Unit tests with a fake Jira:** each INVEST gap on its own, the suggestion with 0, 2 and 3 or more comparables, the flag threshold in steps, a story with nothing to show is not listed.
2. **Dry run with `--key` on one real story** from the current sprint (done for M5R-8903): check each gap and the remark against the story in Jira. A person confirms the gaps are right.
3. **Preview that one story's card** (`--preview --apply`, test channel or the Daily channel once) and read how it looks.
4. **A whole sprint, dry run**, then the real post on the next sprint start.
5. Add the Claude checks last, on one story, after the shared Claude wrapper exists.

## Not covered
- The point suggestion is weak while there are few finished stories. At present the team finishes about two stories a sprint, so most stories will show "not enough similar stories". The INVEST column from code does not depend on history.
- Valuable and Negotiable are judgments. The Claude answer is a prompt for discussion, not a verdict.
- It does not look at sub-task estimates, or at how long the story has taken so far in the sprint.
