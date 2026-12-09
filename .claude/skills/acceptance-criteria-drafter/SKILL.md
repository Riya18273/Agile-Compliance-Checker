---
name: acceptance-criteria-drafter
description: Find backlog stories in Jira that have no acceptance criteria, draft Given/When/Then criteria for each with Claude, put every draft on its own Confluence review page for a person to edit and approve or reject, and after approval append the criteria to the Jira story's description under the heading "Acceptance Criteria". Use when stories are missing criteria before refinement or sprint planning, or when asked "can you write the acceptance criteria for these stories?".
---

# Acceptance Criteria Drafter

Status: **designed, not built yet.** The code, the Jira write token and the Claude API key do not exist yet. Build and test it one story at a time (see "Test plan").

A story without acceptance criteria fails the Definition of Ready. This skill proposes criteria, lets a person decide, and only then writes to Jira. Nothing reaches Jira without an explicit approval.

## How it will run
```
python -m agent.cli ac-draft --team <team> --board <id> [--key <ISSUE>] [--apply]   # find stories, draft, publish review pages (dry run unless --apply)
python -m agent.cli ac-apply --team <team> [--key <ISSUE>] [--apply]                 # write the approved drafts to Jira (dry run unless --apply)
```
`--key` limits a run to one story: the first live runs use it. The Teams card is a job in `agent/runner.py` (`acceptance_criteria_drafts`). Code will live in `agent/ac_drafter.py`, `agent/jira_writer.py` (the only Jira writer, like `confluence_writer.py` for Confluence) and `agent/llm.py` (the Claude call).

## Inputs
- Team (selects `rules/<team>.yaml`), the board id, optionally one issue key.
- Rules, new blocks (all numbers are data):
  - `acceptance_criteria_drafter:` `horizon_sprints` (how much of the top of the backlog is looked at, default 2 sprints), `max_drafts_per_run` (5), `min_criteria` (2), `require_negative_case` (true), `heading` ("Acceptance Criteria"), `page_title_prefix` ("AC draft: "), `channel` (weekly).
  - `jira_writes:` `allowed_projects` (the writer refuses any other), `token_env` (`JIRA_WRITE_TOKEN`), `dry_run_default` (true).
  - `confluence_writes:` the review pages go to the allowed test space (TCOM), and the title `"AC draft: *"` joins `refresh_pages` for the status banner only.
- Environment: the Jira and Confluence read variables, `CONFLUENCE_WRITE_TOKEN`, `JIRA_WRITE_TOKEN` (a separate token, never the read token), `ANTHROPIC_API_KEY`.

## Steps
1. **Find the stories (Jira, read-only, code).** Ranked backlog stories and tasks that are not done, within the horizon, whose criteria count is below `min_criteria`. The count is the existing Definition of Ready check (`count_criteria`: Given lines in the description, or the criteria field). Skip a story that already has a review page.
2. **Draft (Claude, mid model tier).** Input: the story title, its description, its epic and the epic's description, and the team's rule that criteria are Given/When/Then with at least `min_criteria` scenarios including one negative case. Output: structured, a list of scenarios, each with given, when, then and a flag for negative. A draft that does not pass the format check in step 3 is dropped, not shown.
3. **Check the draft (code).** At least `min_criteria` scenarios, every scenario has all three parts, at least one negative case when required, no scenario repeated. A draft that fails is reported as "could not draft" for that story. Never repaired by guessing.
4. **Publish one review page per story (Confluence, write, dry run unless `--apply`).** Title `AC draft: <KEY> - <story title>`. The page is created once and never overwritten, so a person's edits are safe. Layout, top to bottom:
   - The story: key as a link, title, status, and the description from Jira as it is today (read-only copy).
   - **Proposed acceptance criteria:** the scenarios as editable text. This is the part a person edits.
   - **Your decision:** two Confluence tasks, "Approve this draft" and "Reject this draft". The person ticks one.
   - A footer line the code writes: when the draft was made, the story's `updated` time and a fingerprint of its description at that moment (used in step 7).
5. **Tell the team (Teams, weekly channel, dry run unless `--apply`).** One card: the stories with a draft ready, as a table (Key, Title, Scenarios, Review page link), a button to the drafts and a button to open the stories in Jira. The card only lists. Nothing is decided in Teams.
6. **Read the decisions (Confluence, read-only, code).** For each review page: Approve ticked and Reject not ticked is approved. Reject ticked is rejected. Neither is pending. Both ticked is "unclear" and is skipped. The approved text is read from the page as it is now, so the person's edits count.
7. **Write to Jira (`ac-apply`, dry run unless `--apply`).** For each approved page, in order:
   - Re-read the story. Skip with a reason if the project is not allowed, if the description already contains the heading, or if the description changed since the draft (fingerprint differs).
   - Build the new description as the old description unchanged, followed by the heading and the approved scenarios (Atlassian Document Format). Never replace the existing text.
   - Update the story, then mark the page "Applied on <date>" and record it. One audit entry per story.
8. **Dry run first.** `ac-draft` and `ac-apply` print what they would create or write, and write nothing without `--apply`.

## Output layout
- The review page as in step 4.
- The Teams card as in step 5.
- A run report with, per story: the key, `drafted`, `could not draft` (with the reason), `approved`, `rejected`, `pending`, `skipped` (with the reason) or `written`.

## Rules
- Code decides what is missing, what passes the format check, what is approved and what may be written. Claude only drafts the text.
- Reads are read-only. Writes are Confluence review pages (test space only) and the Jira description (allowed projects only, append only), each opt-in with `--apply`.
- The Jira write token is separate from the read token. Secrets live only in `.env` or the shell, never in files, reports, pages or messages.
- Never send twice and never write twice: a page that exists is not recreated, and a story that has the heading is skipped.
- Team level: the draft and the report name stories and pages, not people. The approval is whoever ticked the box in Confluence, and the skill does not record or rank who that was.
- Privacy: the story text goes to the Claude API. Use it only after the team has agreed to that, and send no more than the title, description and epic.
- Advisory: criteria are proposals. A person edits, approves or rejects.

## Test plan (one story at a time)
1. **Unit tests with a fake Jira, Confluence and Claude:** no criteria is found, a story with criteria is skipped, a bad draft is dropped, both ticks are "unclear", a changed description is skipped, the heading is never added twice.
2. **Dry run, `--key` one test story:** `ac-draft` prints the page it would create. No key and no write needed except the read token and `ANTHROPIC_API_KEY`.
3. **Publish one review page for that story, `--apply`:** a person reads it, edits one scenario, ticks Approve.
4. **`ac-apply` dry run, then `--apply` on that one story in a test project or a test story:** check the description in Jira (original text intact, heading and scenarios appended) and that running it again changes nothing.
5. Only then run a few stories, then the weekly card.

## Not covered
- Whether the criteria are right for the business. A person must read them.
- Stories whose description is in a Jira field other than the description, or an edit made in Jira while the page waits. The second case is skipped by the fingerprint check.
- Real Approve, Edit and Reject buttons in Teams. A webhook is one-way. An approval flow outside this repo could replace step 6 later.
