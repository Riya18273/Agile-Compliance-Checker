---
name: release-documentation-compliance
description: After a Jira release is marked released, check that the 10 required release documents exist in the Confluence document index, remind the Scrum Master weekly for 15 days, then produce an Excel of missing documents for the Compliance Officer and Development Lead. Use for the daily/weekly release-documentation check, or when asked "are the release documents complete for version X?".
---

# Release Documentation Compliance

A release is not finished until its documents are in Confluence. This skill finds released versions with missing documents and escalates on a fixed timeline.

## Inputs
- Team (selects `rules/<team>.yaml`) and the Jira project key.
- From the rules file, `release_documents:` the required list (name, type page or folder, group), the reminder days (7 and 14), the escalation day (15), the minimum content settings, and the recipients for the Scrum Master, Compliance Officer and Development Lead.
- Where the index lives in Confluence: the space and the title of each release's index page (for example `Release {version}`), set in the rules file. If it is not configured, ask; do not guess.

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
2. **Find the index page** for that release in Confluence and list everything under it, pages and folders.
3. **Match each required document** by title: ignore case, extra spaces and dash style. A document counts as **present** only if:
   - a page of that title exists and has real content (more than `min_page_chars`, so an empty template does not pass), or
   - a folder of that title exists and has at least one item inside.
   Otherwise it is `missing`, or `empty` if the page or folder exists but has no content. Record the page id, URL, version and last-modified date as evidence.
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
