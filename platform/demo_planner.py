"""Offline demo of the quarterly release planner blueprint.

Sample data and stand-in services (Jira read, Teams send, model text, Jira write) so the
graph can run without credentials. The model nodes use a template stand-in here; the
trace records the model each role would resolve to.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import yaml

from engine import Registry, parse
from impls import Context


def S(id, title, epic, points, rank, blocked_by=(), links=(), labels=(), status="open",
      dor_ok=True, dor_reason="", criteria=True, tests=("TCC", "TCE")):
    return {"id": id, "title": title, "epic": epic, "points": points, "rank": rank,
            "blocked_by": list(blocked_by), "links": list(links), "labels": list(labels),
            "status": status, "dor_ok": dor_ok, "dor_reason": dor_reason,
            "criteria": criteria, "tests": list(tests)}


STORIES = [
    # already delivered (settle dependencies and epic totals)
    S("MF-090", "Wallet creation", "Wallet top-up", 5, 0, status="released"),
    S("MF-091", "Wallet balance enquiry", "Wallet top-up", 3, 0, status="done"),
    # Wallet top-up (complete)
    S("MF-101", "Agent adds e-money with an OTP", "Wallet top-up", 5, 1, blocked_by=["MF-090"]),
    S("MF-102", "Top-up limit validation", "Wallet top-up", 3, 2, blocked_by=["MF-101"]),
    S("MF-103", "Top-up receipt to customer", "Wallet top-up", 5, 3, blocked_by=["MF-101"]),
    S("MF-104", "Top-up reversal request", "Wallet top-up", 3, 4, blocked_by=["MF-101"]),
    # Agent onboarding (complete)
    S("MF-110", "Agent KYC capture", "Agent onboarding", 8, 5),
    S("MF-111", "Agent approval workflow", "Agent onboarding", 5, 6, blocked_by=["MF-110"]),
    S("MF-112", "Agent profile edit", "Agent onboarding", 3, 7),
    # Merchant payments (slice-1 is the MVP, slice-2 follows)
    S("MF-120", "Merchant QR payment", "Merchant payments", 8, 8, labels=["slice-1"]),
    S("MF-121", "Merchant refund", "Merchant payments", 5, 9, blocked_by=["MF-120"], labels=["slice-1"]),
    S("MF-122", "Merchant settlement report", "Merchant payments", 8, 40, blocked_by=["MF-121"], labels=["slice-2"]),
    S("MF-123", "Merchant settlement export", "Merchant payments", 8, 42, blocked_by=["MF-122"], labels=["slice-2"]),
    # Cross-border remittance
    S("MF-130", "Remittance quote", "Cross-border remittance", 8, 10),
    S("MF-131", "Remittance send", "Cross-border remittance", 8, 11, blocked_by=["MF-130"]),
    S("MF-132", "Remittance status tracking", "Cross-border remittance", 5, 12, blocked_by=["MF-131"]),
    S("MF-133", "Remittance compliance screening", "Cross-border remittance", 8, 13, blocked_by=["MF-130"]),
    S("MF-134", "Remittance payout confirmation", "Cross-border remittance", 5, 14, blocked_by=["MF-131", "MF-133"]),
    # Reporting (too big to finish: gets cut by the coverage check)
    S("MF-140", "Statement export", "Reporting", 3, 15, blocked_by=["MF-199"]),
    S("MF-141", "Daily transaction report", "Reporting", 5, 16),
    S("MF-142", "Float position report", "Reporting", 8, 17),
    S("MF-143", "Commission report", "Reporting", 5, 18),
    S("MF-144", "Reconciliation report", "Reporting", 8, 19),
    # Checks that should fire
    S("MF-150", "[Backend] Bill-pay API", "Bill payments", 5, 20, links=["MF-151"]),
    S("MF-151", "[Front] Bill-pay screen", "Bill payments", 5, 41, links=["MF-150"]),
    S("MF-152", "[Mobile] Biometric login", "Security", 3, 21),
    S("MF-160", "Audit log view", "Audit trail", 3, 22, tests=("TCC",)),
    S("MF-161", "[NO-QA] Config toggle for limits", "Platform config", 2, 23, criteria=False, tests=()),
    # Not ready, unestimated
    S("MF-199", "Statement data service", "Reporting", 5, 14, dor_ok=False, dor_reason="no acceptance criteria"),
    S("MF-180", "Dispute handling", "Disputes", None, 24),
    # Enablers
    S("MF-170", "Upgrade Kafka cluster", None, 5, 30, labels=["enabler"]),
    S("MF-171", "Refactor test automation suite", None, 8, 31, labels=["enabler"]),
]

VELOCITY = [20, 23, 21]


def load_settings():
    return yaml.safe_load(open(os.path.join(HERE, "settings", "team_demo.yaml"), encoding="utf-8"))


def make_services(sent_log, jira_log, model_log):
    def collect(state):
        return {"stories": STORIES, "velocity_history": VELOCITY}

    def send(payload, revision, body):
        rec = {"to": "Product Owner (Teams)" if payload == "release_plan" else "PO and Scrum Master (Teams)",
               "at": "2026-12-15T09:00:00+00:00", "dry_run": True}
        sent_log.append((payload, revision))
        return rec

    def summarize(model, target, state):
        model_log.append((target, model))
        if target == "scope_summary":
            p = state["plan"]
            epics = ", ".join(e["epic"] for e in p["scope_by_epic"])
            return (f"{p['release']} runs {p['start']} to {p['end']} in {p['sprints']} sprints with {p['points']} points "
                    f"against {p['capacity']} capacity ({p['headroom']} spare). Scope covers {epics}. "
                    f"{len(p['moved_out'])} stories were moved out by the checks.")
        by = {s["id"]: s for s in state["stories"]}
        goals = {}
        for row in state["sprint_plan"]["rows"]:
            epics = []
            for sid in row["stories"]:
                e = by[sid].get("epic") or "platform work"
                if e not in epics:
                    epics.append(e)
            goals[str(row["n"])] = ("Deliver " + ", ".join(epics[:2])) if epics else "No stories planned"
        return goals

    def jira(release, sprint_plan):
        jira_log.append(release["name"])
        return {"release": release["name"], "sprints_created": len(sprint_plan["rows"]), "dry_run": True}

    return dict(collect_fn=collect, send_fn=send, llm_fn=summarize, jira_release_fn=jira)


def build(quarter="2027-Q1", settings=None):
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", "quarterly_release_planner.yaml"), encoding="utf-8")))
    assert not errs, errs
    sent, jira, models = [], [], []
    ctx = Context(registry=reg, settings=settings or load_settings(), now_fn=lambda: "2026-12-15T09:00:00+00:00",
                  **make_services(sent, jira, models))
    return reg, bp, ctx, {"sent": sent, "jira": jira, "models": models}
