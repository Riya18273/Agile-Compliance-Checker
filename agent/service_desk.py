"""Service desk watch. Pure functions over raw Jira issues (read only); the Jira call is JiraClient.search and the cards are built in runner.py.
  1. SLA elapsed, ticket not closed: an open Incident Request, Service Request or Query whose Jira SLA clock has breached (or is nearly out of time).
  2. Closed, but the linked development ticket is not: a support ticket closed while the Bug (for an incident), Technical Task (service request) or
     Technical Query (query) that it is linked to is still open. The pairs come from the rules; the link type does not matter (the live site uses Blocks,
     Problem/Incident and Relates for the three pairs).
A ticket is open until its resolution is set (the team's rule: a status such as "Waiting For Agent" is still open); it is closed once it has a resolution.
The SLA state is read from Jira's own SLA clock (ongoingCycle); a deadline is never recalculated here. No person is read or shown."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .jira import parse_dt

DEFAULTS = {
    "projects": ["MFSD", "DOSD"],
    "types": ["Incident Request", "Service Request", "Query"],
    "sla_fields": [{"field": "customfield_10081", "name": "Time to resolution"},
                   {"field": "customfield_10136", "name": "Time to first response"},
                   {"field": "customfield_10105", "name": "Time to restore"}],
    "at_risk_pct": 20,
    "highlight_today": True,      # an SLA that is due today or elapsed today is listed first, highlighted, with the time
    "pairs": {"Incident Request": "Bug", "Service Request": "Technical Task", "Query": "Technical Query"},
    "closed_lookback_days": 30,
    "max_rows": 10,
}
BASE_FIELDS = ["summary", "issuetype", "status", "priority", "created", "issuelinks", "resolution", "resolutiondate", "project"]


@dataclass
class Sla:
    name: str
    breached: bool
    paused: bool
    goal_h: float | None
    elapsed_h: float | None
    remaining_h: float | None            # negative when the goal has passed
    breach_time: datetime | None


@dataclass
class Ticket:
    key: str
    type: str
    status: str
    status_category: str                 # new | indeterminate | done (shown for information: open or closed is decided by the resolution)
    priority: str
    project: str
    created: datetime | None
    closed: datetime | None              # the resolution date: when the ticket was closed
    resolved: bool = False               # the resolution is set: the ticket is closed
    slas: list[Sla] = field(default_factory=list)
    links: list[dict] = field(default_factory=list)   # {type, key, issue_type, status, status_category, resolved}; resolved is None until looked up


def config(rules: dict) -> dict:
    return {**DEFAULTS, **(rules.get("service_desk") or {})}


def _q(name: str) -> str:
    return '"%s"' % str(name).replace('"', "")


def jql(cfg: dict, closed: bool, today: date, key: str | None = None) -> str:
    """Open tickets (not done), or tickets closed within the look-back window. Read only: a search."""
    base = "project in (%s) AND issuetype in (%s)" % (", ".join(_q(p) for p in cfg["projects"]), ", ".join(_q(t) for t in cfg["types"]))
    if closed:
        base += " AND resolution is not EMPTY AND resolutiondate >= \"%s\"" % (today - timedelta(days=int(cfg["closed_lookback_days"]))).isoformat()
    else:
        base += " AND resolution is EMPTY"
    if key:
        base += " AND key = %s" % _q(key)
    return base + " ORDER BY created ASC"


def fields(cfg: dict) -> list[str]:
    return BASE_FIELDS + [s["field"] for s in cfg["sla_fields"]]


def _hours(v) -> float | None:
    ms = v.get("millis") if isinstance(v, dict) else None
    return round(ms / 3600000, 1) if isinstance(ms, (int, float)) else None


def parse_sla(name: str, value) -> Sla | None:
    """The running clock of one SLA field, or None when the ticket has no running clock for it (no value, or only finished clocks)."""
    cycle = value.get("ongoingCycle") if isinstance(value, dict) else None
    if not isinstance(cycle, dict):
        return None
    bt = cycle.get("breachTime")
    when = parse_dt((bt.get("iso8601") or bt.get("jira")) if isinstance(bt, dict) else None)
    return Sla(name, bool(cycle.get("breached")), bool(cycle.get("paused")), _hours(cycle.get("goalDuration")), _hours(cycle.get("elapsedTime")),
               _hours(cycle.get("remainingTime")), when)


def parse_links(raw_links: list[dict]) -> list[dict]:
    out = []
    for l in raw_links or []:
        o = l.get("outwardIssue") or l.get("inwardIssue")
        if not o:
            continue
        f = o.get("fields") or {}
        st = f.get("status") or {}
        out.append({"type": (l.get("type") or {}).get("name", ""), "key": o["key"], "issue_type": (f.get("issuetype") or {}).get("name", ""),
                    "status": st.get("name", ""), "status_category": (st.get("statusCategory") or {}).get("key", ""), "resolved": None})
    return out


def parse_ticket(raw: dict, cfg: dict) -> Ticket:
    f = raw.get("fields") or {}
    st = f.get("status") or {}
    slas = [s for s in (parse_sla(c["name"], f.get(c["field"])) for c in cfg["sla_fields"]) if s]
    return Ticket(raw["key"], (f.get("issuetype") or {}).get("name", ""), st.get("name", ""), (st.get("statusCategory") or {}).get("key", ""),
                  (f.get("priority") or {}).get("name", ""), (f.get("project") or {}).get("key", raw["key"].split("-")[0]), parse_dt(f.get("created")),
                  parse_dt(f.get("resolutiondate")), resolved=bool(f.get("resolution")), slas=slas, links=parse_links(f.get("issuelinks")))


def paired_links(t: Ticket, cfg: dict) -> list[dict]:
    """The links of this ticket whose other end is the development ticket type paired with its type (any link type)."""
    want = {k.lower(): v.lower() for k, v in (cfg.get("pairs") or {}).items()}.get(t.type.lower())
    return [l for l in t.links if want and l["issue_type"].lower() == want]


def is_open_link(l: dict) -> bool:
    """A linked ticket is open until its resolution is set. When the resolution was not looked up, its status category stands in."""
    return (l["status_category"] != "done") if l.get("resolved") is None else not l["resolved"]


def resolve_links(search, tickets: list[Ticket], cfg: dict) -> None:
    """Fill in `resolved` on the paired development links: one read-only search per 100 linked tickets for their resolution. The Jira link object does not carry it.
    A ticket the search does not return keeps resolved = None (the status category stands in)."""
    keys = sorted({l["key"] for t in tickets for l in paired_links(t, cfg)})
    found: dict[str, bool] = {}
    for i in range(0, len(keys), 100):
        for r in search("key in (%s)" % ", ".join(_q(k) for k in keys[i:i + 100]), ["resolution"], 100):
            found[r["key"]] = bool((r.get("fields") or {}).get("resolution"))
    for t in tickets:
        for l in t.links:
            if l["key"] in found:
                l["resolved"] = found[l["key"]]


def due_today(s: Sla, today: date | None) -> bool:
    """The running clock reaches its goal today (and has not breached yet, and is not paused). The time is Jira's breach time as returned."""
    return bool(today and s.breach_time and not s.breached and not s.paused and s.breach_time.date() == today)


def elapsed_today(s: Sla, today: date | None) -> bool:
    return bool(today and s.breached and s.breach_time and s.breach_time.date() == today)


def when_text(s: Sla, today: date | None) -> str:
    """When the clock reaches or reached its goal: highlighted (!!) when that is today."""
    d = s.breach_time
    if not d:
        return "?"
    if s.breached:
        if elapsed_today(s, today):
            return f"!!Elapsed today {d:%H:%M}"
        days = (today - d.date()).days if today else 0
        return f"Elapsed {days} d ago" if days > 0 else f"Elapsed {d:%d %b %H:%M}"
    return f"!!Due today {d:%H:%M}" if due_today(s, today) else f"Due {d:%d %b %H:%M}"


def sla_rows(tickets: list[Ticket], cfg: dict, today: date | None = None) -> list[dict]:
    """Open tickets with an SLA that is elapsed or nearly out of time. Rows with an SLA due today or elapsed today come first (highlight_today), then breached ones
    (the longest past the goal first), then those at risk. Each row: ticket, breached SLAs, at-risk SLAs (including those due today), development links, today.
    A paused clock that has not breached is left alone. A ticket with no running SLA clock is not listed (unknown is not a breach)."""
    types = {t.lower() for t in cfg["types"]}
    today = today if cfg.get("highlight_today", True) else None
    out = []
    for t in tickets:
        if t.resolved or t.type.lower() not in types:
            continue
        late = [s for s in t.slas if s.breached]
        risk = [s for s in t.slas if not s.breached and not s.paused and (due_today(s, today) or (s.goal_h and s.remaining_h is not None
                and s.remaining_h / s.goal_h * 100 < cfg["at_risk_pct"]))]
        if late or risk:
            hot = any(elapsed_today(s, today) for s in late) or any(due_today(s, today) for s in risk)
            out.append({"ticket": t, "breached": late, "at_risk": risk, "dev": paired_links(t, cfg), "today": hot})
    over = lambda r: max([-(s.remaining_h or 0) for s in r["breached"]] or [0])  # noqa: E731
    return sorted(out, key=lambda r: (0 if r["today"] else 1, 0 if r["breached"] else 1, -over(r), r["ticket"].key))


def closed_rows(tickets: list[Ticket], cfg: dict, today: date) -> list[dict]:
    """Tickets closed (resolution set) within the look-back window while a paired development ticket has no resolution. Each row: ticket, the open development links."""
    types = {t.lower() for t in cfg["types"]}
    since = today - timedelta(days=int(cfg["closed_lookback_days"]))
    out = []
    for t in tickets:
        if not t.resolved or t.type.lower() not in types or not t.closed or t.closed.date() < since:
            continue
        open_links = [l for l in paired_links(t, cfg) if is_open_link(l)]
        if open_links:
            out.append({"ticket": t, "open": open_links})
    return sorted(out, key=lambda r: (r["ticket"].closed, r["ticket"].key))


def hours(h: float | None) -> str:
    return "?" if h is None else f"{h:g} h"


def sla_evidence(s: Sla) -> str:
    """The numbers behind one SLA row, quoted from Jira's clock."""
    if s.breached:
        over = -s.remaining_h if s.remaining_h is not None else None
        return f"{s.name}: {hours(over) if over is not None else '?'} over the {hours(s.goal_h)} goal" + (f" (due {s.breach_time:%d %b %Y %H:%M})" if s.breach_time else "")
    return f"{s.name}: {hours(s.remaining_h)} left of the {hours(s.goal_h)} goal"
