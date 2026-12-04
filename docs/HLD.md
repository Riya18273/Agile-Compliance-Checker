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
| Sprint Planning Compliance | `agent/checks.py`, `cli.py planning` | Built and tested. Optional LLM summary with `--explain` |
| Daily Scrum Health | `agent/checks.py`, `cli.py daily` | Built and tested |
| Audit log | `agent/audit.py` | Built. One JSON file per run in `runs/` |
| Connection check | `agent/doctor.py` | Built. Checks credentials, board, custom field ids, sample issues |
| Supervisor | `cli.py route` | Simple keyword router only. Fixed 2026-12-03 so "backlog" and "refinement" are matched before "ready" |
| Release Overdue Watch | `agent/checks.py check_releases`, `agent/notify.py`, `cli.py releases`, `agent/jira.py versions` | Built and tested with mocks (23 tests). Dry run by default; `--send` posts to a webhook and records the sent date so a release is not notified twice within `remind_every_days`. The only outbound action in the project |
| Release Documentation Compliance | `.claude/skills/release-documentation-compliance/SKILL.md`, `release_documents` in `agent/rules.py` | Designed, not built. Required-document list, timeline (day 7, 14, 15) and recipients are rules data. Needs the open questions below |
| Refinement Auditor, Review / Retro Checker, Sprint Metrics, Coaching Report | `.claude/skills/*/SKILL.md` only | Designed, not built. The CLI prints "not built yet" |

**Known gaps and decisions needed**
1. **Resolved 2026-12-03: one source for story rules.** The FRS agent now reads the split threshold and point scale from `rules/<team>.yaml` (`python run.py --team <team>`), falling back to the same defaults the compliance agents use. The rules file and hash used are printed in the exported backlog. Covered by `tests/test_frs_rules.py`. Velocity and the 15% sprint buffer are still run parameters and constants.
2. **Resolved 2026-12-03: FRS agent writes the audit log.** Every end of the graph (template gap report, approved export, rejection with feedback) writes one JSON to `runs/` in the same format as the compliance agents: agent `frs`, team, rules file and hash, FRS page id and version, outcome, and findings (template gaps, or stories that are not ready or still have INVEST issues). A failed audit write is logged and does not lose the export. The path is printed by `run.py`. The CLI still only prints a pointer to `run.py` for FRS requests, and the audit log does not yet record who approved.
3. **Custom field ids are site-specific.** The defaults (`customfield_10016` story points, `customfield_10021` flagged) are guesses. Run `python -m agent.doctor --team <team> --board <id>` and set them in the team rules file before trusting any report.
4. **Resolved 2026-12-03: Confluence reader retries.** Up to 3 attempts on 429, 500, 502, 503, 504 and connection errors or timeouts; waits 1s, 2s (or the server's Retry-After, capped at 30s); 401, 403 and 404 fail at once. The Jira client now uses the same shared helper (`agent/retry.py`), so it also retries connection errors and timeouts and honours Retry-After.
5. **Velocity** is computed from done issues currently in each closed sprint, so issues moved out later are not counted. Reports state this.
6. **Calendar:** weekends are excluded from "working days"; holidays and leave are not modelled.
7. **Dependencies:** `beautifulsoup4`, `pyyaml`, `langgraph` and `langchain-anthropic` must be installed (`pip install -r requirements.txt`).
8. **Open questions for Release Documentation Compliance** (needed before it can be built):
   - Where is the document index? One page per release (title pattern, parent space), or one index for all releases?
   - Does a Confluence folder count as present only when it has at least one item inside? Is a page with fewer than 200 characters "empty"?
   - How are the Excel and the messages delivered? A webhook cannot carry an attachment, so the choices are e-mail (SMTP or Microsoft Graph) or uploading the Excel to SharePoint and sending the link.
   - Who are the Scrum Master, Compliance Officer and Development Lead per team or project, and who maintains that list?
   - Day 0: Jira stores only a release date, not the moment a version was marked released. Is the release date acceptable as the start of the 15 days?
   - After day 15: one Excel only, or weekly updates until the documents are complete?
   - Whether Confluence folders are listed by the content API on this site must be tested with the doctor before relying on it.
