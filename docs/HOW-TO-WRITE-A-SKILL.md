# How to write a skill (worked example: release documentation compliance)

A skill is a folder with one file, `SKILL.md`, that tells Claude how to do one kind of job the same way every time. This guide uses [release-documentation-compliance](../.claude/skills/release-documentation-compliance/SKILL.md) as the example. Read that file next to this one.

## 1. The shape of a skill
```
.claude/skills/<skill-name>/SKILL.md
```
`SKILL.md` has two parts:
1. **Frontmatter** (between `---` lines): `name` (same as the folder, lowercase with hyphens) and `description`.
2. **Body**: the instructions, in Markdown.

## 2. Write the description first. It is the trigger
Claude reads only the `name` and `description` of every skill to decide which one to open. So the description must say **what it does** and **when to use it**, in the words people actually use.

Weak: `Checks release documents.`

Strong (ours): `After a Jira release is marked released, check that the 10 required release documents exist in the Confluence document index, remind the Scrum Master weekly for 15 days, then produce an Excel of missing documents for the Compliance Officer and Development Lead. Use for the daily/weekly release-documentation check, or when asked "are the release documents complete for version X?".`

Test: would someone typing "are the release docs complete?" match it? If not, add their words.

## 3. Turn your requirement into steps
Start from your sentence and split it into **inputs, steps, decisions, outputs**:

| Your requirement | Where it goes in the skill |
|---|---|
| "check from the Jira version / release page" | Step 1: which data to read, which filter (released, not archived, date window) |
| "the following documents must be present" | The checklist table. Keep it as data (a list in the rules file), so adding a document never needs a code change |
| "check the document index in Confluence" | Steps 2 and 3: where to look and exactly what counts as present |
| "notify the Scrum Master weekly till 15 days" | Step 4 timeline table: day 7 and day 14 |
| "then generate the Excel and send it to compliance and development lead" | Steps 4, 6 and 7: day 15 action, Excel layout, recipients |

## 4. Make every decision exact
Words like "present", "weekly" and "until" are where skills go wrong. Replace each with a rule a program could check:
- **Present** means a page with more than N characters, or a folder with at least one item. Not just "a page with that title".
- **Weekly for 15 days** means reminders at day 7 and day 14, each sent once. Day 15 escalates.
- **Day 0** is the Jira release date. Say so, because Jira does not store the exact time a version was marked released.

Put the numbers (7, 14, 15, 200, 60) in the rules file, not in the prose, so a team can change them.

## 5. Decide what is code and what is the LLM
- **Code:** matching titles, counting days, choosing the action from the timeline, not sending twice, building the Excel. These must give the same answer every run.
- **LLM:** phrasing the reminder text and summarising.
The skill says this in "Rules" so Claude does not decide compliance by judgment.

## 6. Add safety lines
Every skill that sends something needs these:
- Reading is read-only. Sending is the only outbound action.
- **Dry run first.** Show the message, the recipients and the file, and send only after approval.
- **Never send twice.** Record what was sent and when.
- **Say what is unknown.** If the index page cannot be found, report that. Do not report every document as missing.
- Names of releases and documents only, not people.

## 7. Define the output
Give the exact layout so results are comparable between runs. Ours: the reminder message contents, and the Excel with three sheets (`Summary`, `Missing documents`, `All documents`) and their columns.

## 8. Test it before trusting it
1. **Read it as a stranger.** Could someone with no context follow the steps and get the same result?
2. **Try three cases:** all documents present, some missing at day 8, some missing at day 16. Check the action in each case against your timeline table.
3. **Dry run on a real release** and have the Scrum Master confirm that the "missing" list is right before any message is sent.
4. If the skill is backed by code (this one will be), write unit tests for the timeline and the matching first, as in `tests/test_releases.py`.

## 9. Common mistakes
| Mistake | Fix |
|---|---|
| Vague description | Add the trigger words people use |
| Thresholds written in prose only | Move them to the rules file |
| "Notify" with no channel, recipient or dedupe | Name the recipients' source, add the dry run, record sent dates |
| One skill for two jobs | Split: ours is separate from `release-overdue-watch` (before the release date) |
| Skill claims things it cannot check | State what is not covered (for example, the content quality of the documents) |

## 10. Checklist
- [ ] Folder name equals `name`, description says what and when
- [ ] Inputs and where each value comes from
- [ ] Numbered steps, each with a clear output
- [ ] Every threshold named and kept as data
- [ ] Code vs LLM split written down
- [ ] Dry run, approval and no-duplicate rules
- [ ] Output layout defined
- [ ] Three test cases tried
