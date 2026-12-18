"""Offline demo of the release skills: a made-up Jira project (MF) with released and unreleased versions, a made-up Confluence document
index, and stand-ins for the message sender. Today is 2026-12-15."""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import demo_sprint  # noqa: F401  (points AGENT_PROJECT_ROOT at the sandbox copy when platform/ is not inside the project)
import yaml

import agent_bridge
from engine import Registry, parse
from impls import Context

TODAY = date(2026, 12, 15)
D = date.fromisoformat
REQUIRED = [("Network Architecture", "page"), ("Functional Architecture", "page"), ("High Level Design Document", "folder"),
            ("Low Level Design Documents", "folder"), ("Epic List", "page"), ("User Story List", "page"),
            ("QA - App Security Reports", "page"), ("Release Notes", "page"), ("User Manual", "page"), ("Knowledge Base", "page")]
# what each released version has in the index (everything else is present)
GAPS = {"5.1.10": {"missing": ["QA - App Security Reports", "User Manual"], "empty": ["Epic List", "High Level Design Document"]},
        "5.1.11": {"missing": ["Release Notes", "Low Level Design Documents"], "empty": []},
        "5.1.12": {"missing": ["Network Architecture", "Epic List", "User Manual"], "empty": []}}
VERSIONS = [("5.1.7", True, "2026-09-01"), ("5.1.8", True, "2026-11-20"), ("5.1.8-Patch1", True, "2026-12-02"), ("5.1.10", True, "2026-11-28"),
            ("5.1.11", True, "2026-12-01"), ("5.1.12", True, "2026-12-10"), ("5.2.0", False, "2026-12-05"), ("5.2.1", False, "2026-12-14"),
            ("5.0.9", False, "2026-12-08")]


def versions(project="MF", only=None):
    jira = agent_bridge.agent()[2]
    return [jira.Version(str(i), n, project, rel, False, D(d)) for i, (n, rel, d) in enumerate(VERSIONS, 1) if only is None or n in only]


def index_pages():
    """(pages as the project's DocPage objects, a function from page id to its text length)."""
    rd = agent_bridge.module("release_docs")
    pages, chars, nid = [], {}, [1000]
    root = "100"

    def add(title, typ, parent, n=500):
        nid[0] += 1
        pid = str(nid[0])
        pages.append(rd.DocPage(pid, title, typ, parent, 1))
        chars[pid] = n
        return pid
    for i, (name, typ) in enumerate(REQUIRED):
        top = str(101 + i)
        pages.append(rd.DocPage(top, name, typ, root, 1))
        chars[top] = 500
        if name == "Knowledge Base":
            add("AdminPanel", "page", top)
            add("Fundamentals And Setup", "page", top)
            continue
        for v in ("5.1.8", "5.1.10", "5.1.11", "5.1.12"):
            gap = GAPS.get(v, {})
            if name in gap.get("missing", []):
                continue
            title = f"{v} - {name}"
            if typ == "folder":
                f = add(title, "folder", top)
                if name not in gap.get("empty", []):
                    add(f"{v} - {name} index", "page", f)
            else:
                add(title, "page", top, 40 if name in gap.get("empty", []) else 500)
    return pages, chars


class Stand:
    def __init__(self, project="MF", only=None, fail_after=None, index_error=None, empty_index=False):
        self.project, self.only, self.sent, self.fail_after, self.index_error, self.empty_index = project, only, [], fail_after, index_error, empty_index
        self.pages, self.chars = index_pages()
        self.state = {}

    def versions(self, project):
        return versions(project, self.only)

    def index(self, rules):
        if self.index_error:
            raise self.index_error
        return [] if self.empty_index else self.pages

    def send(self, kind, message, roles, attachment):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise RuntimeError("the webhook refused the message")
        self.sent.append({"kind": kind, "title": message.get("title"), "text": message.get("text"), "roles": roles, "attachment": attachment})
        return "sent"

    def get_state(self, name):
        return self.state.setdefault(name, {})

    def save_state(self, name, st):
        self.state[name] = st


def build(name, stand=None, today=TODAY, tweak=None, reports_dir=None):
    reg = Registry()
    bp, errs = parse(yaml.safe_load(open(os.path.join(HERE, "blueprints", name + ".yaml"), encoding="utf-8")))
    assert not errs, errs
    if tweak:
        tweak(bp)
    stand = stand or Stand()
    ctx = Context(registry=reg, rules_path=os.path.join(HERE, "settings", "demo_release_rules.yaml"), fetch_versions_fn=stand.versions,
                  fetch_index_fn=stand.index, page_chars_fn=lambda i: stand.chars.get(i), index_url_fn=lambda r: "https://example.atlassian.net/wiki/spaces/DOC/folder/100",
                  notice_state_fn=stand.get_state, save_notice_state_fn=stand.save_state, send_notice_fn=stand.send,
                  reports_dir=reports_dir or tempfile.mkdtemp(), today_fn=lambda: today, now_fn=lambda: f"{today.isoformat()}T09:00:00+00:00")
    return reg, bp, ctx, {"stand": stand}


def build_docs(**kw):
    return build("release_documentation_compliance", **kw)


def build_overdue(**kw):
    return build("release_overdue_watch", **kw)
