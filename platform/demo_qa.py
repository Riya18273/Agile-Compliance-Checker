"""Offline demo of the QA compliance checker: a made-up team whose last completed sprint (Demo Sprint 24) has a mix of compliant and non-compliant work.
Everything is built with the project's own Issue and Sprint classes; Teams is a stand-in behind the project's real sender and counters. Today is 2026-12-15."""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agent_bridge
import demo_ops
from demo_ops import D, Stand, TODAY

GIVEN = "Given a card\nWhen I set a limit\nThen it applies\n\nGiven a card\nWhen the limit is exceeded\nThen the payment is declined\n\nGiven no limit\nWhen I pay\nThen it succeeds"
ONE = "Given a card\nWhen I set a limit\nThen it applies"


def _i(key, typ, status="Done", cat="done", *, summary=None, ac="", desc="A clear description of the work that is long enough.", assignee="Dev A", labels=(), subtasks=(),
       parent=None, links=(), time=3600, changed="2026-12-05T09:00"):
    jira = agent_bridge.agent()[2]
    return jira.Issue(key=key, summary=summary or f"Item {key}", type=typ, status=status, status_category=cat, points=3 if typ == "Story" else None, assignee=assignee,
                      description=desc, ac_text=ac, updated=D(changed), status_changed=D(changed), flagged=False, labels=list(labels), epic="MF-E1", links=list(links),
                      subtask_types=list(subtasks), parent=parent, time_spent_seconds=time, created=D("2026-11-20T09:00"), first_sprint_tagged_at=D("2026-11-24T09:00"))


def _tests(story, *, tcc=("Done", "done", "QA 1", 3600), tce=("Done", "done", "QA 1", 3600)):
    out = []
    for t, spec in (("TCC", tcc), ("TCE", tce)):
        if spec:
            out.append(_i(f"{story}-{t}", t, spec[0], spec[1], assignee=spec[2], parent=story, time=spec[3]))
    return out


def sprint24_issues():
    link = lambda typ, key, cat="new": {"type": typ, "direction": "outward", "key": key, "status_category": cat}      # noqa: E731
    out = [
        _i("MF-401", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE")), *_tests("MF-401"),                                                 # compliant
        _i("MF-402", "Story", ac=GIVEN, subtasks=("SDT", "TCC")), *_tests("MF-402", tcc=("Done", "done", None, 3600), tce=None),            # no TCE; TCC unassigned
        _i("MF-403", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE")), *_tests("MF-403", tce=("In Progress", "indeterminate", "QA 2", 0)),  # done, tests not finished
        _i("MF-404", "Story", ac=GIVEN, subtasks=("SDT", "TCC", "TCE"), links=[link("Relates", "MF-410")]), *_tests("MF-404"),             # done with an open defect
        _i("MF-405", "Story", ac=ONE, subtasks=("SDT", "TCC", "TCE")), *_tests("MF-405", tce=("Done", "done", "QA 2", 0)),                  # one criterion; TCE done, no time
        _i("MF-406", "Story", summary="[NO-QA] Update the footer text", ac=GIVEN, subtasks=("SDT",)),                                       # exempt
        _i("MF-407", "Story", "In Progress", "indeterminate", ac=GIVEN, subtasks=("SDT",)),                                                 # carried over, no test sub-tasks
        _i("MF-410", "Defect", "Open", "new", summary="Crash", desc="Crash", assignee=None, links=[link("Relates", "MF-404", "done")]),   # short, unowned, open
        _i("MF-411", "Defect", "Done", "done", parent="MF-401"),                                                                             # fine
        _i("MF-412", "Defect", "Open", "new", desc="Steps: open the card page, tap limits. Expected: the limit shows. Actual: blank."),     # open, untraced (waived)
    ]
    return out


class QaStand(Stand):
    def __init__(self, *a, issues=None, **kw):
        super().__init__(*a, **kw)
        self.issues = issues

    def sprint_set(self, state, with_issues=True):
        sp = demo_ops.sprints()
        closed = [] if self.no_sprint else [{"sprint": sp[i], "issues": (self.issues if (i == 24 and self.issues is not None) else sprint24_issues()) if (i == 24 and with_issues) else [],
                                             "error": "the sprint could not be read (HTTP 500)" if (i == 24 and self.sprint_error and with_issues) else ""} for i in (23, 24)]
        active = {"sprint": sp[25], "issues": [_i("MF-501", "Story", "In Progress", "indeterminate", ac=GIVEN, subtasks=("SDT", "TCC", "TCE")),
                                              _i("MF-502", "Story", "To Do", "new", ac=ONE, subtasks=("SDT",))], "error": ""} if with_issues else None
        return {"closed": closed, "active": active}


def build_qa(stand=None, **kw):
    return demo_ops.build("qa_compliance_checker", stand=stand or QaStand(), **kw)
