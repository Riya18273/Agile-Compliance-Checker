"""Service desk watch: elapsed SLAs on open tickets, and tickets closed while the linked development ticket is open. Nothing touches the network."""
import json
import unittest
from datetime import date, datetime
from pathlib import Path

from agent import runner, service_desk, teams_sender
from agent.rules import load_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "rules" / "team-rules.example.yaml"
RULES, _, _ = load_rules("x", EXAMPLE)
CFG = service_desk.config(RULES)
TODAY = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 12, 0)
F_RES, F_FIRST, F_REST = "customfield_10081", "customfield_10136", "customfield_10105"


def ms(h):
    return {"millis": int(h * 3600000), "friendly": f"{h}h"}


def clock(goal, elapsed, breached=False, paused=False):
    return {"ongoingCycle": {"breached": breached, "paused": paused, "goalDuration": ms(goal), "elapsedTime": ms(elapsed), "remainingTime": ms(goal - elapsed),
                             "breachTime": {"iso8601": "2026-09-28T09:44:00+0530", "friendly": "28/Sep/26"}}, "completedCycles": []}


def link(key, itype, cat="indeterminate", status="In Progress", ltype="Blocks", out=False):
    return {"type": {"name": ltype}, ("outwardIssue" if out else "inwardIssue"): {"key": key, "fields": {"issuetype": {"name": itype},
            "status": {"name": status, "statusCategory": {"key": cat}}}}}


def raw(key, itype="Incident Request", cat="indeterminate", status="Open", slas=None, links=None, changed="2026-12-01T10:00:00.000+0530", prio="P3"):
    f = {"summary": "s", "issuetype": {"name": itype}, "status": {"name": status, "statusCategory": {"key": cat}}, "priority": {"name": prio},
         "created": "2026-09-01T10:00:00.000+0530", "issuelinks": links or [], "project": {"key": key.split("-")[0]},
         "resolution": {"name": "Done"} if cat == "done" else None, "resolutiondate": changed if cat == "done" else None}
    f.update(slas or {})
    return {"key": key, "fields": f}


def tickets(*raws):
    return [service_desk.parse_ticket(r, CFG) for r in raws]


class SlaTest(unittest.TestCase):
    def test_a_breached_clock_on_an_open_ticket_is_listed_with_the_numbers(self):
        rows = service_desk.sla_rows(tickets(raw("D-1", slas={F_RES: clock(480, 915, True)})), CFG)
        self.assertEqual(len(rows), 1)
        s = rows[0]["breached"][0]
        self.assertEqual((s.name, s.goal_h, s.elapsed_h, s.remaining_h), ("Panamax Time to Resolution", 480.0, 915.0, -435.0))
        self.assertEqual(service_desk.sla_evidence(s), "Panamax Time to Resolution: 435 h over the 480 h goal (due 28 Sep 2026 09:44)")

    def test_not_breached_paused_unknown_and_closed_tickets_are_not_listed(self):
        rows = service_desk.sla_rows(tickets(
            raw("D-1", slas={F_RES: clock(480, 100)}),                                       # plenty of time left
            raw("D-2", slas={F_RES: clock(480, 470, paused=True)}),                           # nearly out but paused
            raw("D-3"),                                                                       # no SLA value at all
            raw("D-4", slas={F_RES: {"completedCycles": [{"breached": True}]}}),             # only a finished clock
            raw("D-5", cat="done", status="Closed", slas={F_RES: clock(480, 915, True)}),    # closed
            raw("D-6", itype="Bug", slas={F_RES: clock(480, 915, True)})), CFG)              # not a service desk type
        self.assertEqual(rows, [])

    def test_nearly_out_of_time_is_listed_after_the_breached_ones(self):
        rows = service_desk.sla_rows(tickets(raw("D-1", slas={F_RES: clock(100, 85)}), raw("D-2", slas={F_RES: clock(100, 130, True)}),
                                             raw("D-3", slas={F_RES: clock(100, 300, True)})), CFG)
        self.assertEqual([r["ticket"].key for r in rows], ["D-3", "D-2", "D-1"])           # longest past the goal first, at risk last
        self.assertEqual(service_desk.sla_evidence(rows[2]["at_risk"][0]), "Panamax Time to Resolution: 15 h left of the 100 h goal")

    def test_the_development_ticket_is_the_one_paired_with_the_type(self):
        t = tickets(raw("D-1", slas={F_RES: clock(1, 2, True)}, links=[link("L4-1", "Bug"), link("L4-2", "Technical Task")]))[0]
        self.assertEqual([l["key"] for l in service_desk.paired_links(t, CFG)], ["L4-1"])


class ClosedTest(unittest.TestCase):
    def closed(self, *raws, today=TODAY):
        return service_desk.closed_rows(tickets(*raws), CFG, today)

    def test_the_three_pairs_with_any_link_type(self):
        rows = self.closed(raw("M-1", "Incident Request", "done", "Closed", links=[link("L-1", "Bug", ltype="Blocks")]),
                           raw("M-2", "Service Request", "done", "Closed", links=[link("L-2", "Technical Task", ltype="Problem/Incident")]),
                           raw("M-3", "Query", "done", "Closed", links=[link("L-3", "Technical Query", ltype="Relates", out=True)]))
        self.assertEqual([(r["ticket"].key, r["open"][0]["key"]) for r in rows], [("M-1", "L-1"), ("M-2", "L-2"), ("M-3", "L-3")])

    def test_a_done_development_ticket_a_wrong_type_no_link_and_an_open_support_ticket_are_not_listed(self):
        self.assertEqual(self.closed(
            raw("M-1", "Incident Request", "done", "Closed", links=[link("L-1", "Bug", "done", "Closed")]),
            raw("M-2", "Incident Request", "done", "Closed", links=[link("L-2", "Technical Task")]),     # a Technical Task is not an incident's pair
            raw("M-3", "Incident Request", "done", "Closed"),
            raw("M-4", "Incident Request", "indeterminate", "Open", links=[link("L-4", "Bug")])), [])

    def test_only_tickets_closed_within_the_look_back_window(self):
        old = raw("M-1", "Incident Request", "done", "Closed", links=[link("L-1", "Bug")], changed="2026-10-01T10:00:00.000+0530")
        new = raw("M-2", "Incident Request", "done", "Closed", links=[link("L-2", "Bug")], changed="2026-12-01T10:00:00.000+0530")
        self.assertEqual([r["ticket"].key for r in self.closed(old, new)], ["M-2"])

    def test_the_jql_is_a_read_only_search_for_open_or_recently_closed_tickets(self):
        o = service_desk.jql(CFG, False, TODAY, "D-1")
        self.assertIn('project in ("MFSD", "DOSD")', o)
        self.assertIn('issuetype in ("Incident Request", "Service Request", "Query")', o)
        self.assertIn("resolution is EMPTY", o)
        self.assertIn('key = "D-1"', o)
        c = service_desk.jql(CFG, True, TODAY)
        self.assertIn('resolution is not EMPTY AND resolutiondate >= "2026-11-11"', c)


class ResolutionTest(unittest.TestCase):
    """The team's rule: a ticket is open until its resolution is set, whatever its status is called."""
    def test_a_ticket_in_a_done_status_without_a_resolution_is_still_open_for_the_sla_list(self):
        r = raw("D-1", cat="indeterminate", status="Waiting For Agent", slas={F_RES: clock(1, 5, True)})
        self.assertEqual(len(service_desk.sla_rows(tickets(r), CFG)), 1)
        r["fields"]["resolution"] = {"name": "Done"}
        self.assertEqual(service_desk.sla_rows(tickets(r), CFG), [])

    def test_a_linked_ticket_is_open_until_it_has_a_resolution(self):
        self.assertTrue(service_desk.is_open_link({"status_category": "done", "resolved": False}))      # Closed-looking status, no resolution: open
        self.assertFalse(service_desk.is_open_link({"status_category": "indeterminate", "resolved": True}))
        self.assertTrue(service_desk.is_open_link({"status_category": "indeterminate", "resolved": None}))   # not looked up: the status category stands in
        self.assertFalse(service_desk.is_open_link({"status_category": "done", "resolved": None}))

    def test_resolve_links_reads_the_resolution_of_the_paired_development_tickets_only(self):
        ts = tickets(raw("M-1", "Incident Request", "done", "Closed", links=[link("L-1", "Bug"), link("L-2", "Technical Task")]))
        j = FakeJira(resolved={"L-1"})
        service_desk.resolve_links(lambda q, f, n: j.search(q, f, n), ts, CFG)
        self.assertEqual([(l["key"], l["resolved"]) for l in ts[0].links], [("L-1", True), ("L-2", None)])    # the Technical Task is not an incident's pair
        self.assertEqual(len(j.queries), 1)
        self.assertIn('"L-1"', j.queries[0])
        self.assertNotIn("L-2", j.queries[0])

    def test_the_closed_card_uses_the_resolution_not_the_status(self):
        # L-1 has a done-looking status but no resolution (open); L-2 has an open-looking status but a resolution (closed)
        j = FakeJira(closed_raw=[raw("M-1", "Incident Request", "done", "Closed", links=[link("L-1", "Bug", "done", "Closed")]),
                                 raw("M-2", "Incident Request", "done", "Closed", links=[link("L-2", "Bug", "indeterminate", "Waiting For Agent")])], resolved={"L-2"})
        items = runner.build_items("closed_ticket_open_link", ctx(j))
        self.assertEqual([i["key"] for i in items], ["M-1:closed_open_link"])


def clock_at(goal, elapsed, when, breached=False, paused=False):
    c = clock(goal, elapsed, breached, paused)
    c["ongoingCycle"]["breachTime"] = {"iso8601": when, "friendly": "x"}
    return c


class TodayTest(unittest.TestCase):
    """highlight_today: an SLA due today or elapsed today is listed first, highlighted, with the time."""
    def rows(self, *raws):
        return service_desk.sla_rows(tickets(*raws), CFG, TODAY)

    def test_due_today_and_elapsed_today_come_first_with_the_time(self):
        rows = self.rows(raw("D-1", slas={F_RES: clock_at(480, 600, "2026-12-01T09:00:00+0530", True)}),          # elapsed 10 days ago
                         raw("D-2", slas={F_RES: clock_at(480, 100, "2026-12-11T17:30:00+0530")}),                 # due today, plenty of time left
                         raw("D-3", slas={F_RES: clock_at(8, 9, "2026-12-11T08:15:00+0530", True)}))               # elapsed today
        self.assertEqual([r["ticket"].key for r in rows], ["D-3", "D-2", "D-1"])
        self.assertEqual([r["today"] for r in rows], [True, True, False])
        self.assertEqual(service_desk.when_text(rows[0]["breached"][0], TODAY), "!!Elapsed today 08:15")
        self.assertEqual(service_desk.when_text(rows[1]["at_risk"][0], TODAY), "!!Due today 17:30")
        self.assertEqual(service_desk.when_text(rows[2]["breached"][0], TODAY), "Elapsed 10 d ago")

    def test_a_clock_due_later_or_paused_is_not_due_today(self):
        self.assertEqual(self.rows(raw("D-1", slas={F_RES: clock_at(480, 100, "2026-12-12T09:00:00+0530")}),
                                   raw("D-2", slas={F_RES: clock_at(480, 100, "2026-12-11T17:30:00+0530", paused=True)})), [])
        s = tickets(raw("D-1", slas={F_RES: clock_at(480, 100, "2026-12-12T09:00:00+0530")}))[0].slas[0]
        self.assertEqual(service_desk.when_text(s, TODAY), "Due 12 Dec 09:00")

    def test_the_rule_can_be_switched_off(self):
        off = {**CFG, "highlight_today": False}
        rows = service_desk.sla_rows(tickets(raw("D-2", slas={F_RES: clock_at(480, 100, "2026-12-11T17:30:00+0530")})), off, TODAY)
        self.assertEqual(rows, [])

    def test_the_card_has_a_highlighted_due_column_and_counts_today(self):
        j = FakeJira([raw("D-1", slas={F_RES: clock_at(480, 600, "2026-12-01T09:00:00+0530", True)}),
                      raw("D-2", slas={F_RES: clock_at(480, 100, "2026-12-11T17:30:00+0530")})])
        c = ctx(j)
        items = runner.build_items("sla_breach_watch", c)
        self.assertEqual([i["key"] for i in items], ["D-2:sla", "D-1:sla"])
        self.assertEqual(items[0]["row"][6], "!!Due today 17:30")
        self.assertEqual(items[0]["row"][4], "!!Panamax Time to Resolution (due today)")
        self.assertEqual(items[1]["row"][6], "Elapsed 10 d ago")
        self.assertIn("1 due or elapsed today", c.notes[0])


class FakeJira:
    def __init__(self, open_raw=(), closed_raw=(), resolved=()):
        self.open_raw, self.closed_raw, self.resolved, self.queries = list(open_raw), list(closed_raw), set(resolved), []

    def search(self, jql, fields, limit=300):
        self.queries.append(jql)
        if jql.startswith("key in"):       # the resolution of the linked development tickets
            import re
            return [{"key": k, "fields": {"resolution": {"name": "Fixed"} if k in self.resolved else None}} for k in re.findall(r'"([A-Z0-9]+-\d+)"', jql)]
        return self.closed_raw if "resolution is not EMPTY" in jql else self.open_raw


def ctx(jira, preview=False, key=None, dismissed=None):
    c = runner.Context(jira, RULES, 1, "AB", TODAY, NOW)
    c.preview, c.only_key, c.dismissed = preview, key, dismissed if dismissed is not None else {"items": {}}
    c.team = "m5r"
    return c


class CardTest(unittest.TestCase):
    def test_the_sla_card_one_row_per_ticket_with_evidence_and_no_people(self):
        j = FakeJira([raw("DOSD-135", slas={F_RES: clock(480, 915, True), F_FIRST: clock(8, 20, True)}, status="Open", prio="P4"),
                      raw("DOSD-9", itype="Query", slas={F_REST: clock(72, 80, True)}, links=[link("DOL4-1", "Technical Query", status="Work in progress")]),
                      raw("DOSD-8", slas={F_RES: clock(480, 10)})])
        c = ctx(j)
        items = runner.build_items("sla_breach_watch", c)
        self.assertEqual([i["key"] for i in items], ["DOSD-135:sla", "DOSD-9:sla"])
        self.assertEqual(items[0]["columns"], ["Key", "Type", "Priority", "Status", "SLA", "Time", "Due", "Linked development ticket"])
        r = items[0]["row"]
        self.assertEqual(r[1:4], ["Incident Request", "P4", "Open"])
        self.assertEqual(r[4], "!!Panamax Time to Resolution (elapsed); !!Panamax Time to First Responce (elapsed)")
        self.assertEqual(r[5], "435 h over the 480 h goal; 12 h over the 8 h goal")
        self.assertEqual(r[6], "Elapsed 74 d ago; Elapsed 74 d ago")             # the clock's breach time is 28 Sep 2026
        self.assertEqual(r[7], "none")
        self.assertIn("DOL4-1", items[1]["row"][7])
        self.assertIn("Technical Query, Work in progress", items[1]["row"][7])
        self.assertNotIn("assignee", json.dumps(items).lower())
        self.assertIn("3 open service desk tickets checked, 2 with a breached SLA", c.notes[0])
        self.assertIn("dismiss --team m5r --key sla_breach_watch:DOSD-135", c.notes[0])

    def test_no_breach_builds_no_card_but_the_run_report_says_how_many_were_checked(self):
        c = ctx(FakeJira([raw("D-1", slas={F_RES: clock(480, 10)})]))
        self.assertEqual(runner.build_items("sla_breach_watch", c), [])
        self.assertIn("1 open service desk tickets checked, 0 with a breached SLA", c.notes[0])

    def test_a_dismissed_ticket_is_left_out_except_in_a_preview(self):
        j = lambda: FakeJira([raw("D-1", slas={F_RES: clock(1, 5, True)})])  # noqa: E731
        d = {"items": {"sla_breach_watch:D-1": {"date": "2026-12-10", "reason": "known"}}}
        self.assertEqual(runner.build_items("sla_breach_watch", ctx(j(), dismissed=d)), [])
        self.assertEqual(len(runner.build_items("sla_breach_watch", ctx(j(), preview=True, dismissed=d))), 1)

    def test_one_ticket_runs_limit_the_search(self):
        j = FakeJira()
        runner.build_items("sla_breach_watch", ctx(j, key="DOSD-135"))
        self.assertIn('key = "DOSD-135"', j.queries[0])

    def test_the_closed_card_lists_the_open_development_ticket_and_its_status(self):
        j = FakeJira(closed_raw=[raw("MFSD-1", "Incident Request", "done", "Closed", links=[link("MFSL4-9", "Bug", status="Waiting For Agent")])])
        items = runner.build_items("closed_ticket_open_link", ctx(j))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["key"], "MFSD-1:closed_open_link")
        self.assertEqual(it["columns"], ["Key", "Type", "Closed on", "Linked ticket", "Its status"])
        self.assertEqual((it["row"][1], it["row"][2], it["row"][4]), ("Incident Request", "01 Dec 2026", "!!Waiting For Agent"))
        self.assertIn("MFSL4-9", it["row"][3])
        self.assertIn("Bug", it["row"][3])

    def test_wired_in_switched_off_for_the_scheduled_run_with_the_ladders(self):
        for job in ("sla_breach_watch", "closed_ticket_open_link"):
            self.assertIn(job, runner.SUPPORTED)
            self.assertIs(RULES["schedule"]["jobs"][job].get("enabled"), False)
            self.assertIn(job, teams_sender.JOB_NAMES)
        s, _ = teams_sender.stages_for("sla_breach_watch", RULES["schedule"]["jobs"]["sla_breach_watch"])
        self.assertEqual([(x["channel"], x["max_posts"]) for x in s], [("daily", 5), ("escalation", 4)])
        s, _ = teams_sender.stages_for("closed_ticket_open_link", RULES["schedule"]["jobs"]["closed_ticket_open_link"])
        self.assertEqual([(x["channel"], x["every_days"], x["max_posts"]) for x in s], [("weekly", 7, None)])

    def test_the_cards_group_into_one_post_per_job(self):
        j = FakeJira([raw("D-1", slas={F_RES: clock(1, 5, True)}), raw("D-2", slas={F_RES: clock(1, 6, True)})])
        posts = teams_sender.plan_posts(runner.build_items("sla_breach_watch", ctx(j)), RULES, {}, TODAY)
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(posts[0].rows), 2)


if __name__ == "__main__":
    unittest.main()
