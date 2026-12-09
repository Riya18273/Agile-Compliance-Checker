"""Microsoft Teams Adaptive Card for a release plan: tables for the release summary, the scope by feature, the
provisional sprints and the decisions the Product Owner must make. Pure functions: nothing is sent from here.
Sending is a separate, approved step (webhook URL from the environment, dry run first)."""
from __future__ import annotations

from datetime import date

CARD_SIZE_LIMIT = 28000  # a Teams message carries about 28 KB; stay under it
STATUS_COLOR = {"Complete": "Good", "Working increment": "Warning"}


def _d(d: date) -> str:
    return "%d %s %d" % (d.day, d.strftime("%b"), d.year)


def _short(d: date) -> str:
    return "%d %s" % (d.day, d.strftime("%b"))


def _cell(text, **kw) -> dict:
    """A table cell. A value that starts with '!!' is highlighted (bold, in the attention colour): the marker is not shown."""
    text = str(text)
    if text.startswith("!!"):
        text, kw = text[2:], {"color": "Attention", "weight": "Bolder", **kw}
    return {"type": "TableCell", "items": [{"type": "TextBlock", "text": text, "wrap": True, **kw}]}


def _table(header: list[str], rows: list[list], widths: list[int], colors: dict | None = None) -> dict:
    """colors: {column index: function(value) -> TextBlock color or None}"""
    colors = colors or {}
    out = [{"type": "TableRow", "cells": [_cell(h, weight="Bolder") for h in header]}]
    for r in rows:
        cells = []
        for i, v in enumerate(r):
            kw = {}
            c = colors[i](v) if i in colors else None
            if c:
                kw = {"color": c, "weight": "Bolder"}
            cells.append(_cell(v, **kw))
        out.append({"type": "TableRow", "cells": cells})
    return {"type": "Table", "showGridLines": True, "firstRowAsHeaders": True,
            "columns": [{"width": w} for w in widths], "rows": out}


def _text(text, **kw) -> dict:
    return {"type": "TextBlock", "text": text, "wrap": True, **kw}


def release_card(plan: dict, features: dict, title: str, decisions: list[str], approval_buttons: bool = False,
                 status: str = "Draft for Product Owner approval. The sprint plan is provisional until you approve. Nothing is in Jira.") -> dict:
    """Build the card from a plan made by release_plan.plan_release. `features` maps a feature name to
    {"stories": [ids], "deferred": [text], "works": text}."""
    cap = plan["capacity"]
    points = {s.id: s.points for s in plan["selected"]}
    cov = {c["feature"]: c for c in plan["coverage"]}
    hard = plan["hardening"]
    used = max(plan["sprint_of"].values()) if plan["sprint_of"] else 0

    summary = [
        ["Release", plan["name"]],
        ["Start date", _d(plan["start"])],
        ["End date", _d(plan["end"])],
        ["Sprints", "%d of %d days (%s to %s); the scope needs %d" % (
            len(plan["sprints"]), (plan["sprints"][0]["end"] - plan["sprints"][0]["start"]).days + 1,
            _short(plan["sprints"][0]["start"]), _short(plan["sprints"][-1]["end"]), used)],
        ["Hardening window", ("%s to %s (%d days)" % (_short(hard["start"]), _short(hard["end"]), hard["days"])) if hard else "none"],
        ["Estimated story points", "%d (suggested)" % plan["points"]],
        ["Capacity", "%d points (velocity %g, %d%% buffer%s)" % (
            cap["release_product"], cap["velocity"], cap["buffer_pct"],
            (", %d%% for operational work" % cap["enabler_pct"]) if cap["enabler_pct"] else "")],
        ["Headroom", "%d points" % plan["headroom"]],
    ]
    scope = []
    for name, f in features.items():
        c = cov[name]
        scope.append([name, "%d of %d" % (c["in_release"], c["total"]), sum(points.get(i, 0) for i in f["stories"]), c["status"],
                      f["works"] + ((" (deferred: " + "; ".join(f["deferred"]) + ")") if f.get("deferred") else "")])
    sprints = [[p["sprint"], "%s to %s" % (_short(p["start"]), _short(p["end"])), p["points"], ", ".join(p["stories"]) or "free"]
               for p in plan["sprints"]]

    body = [
        _text(title, weight="Bolder", size="Medium"),
        _text(status, isSubtle=True),
        _text("Release", weight="Bolder", spacing="Medium"),
        _table(["Item", "Value"], summary, [2, 5]),
        _text("Scope: %d stories, %d points" % (len(plan["selected"]), plan["points"]), weight="Bolder", spacing="Medium"),
        _table(["Feature", "Stories", "Points", "Status", "What works after the release"], scope, [3, 1, 1, 2, 6],
               {3: lambda v: STATUS_COLOR.get(v, "Attention")}),
        _text("Provisional sprints", weight="Bolder", spacing="Medium"),
        _table(["Sprint", "Dates", "Points", "Stories"], sprints, [1, 2, 1, 6]),
        _text("Decisions for the Product Owner", weight="Bolder", spacing="Medium"),
    ] + [_text("%d. %s" % (i, d)) for i, d in enumerate(decisions, 1)]

    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.5", "body": body}
    if approval_buttons:
        card["actions"] = [
            {"type": "Action.Submit", "title": "Approve release plan", "style": "positive",
             "data": {"decision": "approve", "release": plan["name"], "points": plan["points"]}},
            {"type": "Action.Submit", "title": "Request changes", "style": "destructive",
             "data": {"decision": "changes", "release": plan["name"]}},
        ]
    return card


def message(card: dict) -> dict:
    """The body a Teams Workflows webhook expects."""
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}]}


def size_ok(msg: dict, limit: int = CARD_SIZE_LIMIT) -> bool:
    import json
    return len(json.dumps(msg, separators=(",", ":")).encode("utf-8")) <= limit
