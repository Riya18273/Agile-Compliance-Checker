---
name: mom-action-tracker
description: Read the team's Confluence minutes of meeting (refinement, show and tell, retro). Post the open action items once a week to the Weekly channel with the owner and due date when the notes mention them, and post a daily 'Retro is pending' reminder to the Daily channel when a completed sprint has no retro page within 8 days (it can be dismissed). Use for the weekly reminder, or when asked "what actions are still open?" or "was the retro held?".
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

## Retro is pending (the second job)
A retro that is never held is the same kind of gap, so the same minutes are used to check it.
```
python -m agent.cli run --team <team> --board <id> --project <KEY> --jobs retro_pending [--preview] [--apply]
```
Code: `retro_items` in `agent/runner.py`, `agent/dismiss.py`. Rules: `retro.evidence_required` (switches it on), `retro.overdue_days_after_sprint_end` (8) and `retro.search_from_days_before_end` (3), plus the `mom_tracker` block for where the minutes are.
1. **Find the sprint** completed within the last 8 days (Jira, read-only).
2. **Look for its retro** in the Retro folder of the minutes: a page whose meeting date is from 3 days before the sprint's end to 8 days after its completion. The meeting date is the date at the start of the title, else the date in the notes, else the last edit. The folder's landing page (the one with an "Add Retrospective" button) is not a retro.
3. **No retro found:** post "Retro is pending" to the Daily channel, once on each working day until the deadline. The card is a table only: sprint (with its id), completion date, the date the retro is due by and the status, the last two highlighted in red. The dates searched and the newest retro page found go to the run report, not the card.
4. **A retro page appears:** the reminder stops by itself.
5. **Dismiss it** when the retro was held in another way (or is not needed). A Teams webhook is one-way and cannot carry a button that talks back, so a dismissal is a command. The number in the Sprint cell (`id 5`) is the sprint id, and the run report prints the full command:
```
python -m agent.cli dismiss --team <team> --key retro_pending:<sprint id> --reason "<why>"
python -m agent.cli dismiss --team <team> --list
python -m agent.cli dismiss --team <team> --key retro_pending:<sprint id> --undo
```
A dismissal is a local record (`runs/dismissed.json`) and an audit entry. Nothing is sent, and nothing is written to Jira or Confluence. A preview still shows a dismissed reminder.
6. If the minutes cannot be read, that is reported as a problem and no reminder is sent: an unreadable folder is never reported as "no retro".

## Known limits
- A plain bullet cannot be marked done, so it drops off only when the meeting is older than the lookback. Teams that want real tracking should write actions as Confluence tasks (type `[]` in the notes).
- A name written in an item is matched only against the people on the same page, so an action naming someone who did not attend shows "Not mentioned" for the owner (the text still shows the name).
- Items are read from the Action items section only. Actions written under Decisions or Discussion topics are not read.
- The newest meeting pages in the Digital Banking folders are from November 2025, so the weekly reminder lists nothing until a new meeting page is added.
- A retro is found only if its page sits in the Retro folder. A retro written elsewhere shows as pending until the reminder is dismissed.
- The dismiss command runs on the computer that runs the scheduled task, because the record is kept there.
