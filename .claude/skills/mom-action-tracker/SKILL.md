---
name: mom-action-tracker
description: Read the Action items in the team's Confluence minutes of meeting (refinement, show and tell, retro) and post the open ones once a week to the Weekly channel as a reminder table, with the owner and the due date when the notes mention them. Use for the weekly reminder, or when asked "what actions from our meetings are still open?".
---

# MOM Action Tracker

Meeting actions get lost between meetings. This skill reads the "Action items" section of each meeting page and reminds the team every week of what is still open.

## How to run it
```
python -m agent.cli run --team <team> --board <id> --project <KEY> --jobs mom_action_tracker [--preview] [--apply]
```
Code: `agent/mom_tracker.py` (reading the pages, owners, due dates, rows) and `mom_items` in `agent/runner.py` (builds the message). Dry run by default. `--preview` ignores the lookback and shows the newest two pages of each category, so a quiet team still gets something to look at. The channel and the weekly spacing come from `schedule.jobs.mom_action_tracker` (Weekly channel, every 7 days). Nothing is posted when no item is open.

## Inputs
- Team (selects `rules/<team>.yaml`).
- Rules, block `mom_tracker:` `root_id` and `root_type` (the Confluence "Minutes of Meeting" page or folder), `categories` (a sub-folder belongs to a category when its title contains one of the words, for example Grooming for Refinement), `lookback_days` (90), `max_rows_per_category` (8).
- Environment: the Confluence read variables. Reads only.

## Where the notes are
The root holds one sub-folder per meeting type, and each folder holds one page per meeting from the Confluence meeting-notes template (Date, Participants, Goals, Discussion topics, **Action items**, Decisions). For the Digital Banking team:
| Category | Folder |
|---|---|
| Refinement | Grooming |
| Show and Tell | Show N Tell - Sprint Review |
| Retro | Sprint Retrospective |

## Steps
1. **List the pages** under the root (code, read-only). Pages whose title starts with a date older than the lookback are not opened.
2. **Read the Action items section** of each page, up to the next heading:
   - A Confluence task (a tick box): open until it is ticked. A ticked task is never listed.
   - A plain bullet: it has no tick box, so it stays listed while the meeting is recent (lookback). Empty bullets are skipped.
3. **Find the owner**, in this order: a person mentioned in the item (the @mention), otherwise a person on the meeting page whose first name appears in the item ("Ronak to confirm"). A first name shared by two people on the page is skipped, because it cannot tell which one is meant. Otherwise the owner is **Not mentioned**. The display name is cleaned (no employee number, no "(Unlicensed)").
4. **Find the due date**: the date set on the task or written as a date in the item. Otherwise **Not mentioned**. A due date in the past on an open item is marked overdue. Nothing is guessed from words such as "next week".
5. **Build the message:** a summary row per meeting type (open, overdue) and one table per type with Action, Meeting (a link to the page), Owner and Due. Overdue items first, then the nearest due date, then the newest meeting.
6. **Post once a week** to the Weekly channel with a button to the minutes of meeting. Nothing is written to Confluence or Jira.

## Rules
- Reading Confluence is read-only. The Teams post is the only outbound action and follows the channel ladder and the dry-run rule.
- The reading is code. The LLM is not used.
- Owners and due dates are shown as the notes give them. The tracker lists who an item was given to. It never counts, scores or ranks people, and it shows no totals per person.
- Say "Not mentioned" instead of guessing an owner or a date.

## Known limits
- A plain bullet cannot be marked done, so it drops off only when the meeting is older than the lookback. Teams that want real tracking should write actions as Confluence tasks (type `[]` in the notes).
- A name written in an item is matched only against the people on the same page, so an action naming someone who did not attend shows "Not mentioned" for the owner (the text still shows the name).
- Items are read from the Action items section only. Actions written under Decisions or Discussion topics are not read.
- The newest meeting pages in the Digital Banking folders are from November 2025, so a real run lists nothing until a new meeting page is added.
