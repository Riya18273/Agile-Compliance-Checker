# High-Level Design: Agile Compliance Assistant

Version 0.3 (draft) | 2026-12-03 | Status: for review. Section 23 records what is built and what is not.

## 1. Purpose
An AI agent that takes a Functional Requirement Specification (FRS) from Confluence space **TPE**, verifies it, and produces a ranked, estimated, INVEST-compliant user-story backlog with Scrum Master sprint advice. It automates backlog-refinement work for the Product Owner and gives the Scrum Master a planning draft. **It advises. People approve and decide.**

## 2. Goals and non-goals
**Goals**
- Verify FRS template and content before any story is written, and stop on gaps.
- Produce INVEST stories with persona and Given/When/Then acceptance criteria, each traceable to an FRS reference.
- Rank by value and dependency (no cycles), and estimate on the Fibonacci scale.
- Split stories above 5 points: vertical slices first, horizontal work as tasks.
- Give the Scrum Master a Definition-of-Ready check, a sprint suggestion, risks and a refinement agenda.

**Non-goals (v1)**
- Writing to Jira (export to Markdown/JSON only; Jira publish is a phase-2 node behind the approval gate).
- Final estimates or commitments. Estimates are suggestions.
- Editing the FRS in Confluence (read-only).

## 3. System context
```mermaid
flowchart LR
    PO[Product Owner / Scrum Master] -->|FRS title or page ID, velocity| Agent
    Agent[Scrum Coach agents<br/>FRS graph + compliance checks] -->|read-only REST| Conf[(Confluence<br/>space TPE)]
    Agent -->|read-only REST, compliance agents| Jira[(Jira)]
    Agent -->|structured-output calls, model tiers| LLM[Claude API]
    Agent -->|approval request| PO
    PO -->|approve / reject + feedback| Agent
    Agent -->|backlog, reports, audit JSON| Files[(Output folders)]
    Files -.->|phase 2: write-back after approval| Jira
```

## 4. Component graph
```mermaid
flowchart TD
    S([START]) --> A[fetch_frs]
    A --> B[validate_template]
    B -->|fail| G[gap_report] --> E1([END])
    B -->|pass| C[draft_stories]
    C --> D[write_stories]
    D --> I[invest_check]
    I -->|issues and loops < 2| D
    I -->|pass or loop limit| R[rank_and_deps]
    R --> ES[estimate]
    ES -->|any story > 5 and loops < 2| SP[split_large]
    SP --> R
    ES -->|all <= 5 or loop limit| SM[scrum_master]
    SM --> H{{human_approval<br/>interrupt}}
    H -->|approved| X[export] --> E2([END])
    H -->|rejected| E3([END])
```

## 5. Components
| Node | Responsibility | Type |
|---|---|---|
| fetch_frs | Read page by title or ID via Confluence REST, convert storage HTML to text with headings and tables | Tool (no LLM) |
| validate_template | Check required sections and requirement quality; verdict pass/fail | LLM, structured output |
| gap_report | Render missing sections, issues and clarifying questions; terminates the run | Deterministic |
| draft_stories | Candidate story list (ID, title, persona, FRS ref) | LLM |
| write_stories | As-a/I-want/so-that, Given/When/Then, NFRs, open questions; applies INVEST feedback | LLM |
| invest_check | Per-story INVEST review; loops back to write_stories (max 2) | LLM |
| rank_and_deps | LLM scores value and proposes dependencies; **code** does topological sort with value tie-break and flags cycles | LLM + deterministic |
| estimate | Suggested points, snapped to 1, 2, 3, 5, 8, 13 with rationale | LLM + deterministic snap |
| split_large | Vertical slices for stories > 5, horizontal work as tasks; repoints dependencies on the parent to its children; loops to rank (max 2) | LLM + deterministic |
| scrum_master | Definition-of-Ready check and sprint fill (code); risks, spikes, refinement agenda (LLM) | Hybrid |
| human_approval | LangGraph `interrupt()`; resumes with approve/reject and feedback | Human gate |
| export | Write `backlog_<pageId>.md` and `.json` | Deterministic |

**Design principle:** the LLM does judgment work (language, analysis). Anything with a hard rule (Fibonacci scale, dependency order, cycle detection, sprint capacity, DoR) is plain code, so it is repeatable and testable.

## 6. State (shared, checkpointed)
`AgentState` carries inputs (space, title or page ID, velocity), `frs_text` and `frs_source` (ID, title, version), `template_report`, `stories` (list of `Story`), loop counters, `sprint_plan`, `sm_report`, and approval fields. Each `Story` holds persona, want/benefit, acceptance criteria, NFRs, open questions, FRS ref, `depends_on`, value score, rank, points and rationale, `parent_id`, tasks, INVEST issues, DoR result and sprint.

## 7. Control flow and guardrails
- **Gate 1 (after validation):** fail stops the run with a gap report and questions. No stories are invented from an incomplete FRS.
- **INVEST loop:** at most 2 rewrite passes, then remaining issues stay flagged on the story.
- **Split loop:** at most 2 passes. Anything still above 5 is flagged "needs spike or PO decision" in the Definition-of-Ready check.
- **Gate 2 (human approval):** nothing is exported or published until a person approves. The checkpointer lets the run pause and resume.
- **Traceability:** every story carries an FRS reference, and the `fetch_frs` output records the page version used.

## 8. Scrum Master capabilities
1. **Definition of Ready** per story: persona, at least 2 criteria, FRS link, estimate <= 5, no open questions, no dependency cycle.
2. **Sprint suggestion:** fill in rank order against velocity (default 30) with a 15% buffer; dependencies never land after their dependents.
3. **Risks and impediments, spikes, refinement agenda:** written by the LLM from the structured backlog, citing story IDs.

## 9. Technology
| Concern | Choice |
|---|---|
| Orchestration | LangGraph (StateGraph, conditional edges, `interrupt`, `MemorySaver`) |
| LLM | Claude via `langchain-anthropic`, model chosen by tier through `agent/models.py` (`AGENT_MODEL_SMALL`, `AGENT_MODEL_MID`, `AGENT_MODEL_STRONG`), temperature 0, Pydantic structured output |
| Confluence | Cloud REST API v1 (`/rest/api/content`), read-only |
| Runtime | Python 3.12, CLI (`run.py`) |
| Output | Markdown + JSON |

## 10. Security and privacy
- Credentials only through environment variables: `CONFLUENCE_BASE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN`, `ANTHROPIC_API_KEY`. None in code or output.
- Use a **read-only** Confluence token scoped to space TPE.
- FRS text is sent to the Claude API. Confirm this is permitted for the document's classification before use.
- FRS content is treated as data: the prompts ask only for analysis, so instructions embedded in a page are not acted on.
- Output folder may hold business requirements. Keep it access-controlled.

## 11. Non-functional considerations
| Area | Approach |
|---|---|
| Reliability | Jira and Confluence calls share one retry helper (3 attempts on 429, 5xx, connection errors and timeouts; Retry-After honoured; 4xx fail at once); model router retries once on the next smaller tier; loop caps prevent runaway runs |
| Cost | About 6 to 12 LLM calls per run, more with splits. Incremental scoring and estimating (only new stories) avoids repeat calls |
| Large FRS | v1 sends the full text. For very large pages, chunk by section (phase 2) |
| Auditability | Checkpointer state and JSON output give a full record per run |
| Testability | Deterministic nodes unit-tested directly. LLM nodes tested with recorded fixtures |

## 12. Risks and open questions
| Risk / question | Mitigation or owner |
|---|---|
| FRS template is not standardised | Confirm the real TPE template; adjust `REQUIRED_SECTIONS` |
| LLM misses or invents requirements | FRS-reference rule, human approval, coverage check (phase 2) |
| Estimates are only a proposal | Labelled "suggested"; team confirms in planning |
| Split threshold of 5 | Confirm with the team (many use 8) |
| Team velocity unknown | CLI parameter; default is a placeholder |
| Jira publish scope (project, issue types, fields) | Decide before phase 2 |

## 13. Roadmap
1. **v0.1:** this design, CLI, Markdown/JSON export (code drafted, not yet run end-to-end).
2. **v0.2:** retries, coverage check (every FRS requirement maps to a story), unit tests.
3. **v0.3:** Jira publisher node after approval, Excel export.
4. **v0.4:** chunking for large FRS, persistent checkpointer (SQLite), simple UI.

# Part 2: Multi-agent, multi-model system

## 14. Scope extension
Part 1 designs one agent (FRS-to-Stories). Part 2 extends it into a **team of specialist agents for an Agile Coach**, coordinated by a supervisor, using Jira for ticketing and Confluence for documents. Each agent has its own skill file under `.claude/skills/<name>/SKILL.md` and its own LangGraph graph. All agents are read-only by default.

## 15. Multi-agent architecture
```mermaid
flowchart TD
    U[Coach / PO / Scrum Master] --> SUP[Supervisor: route, schedule, sequence]
    SUP --> A1[FRS-to-Stories]
    SUP --> A2[Sprint Planning Compliance]
    SUP --> A3[Daily Scrum Health]
    SUP --> A4[Refinement Auditor]
    SUP --> A5[Review / Retro Checker]
    SUP --> A6[Sprint Metrics]
    A2 & A3 & A4 & A5 & A6 --> A7[Coaching Report]
    A1 & A2 & A3 & A4 & A5 & A6 & A7 --> SH[Shared services: Jira client, Confluence client, rules store, model router, run history and audit log]
    SH --> J[(Jira)]
    SH --> C[(Confluence)]
    SH --> M[(LLM tiers)]
```

## 16. Agent catalogue
| Agent | Trigger | Main inputs | Core checks | Output | Model tier |
|---|---|---|---|---|---|
| FRS-to-Stories | On request | Confluence FRS page | Template, INVEST, rank, estimate, split, DoR | Backlog Markdown/JSON | Mid, small for formatting |
| Sprint Planning Compliance | Around planning | Jira sprint, team rules | DoR, capacity vs velocity, sprint goal, dependencies | Compliance table with evidence | Small (code for checks) |
| Daily Scrum Health | Weekday morning | Active sprint | Stale, blocked, WIP, unassigned, burn-down risk | Top-10 list with stand-up questions | Small |
| Refinement Auditor | Before refinement | Top of backlog | Readiness score, INVEST, estimates, dependencies | Not-ready list and agenda | Mid |
| Review / Retro Checker | After ceremony | Meeting record or notes, Jira | Format, time-box, action ownership, last-retro closure | Compliance table and action tracker | Mid |
| Sprint Metrics | Sprint end | Jira or ETL tables | Velocity, scope change, carry-over, cycle time | Scorecard and narrative | Code, small |
| Release Overdue Watch | Weekday morning | Jira project versions | Release date passed and not marked released | Reminder to the Scrum Master (dry run unless approved), report, audit | Code only |
| Release Documentation Compliance | After a release is marked released | Jira versions, Confluence document index | The 10 required documents present (pages with content, folders not empty); timeline: Scrum Master reminders at day 7 and 14, Excel to Compliance Officer and Development Lead from day 15 | Reminder text, Excel (Summary, Missing documents, All documents) | Code for checks, small for wording |
| Quarterly Release Planner | When a batch of stories is created, or at the start of a quarter | Jira stories (ready, ranked, estimated), velocity history, team rules | Quarter window, 14-day sprints (6 per quarter plus 6 to 8 spare days kept for hardening), capacity = velocity x sprints x 85%, scope in rank and dependency order with dependency closure, slice check, feature coverage (complete / working increment / incomplete) and testability checks, PO approval before sprint planning | Release plan table (start, end, estimated points, scope) sent to the PO in Teams, then a sprint plan table | Code for all planning, small for wording |
| Coaching Report | Sprint end / monthly | Stored results of the others | Maturity score, trends, recurring violations | Report and up to 3 coaching actions per team | Mid |
| Supervisor | Every request, schedules | User request | Routing and ordering | Dispatch and run history | Small |

Individual skill definitions (under `.claude/skills/`): `frs-to-stories`, `sprint-planning-compliance`, `daily-scrum-health`, `refinement-auditor`, `review-retro-checker`, `sprint-metrics`, `coaching-report`, `scrum-coach-supervisor`.

## 17. Multi-model strategy
| Tier | Used for | Example model | Share of calls |
|---|---|---|---|
| Small / fast | Routing, phrasing findings, formatting | `claude-haiku-5-5` | Most |
| Mid | Writing stories, INVEST and acceptance-criteria review, transcript analysis, coaching synthesis | `claude-sonnet-5-5` | Some |
| Strongest (optional) | Ambiguous FRS, cross-team risk analysis | `claude-opus-5-5` | Rare |

- A **model router** in the shared layer maps each node to a tier through config (`AGENT_MODEL_SMALL`, `AGENT_MODEL_MID`, `AGENT_MODEL_STRONG`), so models can change without code changes.
- **Rule of thumb:** if a check can be written as code, it is code. The model explains and recommends.
- **Where models run** is a data-classification decision: Anthropic API, the company's cloud provider, or a local model for sensitive data. Decide before any production data is sent.
- **Fallback:** if a tier is unavailable, the router retries, then falls back one tier and logs it.

## 18. Shared services
| Service | Responsibility |
|---|---|
| Jira client | Read sprints, issues, changelog and links with pagination and retry. Write calls are disabled unless approval is given |
| Confluence client | Read pages (already built), write report pages after approval |
| Rules store | `rules/<team>.yaml`: the team's agreed ceremony rules, waivers and thresholds |
| Model router | Tier to model mapping, retries, fallback, token and cost logging |
| Run history and audit log | Every run: inputs, rules version, evidence, outputs, approver. Source for the Coaching Report |
| Scheduler | Daily and sprint-end triggers (cron / Power Automate) |

## 19. Design rules for compliance agents
1. **Rules as data.** A violation is a deviation from the team's own agreed rule.
2. **Evidence for every finding:** issue key, field, meeting timestamp or page version. No evidence, no finding.
3. **Waivers are first-class:** accepted deviations show as "waived" with a reason.
4. **Team-level only.** No individual scoring, ranking or talk-time analysis.
5. **Advisory.** Agents recommend. The coach decides, and nothing writes to Jira or Confluence without approval.
6. **Transcript privacy gate:** analysis of meeting transcripts needs the team's agreement and an approved model route.

## 20. Differentiators to build in
- Evidence-linked findings and a maturity score with a visible formula.
- Closed-loop action tracking: coaching and retro actions checked again next sprint, with a before/after measure.
- Coverage check for FRS-to-Stories: every FRS requirement maps to a story and back.
- Audit log, approval gates and confidence flags ("unsure, please confirm").
- Feedback capture: accept, edit or reject on each suggestion, used to tune rules and prompts.
- Evaluation suite: real FRS and sprint samples with expected results, run before each release.

## 21. Minimum viable version for the first internal release
**Realistic scope for about one week of focused work** (the full system is estimated at 3 to 4 months):

| In scope | Out of scope for now |
|---|---|
| FRS-to-Stories run end to end on one real TPE page | Review / Retro Checker (privacy decision pending) |
| Sprint Planning Compliance for one pilot team (read-only) | Coaching Report automation (do it manually from the two outputs) |
| Daily Scrum Health for the same team | Jira / Confluence write-back |
| Rules file for the pilot team | Teams / Slack delivery, dashboard |
| CLI plus Markdown reports, audit log as JSON files | Automatic scheduling (run by hand or a simple cron) |
| Supervisor reduced to a simple router in the CLI | Evaluation suite, feedback learning |

**Prerequisites that decide whether this is possible (each needs a named owner):**
1. Read-only Jira API token and Confluence token for the pilot project and space TPE.
2. An approved model route and an Anthropic API key (or equivalent) permitted for this data classification.
3. One pilot team and their written ceremony rules (even a short draft), plus one real sample FRS.
4. A machine or server to run Python 3.12 with the dependencies installed.
5. Someone on the pilot team who will review the first outputs and say what is wrong.

**Work still to do for the MVP:** see section 23. The Jira client, rules loader, model router, rule checks, audit log and unit tests now exist. What remains is running everything against real systems and reviewing the first outputs with the pilot team.

**Risks to the one-week target:** token and security approvals, an FRS that does not match the assumed template, and the pilot team's rules not being agreed. If any prerequisite is missing by mid-week, cut Daily Scrum Health first.

## 22. Updated roadmap
| Release | Content | Rough effort |
|---|---|---|
| MVP | Section 21 scope | About 1 week with prerequisites in place |
| R1 | Refinement Auditor, Sprint Metrics, retries, tests, audit log | 2 to 3 weeks |
| R2 | Review / Retro Checker (after privacy sign-off), Coaching Report, approval-gated write-back | 3 to 4 weeks |
| R3 | Supervisor with scheduling, Teams/Slack, dashboard, feedback loop, evaluation suite | 3 to 4 weeks |
| Pilot and hardening | 1 to 2 teams, tuning rules, security review | 2 to 3 weeks |

## 23. Implementation status and known gaps
Status as of 2026-12-03. "Tested" means unit tests with no network. Nothing has run against real Jira, Confluence or the Claude API yet.

| Component | Code | Status |
|---|---|---|
| FRS-to-Stories graph | `agent/state.py`, `nodes.py`, `graph.py`, `run.py` | Built. Deterministic parts tested (ranking, cycle flag, Fibonacci snap, sprint fill). LLM nodes untested |
| Confluence reader | `agent/confluence.py` | Built. Retries on 429, 5xx and connection errors with backoff (tested with mocks). Not run against a real site |
| Model router | `agent/models.py` | Built. Tiers small / mid / strong, one-step fallback. FRS nodes use the mid tier |
| Rules store | `agent/rules.py`, `rules/team-rules.example.yaml` | Built and tested. Defaults merged with a team file, waivers with expiry, rules hash recorded per run |
| Jira client | `agent/jira.py` | Built, read-only, pagination, shared retry (also covers connection errors; tested with mocks). Untested against a real site |
| Sprint Planning Compliance | `agent/checks.py`, `cli.py planning` | Built and tested (mocks). Optional LLM summary with `--explain`. Definition of Ready now also supports `assignee_present`, `fix_version_present`, `component_present`, `required_subtasks` (SDT, TCC, TCE) and `no_time_logged_before_sprint_tagging`; unknown rule names are rejected at load time |
| Daily Scrum Health | `agent/checks.py`, `cli.py daily` | Built and tested |
| Audit log | `agent/audit.py` | Built. One JSON file per run in `runs/` |
| Connection check | `agent/doctor.py` | Built. Checks credentials, board, custom field ids, sample issues |
| Supervisor | `cli.py route` | Simple keyword router only. Fixed 2026-12-03 so "backlog" and "refinement" are matched before "ready" |
| Release Overdue Watch | `agent/checks.py check_releases`, `agent/notify.py`, `cli.py releases`, `agent/jira.py versions` | Built and tested with mocks (23 tests). Dry run by default; `--send` posts to a webhook and records the sent date so a release is not notified twice within `remind_every_days`. The only outbound action in the project |
| Release Documentation Compliance | `.claude/skills/release-documentation-compliance/SKILL.md`, `release_documents` in `agent/rules.py` | Built 2026-12-05: `agent/release_docs.py` and `python -m agent.cli docs` (dry run unless `--send`). Required-document list, timeline (day 7, 14, 15) and recipients are rules data. Mocked tests only; the Confluence v2 descendants call was verified through a connector, not through this client. The Excel is written to `reports/`; the webhook sends text only (see open question 8) |
| Quarterly Release Planner | `.claude/skills/quarterly-release-planner/SKILL.md`, `release_planning` and `sprint_length_days: 14` in `agent/rules.py` | Planning core built and tested (`agent/release_plan.py`, 17 tests): quarter dates, 14-day sprints (Q1 2027: 6 sprints, 6 spare days for hardening), capacity with buffer and enabler share, scope with dependency closure, sprint fill, feature coverage. The Teams card generator (`agent/teams_card.py`, 8 tests) builds an Adaptive Card with three tables (release summary, scope by feature, provisional sprints) plus the PO's decisions, in an information-only variant for a webhook and a variant with Approve and Request changes buttons for a Power Automate approval step; the R2027-Q1 card is 12 KB (limit 28 KB) and renders without errors in the Adaptive Cards library, but has not been tried in your own Teams. Not wired to Jira, Teams or the CLI; sending, PO approval capture and Jira writes are still designed only. Needs the open decisions below |
| Refinement Auditor, Review / Retro Checker, Sprint Metrics, Coaching Report | `.claude/skills/*/SKILL.md` only | Designed, not built. The CLI prints "not built yet" |

**Known gaps and decisions needed**
1. **Resolved 2026-12-03: one source for story rules.** The FRS agent now reads the split threshold and point scale from `rules/<team>.yaml` (`python run.py --team <team>`), falling back to the same defaults the compliance agents use. The rules file and hash used are printed in the exported backlog. Covered by `tests/test_frs_rules.py`. Velocity and the 15% sprint buffer are still run parameters and constants.
2. **Resolved 2026-12-03: FRS agent writes the audit log.** Every end of the graph (template gap report, approved export, rejection with feedback) writes one JSON to `runs/` in the same format as the compliance agents: agent `frs`, team, rules file and hash, FRS page id and version, outcome, and findings (template gaps, or stories that are not ready or still have INVEST issues). A failed audit write is logged and does not lose the export. The path is printed by `run.py`. The CLI still only prints a pointer to `run.py` for FRS requests, and the audit log does not yet record who approved.
3. **Custom field ids are site-specific.** The defaults (`customfield_10016` story points, `customfield_10021` flagged) are guesses. Run `python -m agent.doctor --team <team> --board <id>` and set them in the team rules file before trusting any report.
4. **Resolved 2026-12-03: Confluence reader retries.** Up to 3 attempts on 429, 500, 502, 503, 504 and connection errors or timeouts; waits 1s, 2s (or the server's Retry-After, capped at 30s); 401, 403 and 404 fail at once. The Jira client now uses the same shared helper (`agent/retry.py`), so it also retries connection errors and timeouts and honours Retry-After.
5. **Velocity** is computed from done issues currently in each closed sprint, so issues moved out later are not counted. Reports state this.
6. **Calendar:** weekends are excluded from "working days"; holidays and leave are not modelled.
7. **Dependencies:** `beautifulsoup4`, `pyyaml`, `langgraph` and `langchain-anthropic` must be installed (`pip install -r requirements.txt`).
8. **Open questions for Release Documentation Compliance** (the check is built; these still need a team answer):
   - Where is the document index? One page per release (title pattern, parent space), or one index for all releases?
   - Does a Confluence folder count as present only when it has at least one item inside? Is a page with fewer than 200 characters "empty"?
   - How are the Excel and the messages delivered? A webhook cannot carry an attachment, so the choices are e-mail (SMTP or Microsoft Graph) or uploading the Excel to SharePoint and sending the link.
   - Who are the Scrum Master, Compliance Officer and Development Lead per team or project, and who maintains that list?
   - Decided in code (change if the team disagrees): a release first seen after day 15 gets the Excel once and no reminders; a late first run after day 7 sends one reminder, not two.
   - Day 0: Jira stores only a release date, not the moment a version was marked released. Is the release date acceptable as the start of the 15 days?
   - After day 15: one Excel only, or weekly updates until the documents are complete?
   - Whether Confluence folders are listed by the content API on this site must be tested with the doctor before relying on it.
9. **Findings from reading the pilot Jira and Confluence spaces (read-only, 2026-12-04).**
   - Two Confluence spaces were involved: one holds the document index (about 450 items); the other holds per-patch QA sign-offs, test reports and sizing documents (about 800 items). The Jira project has 38 versions.
   - The 10 required items exist once, under one folder of the document-index space. Each release adds child pages named `<version> - <document>`.
   - **Folders and child pages are listed correctly** by the descendants call (folders list their pages, pages list their children, depth 3 works). The `childTypes` field in search results is empty and must not be used.
   - Jira returns `released`, `archived`, `releaseDate` and an `overdue` flag per version. The overdue check agrees with Jira: **8 unreleased versions were overdue** (five due in April 2026 and three in August 2026). QA sign-offs for the August patches exist, dated 2 September 2026, so they look released but were never marked in Jira.
   - Titles vary between releases (older releases have separate functional and technical release notes, the latest has one page), so matching must use the version prefix, not exact titles.

   Per-release coverage by title (presence of a child page only; content not checked), oldest release first:

   | Document | Release A | Release B | Release C | Release D | Release E (latest) |
   |---|---|---|---|---|---|
   | Network Architecture | yes | yes | yes | yes | yes |
   | Functional Architecture | yes | yes | yes | yes | yes |
   | High Level Design Document (folder) | yes | yes | yes | yes | yes |
   | Low Level Design Documents (folder) | **no** | **no** | yes | yes | yes |
   | Epic List | yes | yes | **no** | **no** | **no** |
   | User Story List | yes | yes | **no** | **no** | **no** |
   | QA - App Security Reports | yes | yes | yes | yes | **no** |
   | Release Notes | yes | yes | yes | yes | yes |
   | User Manual | yes | yes | yes | yes | yes |
   | Knowledge Base | not versioned: the page exists with sub-folders | | | | |

   Consequence: the latest base release (released about seven months before the check) is missing Epic List, User Story List and QA - App Security Reports, long past the 15-day mark. With a 60-day lookback it would be skipped, so a decision is needed on how to treat releases that are already past day 15 when the check first runs.
   Open decisions from this data: whether patch versions need documents (proposed: base releases only), whether Knowledge Base counts per release, and whether QA documents held in the other space count for the QA item.

10. **Definition of Ready additions (2026-12-04).** SDT, TCC and TCE are sub-task issue types in the pilot Jira project (Scrum Development Task, Test Case Creation, Test Case Execution; verified read-only). Run on the shape of five recent real stories, the new rules flagged all five: fix version and component empty on every one, one without an assignee, and none with all three sub-task types (most have only SDT or a generic Sub-task). Decided 2026-12-04: only the SDT, TCC and TCE issue types count; the generic "Sub-task" type does not. Decided 2026-12-04: the rules apply to every story in the sprint being checked, not only to stories entering it. Still open: whether the time rule should use the work date or the entry date (default: work date). The work-log check reads at most 20 work logs per issue and says so when an issue has more. Not run against a live sprint yet.

11. **Quarterly Release Planner: decisions needed before it can be built.**
    - Sprint length: decided 2026-12-04 as 14 calendar days (see item 15); the earlier 15-day figure is superseded.
    - How does the PO approve? A Teams Workflows webhook can post the table but cannot read a reply. Options: an approval step in Power Automate (Approve / Request changes, recorded with who and when), a reply the coach records, or a Jira field. Approval must be recorded; silence is not approval.
    - Release scope: stories grouped by epic with points. Which stories are candidates: all unreleased stories without a fix version, or only those linked to chosen epics or an FRS?
    - Capacity: velocity from the last 3 closed sprints, 15% buffer (same as the FRS agent). No velocity history means the planner asks for a number.
    - Release name pattern (proposed R2027-Q1) and whether the release version is created in Jira (a write, needs its own approval).
    - Who is the PO to notify, and which Teams chat or channel the Workflows webhook posts to.
    - The Teams table needs the same test as the documentation card: it renders in the Adaptive Cards library, but not yet checked in your own Teams.
12. **Release coherence: every release must leave something that works and can be tested (2026-12-04).** The planner checks, in code: (a) dependency closure, so no story enters a release before its blockers are done, released or planned earlier; (b) the slice check, so layer-only stories (front end, back end, web portal) travel with their counterpart; (c) feature coverage per epic (complete, working increment, incomplete), and an incomplete feature is moved out or hidden behind a switch; (d) testability, so every story has acceptance criteria and its TCC and TCE sub-tasks. The first release (MVP) is the smallest end-to-end working flow for the main persona. The checks prove nothing is missing; they cannot prove the feature works, so the PO confirms each slice when approving. To decide: how the PO marks a slice (a Jira label or field), which title or label markers identify layer-only stories (the team already uses markers such as front, backend and web portal), whether an unfinished part may ship behind a feature switch, and which link types count as dependencies ("is blocked by" and epic membership are proposed). The checks depend on epics, links and estimates being filled in, so a story with none of them is reported, not passed.
13. **Suggested defaults for release coherence (2026-12-04), read from the pilot Jira, for the team to confirm.**
    - **Slice marker:** a Jira label `slice-1`, `slice-2` and so on within each epic; `slice-1` is the epic's MVP. A label needs no admin change and is visible on boards. The "Work item split" link type exists on the site (split from / split to) and can show where a slice came from, but it cannot say which slice is first.
    - **Layer markers:** story titles already carry bracketed markers for back end, front end and admin, and the web project uses portal and channel names. Proposed list: front, backend, admin, web portal, web channel, mobile. Pairing front and back stories by story number does not work (they are separate stories), so the pair must be linked in Jira.
    - **Feature switch:** unfinished parts do not ship, unless the PO labels them `feature-flag`, meaning switched off by default and tested with the switch on and off.
    - **Dependency links:** only "Blocks" (shown as "is blocked by") counts. The site's other link types (Relates, Cloners, Duplicate, Work item split, Problem/Incident, Post-Incident Reviews, Polaris) are not dependencies; epic membership is used for feature coverage.
    - **Observed in the data:** many stories in the pilot project are not user-value slices but operational work (deployment and release activity per sprint, upgrades, automation refactoring), and some titles carry `[NO-QA]`. Such stories would fail the required TCC and TCE sub-task rule and the slice check. Built 2026-12-04: the `[NO-QA]` exemption (a bracketed title marker or a no-qa label; the gap is still reported, under Waived, and does not count as a failure; plain phrases such as no QA regressions do not match; tested). Designed, not built: the `enabler` label in the planner (outside the slice checks, own capacity share set by the PO, `enabler_capacity_pct` empty until the PO decides).

14. **Enabler capacity share and two corrections from the Jira data (2026-12-04).**
    - **Data read:** the 37 stories of the pilot project resolved since 2026-06-01 (170 story points; 10 of the 37 have no estimate). By category: QA automation 26 stories (70%) and 159 points (94%); engineering change 6 stories (16%) and 8 points (5%); QA tasks 3 stories (8%); operational upgrades 2 stories (5%, unestimated). The pilot project in this period is the QA-automation and technical team, so 84% of its finished stories are not product features.
    - **Why not use 84% or 95%:** that share belongs to a QA and technical team, not to a product release plan, and QA automation is planned work under its own epic, so it is not treated as an enabler. Enablers are operational work (deployments, upgrades, release activity) and QA support tasks: about 13% of the stories in this sample, but only about 2% of the points, because the operational stories are unestimated.
    - **Decision (starting value):** `enabler_capacity_pct: 15` in the team rules file. It is a rounded-up reading of the 13% story share, to be reviewed after the first quarter; the planner should then measure the real share of the last three sprints and propose the value. The product delivery project was not queried, so no product-team figure exists yet.
    - **Correction 1: story points field.** On this site story points are a custom field whose id differs from the built-in default `customfield_10016`. Without the right setting every story would read as unestimated. Set it per team in the rules file, and run the doctor to check field ids.
    - **Correction 2: sprint length.** The last 8 closed sprints on the team's board ran 14, 14, 14, 14, 14, 13, 13 and 13 calendar days, not 15. The team confirmed 14 days (item 15).

15. **Sprint length is 14 calendar days (confirmed 2026-12-04).** This matches the last 8 closed sprints on the Tech board (13 to 14 days). The quarterly planner therefore cuts a quarter into 6 sprints of 14 days and keeps the remaining 6 to 8 days (Q1 2027: 6, Q2: 7, Q3 and Q4: 8) as the release hardening window for final regression and sign-off, not as a seventh sprint. Q1 2027 example: S1 1 to 14 Jan, S2 15 to 28 Jan, S3 29 Jan to 11 Feb, S4 12 to 25 Feb, S5 26 Feb to 11 Mar, S6 12 to 25 Mar, hardening 26 to 31 Mar. Decided 2026-12-04: sprints stay inside the quarter and none crosses a quarter boundary, so a release owns all of its sprints. Consequence to handle: the Tech board runs sprints continuously with its own dates (Thursday to Wednesday so far), so quarter-aligned sprints starting on the first day of the quarter will not match the running board; the planner proposes dates and the transition from the board's current sprint dates is a decision still to make. Also to decide: whether the hardening window needs a named owner. The 15-day figures in the documentation timeline (reminders at day 7 and 14, Excel from day 15) are a different rule and are unchanged.
16. **End-to-end test on a real document (2026-12-04).** A product description document (a product overview, not an FRS), section on financial services (e-money, transfers, cash in and out, top-up, bill payment), was run through the FRS-to-Stories steps and then the quarterly release planner. The template gate failed and the run continued on stated assumptions. Result: 18 stories, 78 points, all 9 criteria checks pass per story. Two stories were first not ready because of two blocking questions; at the coach's request they were made ready by adopting assumptions A18 and A17, which the PO has not confirmed. Release R2027-Q1 (1 Jan to 31 Mar 2027): 6 sprints of 14 days, scope needs 5, hardening window 26 to 31 Mar, capacity 126 product points (velocity 30 default, 15% buffer, 15% enabler share), headroom 48. The sprint plan stays provisional until the PO approves. One workbook holds the traceability from document section to story, criterion, release and sprint (sheets: Release plan, Traceability, Criteria, Coverage, Assumptions, Change log). Found and fixed on the way: audit records written in the same second overwrote each other. Not done: nothing was written to Jira or sent to Teams; the Jira key and the SDT, TCC and TCE columns are blank until the stories exist in Jira.


## 24. Automation layer (built December 2026)

**What was added.** A runner reads live Jira and Confluence, builds each skill's real message and posts it to the matching Microsoft Teams channel through one Workflows webhook per channel (Daily, Weekly, Release, Escalation). Messages are Adaptive Cards: a table is the main view, rule ids are translated to plain words, issue keys link to Jira, and a download button links to a Confluence page with CSV and Excel attachments.

**Schedule as data.** `schedule.jobs` in the team rules holds a ladder per job: for example the overdue-release table is posted daily 5 times to Release, then to Escalation every 2 days 4 times, then it stops. A post counter per item (`runs/teams_posts.json`) keeps the limits between runs. Nothing is posted on weekends.

**Built jobs.** Hygiene Watch (duplicate titles across the sprint and the open backlog, and patch versions dated before their base release, weekly, capped at 10 rows with a button to see all), Daily Scrum Updates (now also unassigned sub-tasks, finished sub-tasks without time, and open defects in the last days of a sprint), Sprint Planning Compliance (one row per story), Sprint Closure Watch (overdue, wrong length, completed early or late), Overdue Release, Release Plan (the next quarter planned from the real velocity and the Definition of Ready, as a Confluence page with CSV and Excel, updated in place when the plan changes, and one notice to Release; a proposal, no approval step), Release Documents (a ladder that starts when a sprint completes and a recent release still lacks documents: two weekly reminders to Release, then two weekly escalations), Weekly Summary (including the document status per release) and the Data Quality scorecard.

**Velocity.** Completed points per closed sprint count each finished item once, in the newest sprint it belongs to. Counting a carried story in every sprint it was in tripled the velocity on real data.

**Safety.** Every outbound action is a dry run unless `--apply` is given. A run heartbeat records real runs and alerts the Escalation channel when a working day has none. A failing job is reported and alerted; it never stays silent. Webhook addresses and tokens live only in `.env` or the shell; error text is cleaned before it reaches a report; duplicate or stale addresses are detected without showing them.

**Confluence writes.** One writer, with a space allow list, a separate write token, private new spaces and an audit record. This is the only write path. Publishing never overwrites. A separate refresh mode updates an existing page as a new version, and only for titles on `confluence_writes.refresh_pages`; Confluence keeps the earlier versions. Each real run refreshes the Overdue releases page and its CSV and Excel from live data before posting the card, so the download button never points at stale data. If the refresh fails, the card shows no download link and an alert is raised.

**Known gaps.** PRD/PPD to Story (never run with the real model) and the rule blocks listed in `UNBUILT_RULES`. The scheduled run needs the computer to be on; moving it to an always-on machine is a later step.
