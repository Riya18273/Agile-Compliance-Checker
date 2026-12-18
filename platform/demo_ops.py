"""Offline demo of the operations skills: a made-up team with closed sprints, minutes of meeting, service desk tickets, and a stand-in for Teams.

Everything is built with the project's own classes (Issue, Sprint, Ticket, Sla). The Teams post goes through the project's real sender and
counters with a fake HTTP call, so the demo shows the real "posted once" behaviour. Today is 2026-12-15 (a Tuesday)."""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import demo_sprint  # noqa: F401  (points AGENT_PROJECT_ROOT at the sandbox copy when platform/ is not inside the project)
import yaml

import agent_bridge
import live_ops
from engine import Registry, parse
from impls import Context

TODAY = date(2026, 12, 15)
D = lambda s: datetime.fromisoformat(s)      # noqa: E731
FAKE_URL = "https://example.invalid/hook/DEMO-SECRET-SIG"
NAMES = {"u-asha": "1325 - Asha Rao (Unlicensed)", "u-ronak": "Ronak Shah", "u-meera": "Meera Iyer"}


# ---------------------------------------------------------------- sprints and items
def sprints():
    jira = agent_bridge.agent()[2]
    mk = lambda i, n, st, e, c, state="closed": jira.Sprint(i, n, state, "", D(st), D(e), D(c) if c else None)      # noqa: E731
    return {22: mk(22, "Demo Sprint 22", "2026-10-27T09:00", "2026-11-10T17:00", "2026-11-10T17:00"),
            23: mk(23, "Demo Sprint 23", "2026-11-10T09:00", "2026-11-24T17:00", "2026-11-24T17:00"),
            24: mk(24, "Demo Sprint 24", "2026-11-24T09:00", "2026-12-08T17:00", "2026-12-09T10:00"),
            25: mk(25, "Demo Sprint 25", "2026-12-09T09:00", "2026-12-23T17:00", None, "active")}


def _issue(key, typ, pts, created, tagged, first_change, changed, cat="done", status="Done"):
    jira = agent_bridge.agent()[2]
    return jira.Issue(key=key, summary=f"Item {key}", type=typ, status=status, status_category=cat, points=pts, assignee="Dev A", description="d", ac_text="a",
                      updated=D(changed), status_changed=D(changed), flagged=False, labels=[], epic="MF-E1", links=[], first_sprint_tagged_at=D(tagged) if tagged else None,
                      first_status_change=D(first_change) if first_change else None, created=D(created))


def sprint_issues():
    """Sprint 24 is the one just completed: 21 points committed, 2 added after the start, 10 completed, 13 carried over, one item without an estimate."""
    return {
        22: [_issue("MF-101", "Story", 5, "2026-10-20T09:00", "2026-10-22T09:00", "2026-10-28T09:00", "2026-11-04T09:00"),
             _issue("MF-102", "Story", 8, "2026-10-20T09:00", "2026-10-22T09:00", "2026-10-28T09:00", "2026-11-06T09:00"),
             _issue("MF-103", "Story", 5, "2026-10-21T09:00", "2026-10-22T09:00", "2026-10-29T09:00", "2026-11-09T09:00", "indeterminate", "In Progress")],
        23: [_issue("MF-111", "Story", 3, "2026-11-02T09:00", "2026-11-04T09:00", "2026-11-11T09:00", "2026-11-18T09:00"),
             _issue("MF-112", "Story", 5, "2026-11-02T09:00", "2026-11-04T09:00", "2026-11-12T09:00", "2026-11-20T09:00"),
             _issue("MF-113", "Story", 8, "2026-11-03T09:00", "2026-11-04T09:00", "2026-11-12T09:00", "2026-11-22T09:00"),
             _issue("MF-114", "Story", 5, "2026-11-03T09:00", "2026-11-04T09:00", None, "2026-11-04T09:00", "new", "To Do")],
        24: [_issue("MF-201", "Story", 5, "2026-11-10T09:00", "2026-11-12T09:00", "2026-11-25T09:00", "2026-12-03T09:00"),
             _issue("MF-202", "Story", 3, "2026-11-12T09:00", "2026-11-18T09:00", "2026-11-26T09:00", "2026-12-05T09:00"),
             _issue("MF-203", "Story", 8, "2026-11-15T09:00", "2026-11-20T09:00", "2026-11-25T09:00", "2026-12-07T09:00", "indeterminate", "In Progress"),
             _issue("MF-204", "Task", 2, "2026-11-26T09:00", "2026-11-26T09:00", "2026-11-30T09:00", "2026-12-04T09:00"),
             _issue("MF-205", "Story", None, "2026-11-18T09:00", "2026-11-20T09:00", None, "2026-11-20T09:00", "new", "To Do"),
             _issue("MF-206", "Defect", 1, "2026-11-30T09:00", "2026-11-30T09:00", "2026-12-01T09:00", "2026-12-02T09:00"),
             _issue("MF-207", "Story", 5, "2026-11-12T09:00", "2026-11-18T09:00", "2026-11-27T09:00", "2026-12-12T09:00")],       # done after the sprint was completed: carried over
        25: [_issue("MF-301", "Story", 3, "2026-12-09T09:00", "2026-12-09T09:00", None, "2026-12-09T09:00", "new", "To Do"),
             _issue("MF-250", "Story", 5, "2026-06-01T09:00", "2026-12-09T09:00", None, "2026-06-01T09:00", "new", "To Do")]}        # ageing: created more than 100 days ago


# ---------------------------------------------------------------- minutes of meeting
def _page(pid, title, category, html, when):
    d = D(title[:10]).date() if title[:2] == "20" else None
    return {"id": str(pid), "title": title, "category": category, "dated": d, "html": html, "when": when or d}


def _people(*ids):
    return "<h2>Participants</h2><ul>" + "".join(f'<li><ac:link><ri:user ri:account-id="{i}"/></ac:link></li>' for i in ids) + "</ul>"


def _task(n, body, done=False):
    return (f"<ac:task><ac:task-id>{n}</ac:task-id><ac:task-status>{'complete' if done else 'incomplete'}</ac:task-status>"
            f"<ac:task-body><span>{body}</span></ac:task-body></ac:task>")


def minutes_pages(retro_held=False):
    asha = '<ac:link><ri:user ri:account-id="u-asha"/></ac:link>'
    meera = '<ac:link><ri:user ri:account-id="u-meera"/></ac:link>'
    pages = [
        _page(910, "2026-12-09 Backlog Grooming", "Refinement",
              "<h2>Date</h2><p><time datetime=\"2026-12-09\"/></p>" + _people("u-asha", "u-ronak", "u-meera") + "<h2>Action items</h2><ac:task-list>"
              + _task(1, f'{asha} to split the card-limits story <time datetime="2026-12-11"/>') + _task(2, "Update the DoR checklist", done=True)
              + "</ac:task-list><ul><li>Ronak to confirm the API rate limits</li><li></li></ul><h2>Decisions</h2><ul><li>Not an action item: this list is not read</li></ul>", None),
        _page(911, "2026-12-04 Sprint Review", "Show and Tell",
              "<h2>Date</h2><p><time datetime=\"2026-12-04\"/></p>" + _people("u-asha", "u-meera") + "<h2>Action items</h2><ac:task-list>"
              + _task(1, 'Share the demo recording with stakeholders <time datetime="2026-12-18"/>') + "</ac:task-list>", None),
        _page(912, "2026-11-25 Sprint Retrospective", "Retro",
              "<h2>Date</h2><p><time datetime=\"2026-11-25\"/></p>" + _people("u-meera", "u-ronak") + "<h2>Action items</h2><ac:task-list>"
              + _task(1, f'{meera} to try a 30-minute WIP limit trial <time datetime="2026-12-01"/>') + "</ac:task-list>", None),
        _page(913, "Sprint Retrospective", "Retro", "<p>Retrospectives</p><ac:structured-macro ac:name=\"create-from-template\"/>", date(2026, 12, 12))]
    if retro_held:
        pages.append(_page(914, "2026-12-10 Sprint Retrospective", "Retro",
                           "<h2>Date</h2><p><time datetime=\"2026-12-10\"/></p>" + _people("u-asha", "u-ronak") + "<h2>Action items</h2><ul><li>Pair on the test data setup</li></ul>", None))
    return pages


# ---------------------------------------------------------------- service desk
def tickets():
    sd = agent_bridge.module("service_desk")
    sla = lambda name, breached, paused, goal, elapsed, remaining, when: sd.Sla(name, breached, paused, goal, elapsed, remaining, D(when) if when else None)      # noqa: E731
    link = lambda typ, key, itype, status, cat, resolved=None: {"type": typ, "key": key, "issue_type": itype, "status": status, "status_category": cat, "resolved": resolved}     # noqa: E731

    def t(key, typ, status, cat, prio, slas=(), links=(), closed=None, resolved=False):
        return sd.Ticket(key, typ, status, cat, prio, "MFSD", D("2026-12-01T09:00"), D(closed) if closed else None, resolved, list(slas), list(links))
    opened = [
        t("MFSD-201", "Incident Request", "Open", "new", "P2", [sla("Time to resolution", True, False, 8, 38, -30, "2026-12-14T10:00")],
          [link("Blocks", "MFSL4-10", "Bug", "In Progress", "indeterminate")]),
        t("MFSD-202", "Service Request", "Waiting For Agent", "indeterminate", "P3", [sla("Time to first response", True, False, 24, 24.5, -0.5, "2026-12-15T08:15")]),
        t("MFSD-203", "Query", "Open", "new", "P3", [sla("Time to resolution", False, False, 24, 22, 2, "2026-12-15T17:30")]),
        t("MFSD-204", "Incident Request", "Open", "new", "P1", [sla("Time to resolution", False, True, 8, 7, 1, "2026-12-16T09:00")]),
        t("MFSD-205", "Query", "Open", "new", "P4"),
        t("MFSD-206", "Service Request", "Open", "new", "P3", [sla("Time to resolution", False, False, 24, 21, 3, "2026-12-16T12:00")]),
        t("MFSD-207", "Incident Request", "Open", "new", "P2", [sla("Time to resolution", True, False, 8, 20, -12, "2026-12-13T10:00")])]
    closed = [
        t("MFSD-90", "Incident Request", "Closed", "done", "P2", closed="2026-12-01T12:00", resolved=True,
          links=[link("Blocks", "MFSL4-50", "Bug", "Waiting For Agent", "indeterminate", False)]),
        t("MFSD-91", "Incident Request", "Closed", "done", "P2", closed="2026-12-02T12:00", resolved=True, links=[link("Blocks", "MFSL4-51", "Bug", "Done", "done", True)]),
        t("MFSD-92", "Service Request", "Closed", "done", "P3", closed="2026-12-03T12:00", resolved=True),
        t("MFSD-93", "Incident Request", "Closed", "done", "P2", closed="2026-10-01T12:00", resolved=True, links=[link("Blocks", "MFSL4-30", "Bug", "Open", "new", False)]),
        t("MFSD-94", "Service Request", "Closed", "done", "P3", closed="2026-12-05T12:00", resolved=True, links=[link("Relates", "MFSL4-60", "Bug", "Open", "new", False)]),
        t("MFSD-95", "Query", "Closed", "done", "P3", closed="2026-12-08T12:00", resolved=True,
          links=[link("Relates", "MFSL4-77", "Technical Query", "Dev. Done", "done", False)])]
    return opened, closed


# ---------------------------------------------------------------- the stand-in
class Resp:
    status_code = 202

    def raise_for_status(self):
        pass


class Stand:
    """Fake Jira, Confluence and Teams for one demo run. `calls` holds what the (fake) Teams webhook received; the project's real counters are kept in `state_path`."""

    def __init__(self, retro_held=False, minutes_error=None, desk_error=None, sprint_error=None, dismissed=None, no_sprint=False):
        self.retro_held, self.minutes_error, self.desk_error, self.sprint_error = retro_held, minutes_error, desk_error, sprint_error
        self.dismissed = dismissed if dismissed is not None else {"items": {"sla_breach_watch:MFSD-207": {"date": "2026-12-14", "reason": "known, fix is planned"}}}
        self.no_sprint, self.calls = no_sprint, []
        self.state_path = os.path.join(tempfile.mkdtemp(), "teams_posts.json")

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "card": json})
        return Resp()

    def sprint_set(self, state, with_issues=True):
        sp, iss = sprints(), sprint_issues()
        closed = [] if self.no_sprint else [{"sprint": sp[i], "issues": iss[i] if with_issues else [], "error": "the sprint could not be read (HTTP 500)" if (i == 23 and self.sprint_error and with_issues) else ""} for i in (22, 23, 24)]
        active = {"sprint": sp[25], "issues": iss[25], "error": ""} if with_issues else None
        return {"closed": closed, "active": active}

    def minutes(self, rules, today, preview, only):
        if self.minutes_error:
            raise RuntimeError(self.minutes_error)
        return [p for p in minutes_pages(self.retro_held) if only is None or p["category"] == only]

    def name_of(self, account_id):
        return NAMES.get(account_id)

    def desk(self, state):
        if self.desk_error:
            raise RuntimeError(self.desk_error)
        o, c = tickets()
        key = state.get("ticket_key")
        return {"open": [x for x in o if not key or x.key == key], "closed": [x for x in c if not key or x.key == key]}


def build(name, stand=None, today=TODAY, tweak=None, rules_path=None):
    for env in ("DEMO_WEBHOOK_DAILY", "DEMO_WEBHOOK_WEEKLY", "DEMO_WEBHOOK_ESCALATION"):
        os.environ.setdefault(env, FAKE_URL)
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", name + ".yaml"), encoding="utf-8")))
    assert not errs, errs
    if tweak:
        tweak(bp)
    stand = stand or Stand()
    real = live_ops.make_item_poster(today_fn=lambda: today, post=stand.post, state_path=stand.state_path)

    def post_items(items, rules):      # the project's real sender and counters, with a fake Teams: say so, so a demo is never mistaken for a post
        return [{**r, "result": "demo, nothing left this computer: " + r["result"]} for r in real(items, rules)]
    ctx = Context(registry=reg, rules_path=rules_path or os.path.join(HERE, "settings", "demo_ops_rules.yaml"), today_fn=lambda: today,
                  now_fn=lambda: f"{today.isoformat()}T09:00:00+00:00", fetch_sprint_set_fn=stand.sprint_set, fetch_minutes_fn=stand.minutes,
                  user_namer=stand.name_of, fetch_service_desk_fn=stand.desk, dismissed_fn=lambda: stand.dismissed, post_items_fn=post_items)
    return reg, bp, ctx, {"stand": stand}


def build_metrics(**kw):
    return build("sprint_metrics", **kw)


def build_mom(**kw):
    return build("mom_action_tracker", **kw)


def build_retro(**kw):
    return build("retro_pending", **kw)


def build_sla(**kw):
    return build("sla_and_linked_ticket_watch", **kw)
