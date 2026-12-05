---
name: release-documentation-compliance
description: After a Jira release is marked released, check that the 10 required release documents exist in the Confluence document index, remind the Scrum Master weekly for 15 days, then produce an Excel of missing documents for the Compliance Officer and Development Lead. Use for the daily/weekly release-documentation check, or when asked "are the release documents complete for version X?".
---

# Release Documentation Compliance

A release is not finished until its documents are in Confluence. This skill finds released versions with missing documents and escalates on a fixed timeline.

## How to run it
```
python -m agent.cli docs --team <team> --project <KEY> [--send]
```
Code: `agent/release_docs.py` (matching, timeline, state, messages, Excel) and `confluence.descendants` (the listing). Dry run by default: it prints each message and writes the Excel to `reports/`. `--send` posts the text messages to the webhook (`RELEASE_NOTIFY_WEBHOOK_URL`) and records them in `runs/release_doc_notifications.json`, so nothing goes out twice. The webhook cannot carry the Excel, so attach it when forwarding. Behaviour on first runs: a release already past day 15 gets the Excel once and no reminders; a first run after day 7 sends one reminder, not two. Tested with mocked data only: run `python -m agent.doctor` and one dry run before trusting it.

## Inputs
- Team (selects `rules/<team>.yaml`) and the Jira project key.
- From the rules file, `release_documents:` the required list (name, type page or folder, group), the reminder days (7 and 14), the escalation day (15), the minimum content settings, and the recipients for the Scrum Master, Compliance Officer and Development Lead.
- Where the index lives in Confluence: the space key (`index_space`) and the id of the folder that holds the 10 required items (`index_root_id`), set in the rules file. For the pilot project this is the document-index space and the folder that holds the 10 items; the ids live in the team rules file. If it is not configured, ask; do not guess.
- Which Jira versions need documents (`release_name_pattern`, a regex on the version name). Base releases such as `1.2.0` have documents; patch versions such as `1.2.0-Patch2` appear not to (their QA sign-offs live in another space). Confirm with the team.

## Required documents (the checklist is data, not code)
| Group | Document | Type |
|---|---|---|
| Architecture and design | Network Architecture | page |
| Architecture and design | Functional Architecture | page |
| Architecture and design | High Level Design Document | folder |
| Architecture and design | Low Level Design Documents | folder |
| Requirements | Epic List | page |
| Requirements | User Story List | page |
| Quality and release | QA - App Security Reports | page |
| Quality and release | Release Notes | page |
| Quality and release | User Manual | page |
| Quality and release | Knowledge Base | page |

## Steps
1. **Find releases to check (Jira, read-only).** Versions with `released = true`, not archived, whose release date is within the last 60 days (rules: `lookback_days`). Day 0 is the release date.
2. **List the index** (Confluence, read-only): all descendants of the index root folder, depth 3 or more, pages and folders. Use the descendants call, which was verified to list folders and their child pages. Do not use the `childTypes` field of search results: it is empty even for pages that have children.
3. **Match each required document for the release.** The 10 required items sit once under the index root; each release adds its own child pages named `<version> - <document>` (for example `1.2.0 - Network Architecture` under `Network Architecture`). So for release `V`, a required document is **present** when the required item exists under the root and has a descendant whose title starts with `V - ` (ignore case, extra spaces and dash style, because titles vary: `1.1.0- SAST`, `Functional Release Note` vs `Release Notes`). Details by type:
   - Pages with per-release children (Network Architecture, Functional Architecture, Epic List, User Story List, Release Notes, User Manual, Low Level Design Documents): a child titled `V - ...` with more than `min_page_chars` of content.
   - Folders (High Level Design Document, Low Level Design Documents): a child folder or page titled `V - ...`, with at least one item inside a child folder.
   - QA - App Security Reports: a child page `Release V (App Sec - Non Compliance Report)` or titled `V - ...`.
   - Knowledge Base is not versioned (its children are AdminPanel and Fundamentals And Setup): present when the page exists and has children or content. Confirm this rule with the team.
   Otherwise it is `missing`, or `empty` if the item exists but has no content. Record the page ids, titles and last-modified dates as evidence.
4. **Decide the action from the days since release (code, not the LLM):**
   | Days since release | Documents missing | Action |
   |---|---|---|
   | 0 to 6 | any | Nothing yet (grace period) |
   | 7 and 14 | any | Reminder to the Scrum Master (once per mark, never twice) |
   | 15 or more | any | Generate the Excel and send the status to the Compliance Officer and Development Lead (once) |
   | any | none | Mark the release compliant; stop all notifications |
5. **Draft the reminder** (Scrum Master): release name, days since release, the list of missing documents grouped as in the table, and the index page link.
6. **Build the Excel** (use the `xlsx` skill / openpyxl) with three sheets: `Summary` (release, date, days since release, documents present/total), `Missing documents` (release, group, document, type, status, days since release, index page link), `All documents` (all 10 with status and evidence).
7. **Dry run first.** Show the message, the recipients and the Excel path. Send only after the user approves.
8. **Record state and audit:** which release got which reminder and when (so nothing is sent twice), and one audit JSON per run with the findings.

## Rules
- Reading Jira and Confluence is read-only. Sending a message or an Excel is the only outbound action and needs approval.
- The check and the timeline are code. The LLM only phrases the message text.
- Name releases and documents, never people. Recipients come from the rules file.
- If the index page cannot be found, report that as a finding. Do not report all 10 documents as missing.
- A waiver in the team rules (rule `release_documents_missing`, issue `PROJECT:Version name`, with a reason and an end date) stops notifications for that release.
- State the clock start (the Jira release date) in every message, so the recipients can check the timeline.
