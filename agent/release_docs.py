"""Release documentation compliance: after a Jira release is marked released, are the required documents in the
Confluence document index? Pure functions: matching, the day-by-day timeline, messages, the Excel and the state.
Nothing here calls Jira or Confluence (see agent/confluence.py and agent/jira.py) and nothing sends (see agent/notify.py).
Design: .claude/skills/release-documentation-compliance/SKILL.md."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from .checks import Finding, _waive
from .jira import Version

STATE_FILE = Path(__file__).resolve().parent.parent / "runs" / "release_doc_notifications.json"
RULE = "release_documents_missing"


@dataclass
class DocPage:
    id: str
    title: str
    type: str  # page | folder
    parent_id: str | None = None
    depth: int = 1


@dataclass
class DocResult:
    name: str
    group: str
    type: str
    status: str  # present | missing | empty
    evidence: str


@dataclass
class ReleaseDocs:
    version: str
    release_date: date
    days: int
    results: list[DocResult] = field(default_factory=list)

    @property
    def missing(self) -> list[DocResult]:
        return [r for r in self.results if r.status != "present"]


def norm(s: str) -> str:
    """Lower case, one dash style, single spaces: titles vary between releases."""
    return re.sub(r"\s+", " ", re.sub(r"[‐-―−]", "-", s or "").lower()).strip()


def _title_pattern(version: str, name: str) -> re.Pattern:
    v = re.escape(norm(version))
    alt = rf"^{v}\s*-\s*"  # '5.1.1 -' never matches '5.1.10 -': a digit cannot follow the version
    if name == "QA - App Security Reports":
        alt = rf"(^{v}\s*-\s*|\brelease {v}\s*\()"  # also 'Release 5.1.7 (App Sec - Non Compliance Report)'
    return re.compile(alt)


def _children_index(pages: list[DocPage]) -> dict[str, list[DocPage]]:
    out: dict[str, list[DocPage]] = {}
    for p in pages:
        out.setdefault(p.parent_id or "", []).append(p)
    return out


def _descendants(root_id: str, kids: dict[str, list[DocPage]]) -> list[DocPage]:
    out, stack = [], list(kids.get(root_id, []))
    while stack:
        p = stack.pop()
        out.append(p)
        stack.extend(kids.get(p.id, []))
    return out


def check_release_docs(version: Version, pages: list[DocPage], rules: dict, today: date,
                       chars: Callable[[str], int | None] = lambda _id: None) -> ReleaseDocs:
    """Match the required documents for one release. `pages` are all descendants of the index root.
    `chars(page_id)` returns the text length of a page, or None when it was not read (then the page counts as present)."""
    cfg = rules["release_documents"]
    root = cfg["index_root_id"]
    kids = _children_index(pages)
    top = {norm(p.title): p for p in kids.get(root, [])}
    out = ReleaseDocs(version.name, version.release_date, (today - version.release_date).days)
    for req in cfg["required"]:
        name, typ, group = req["name"], req["type"], req.get("group", "")
        item = top.get(norm(name))
        if item is None:
            out.results.append(DocResult(name, group, typ, "missing", "Required item not found under the index root: check the index"))
            continue
        below = _descendants(item.id, kids)
        if req.get("versioned", name != "Knowledge Base"):
            pat = _title_pattern(version.name, name)
            cands = [p for p in below if pat.search(norm(p.title))]
        else:  # not versioned (Knowledge Base): the item itself counts when it has children or content
            cands = [item] if below else ([item] if (chars(item.id) or 0) >= cfg["min_page_chars"] else [])
        if not cands:
            out.results.append(DocResult(name, group, typ, "missing", f"No page or folder titled '{version.name} - ...' under '{name}'"))
            continue
        good, note = [], ""
        for p in cands:
            if p.type == "folder":
                if kids.get(p.id):
                    good.append(p)
            else:
                n = chars(p.id)
                if n is None:
                    good.append(p)
                    note = " (content length not read)"
                elif n >= cfg["min_page_chars"]:
                    good.append(p)
        if good:
            out.results.append(DocResult(name, group, typ, "present", "; ".join(f"{p.title} [{p.id}]" for p in good) + note))
        else:
            out.results.append(DocResult(name, group, typ, "empty", "Found but empty: " + "; ".join(f"{p.title} [{p.id}]" for p in cands)))
    return out


def releases_to_check(versions: list[Version], rules: dict, today: date) -> list[Version]:
    """Released, not archived, dated, matching the name pattern, inside the lookback window."""
    cfg = rules["release_documents"]
    pat = re.compile(cfg["release_name_pattern"]) if cfg.get("release_name_pattern") else None
    return [v for v in versions
            if v.released and not v.archived and v.release_date and 0 <= (today - v.release_date).days <= cfg["lookback_days"]
            and (pat is None or pat.search(v.name))]


def decide(days: int, missing: int, cfg: dict, entry: dict | None) -> str:
    """none | compliant | reminder:<day> | escalate. `entry` holds what was already sent for this release.
    Reminders go out once per mark; the Excel goes out once, from the escalation day on."""
    entry = entry or {}
    if missing == 0:
        return "compliant"
    if days >= cfg["escalate_after_days"]:
        return "none" if entry.get("escalated") else "escalate"
    due = [m for m in sorted(cfg["reminder_days"]) if days >= m and m not in entry.get("reminders", [])]
    return f"reminder:{due[-1]}" if due else "none"


def findings(docs: list[ReleaseDocs], project: str, rules: dict, today: date) -> list[Finding]:
    cfg = rules["release_documents"]
    out = []
    for d in docs:
        if not d.missing:
            continue
        sev = "fail" if d.days >= cfg["escalate_after_days"] else "warn"
        names = ", ".join(f"{r.name} ({r.status})" for r in d.missing)
        out.append(_waive(Finding(RULE, sev, f"{project}:{d.version}",
                                  f"Release {d.version} (released {d.release_date.isoformat()}, {d.days} days ago): "
                                  f"{len(d.missing)} of {len(d.results)} documents not in place: {names}",
                                  "Add the missing documents under the index, or add a waiver with a reason and an end date"),
                          rules, today))
    return out


def load_state(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_state(state: dict, path: Path | None = None) -> None:
    path = path or STATE_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def mark_sent(state: dict, key: str, action: str, cfg: dict, today: date) -> None:
    """Record a send. A reminder also closes the earlier marks, so a late first run does not send both."""
    e = state.setdefault(key, {"reminders": [], "escalated": None})
    if action.startswith("reminder:"):
        day = int(action.split(":")[1])
        e["reminders"] = sorted(set(e["reminders"]) | {m for m in cfg["reminder_days"] if m <= day})
    elif action == "escalate":
        e["escalated"] = today.isoformat()


def reminder_message(team: str, project: str, d: ReleaseDocs, scrum_master: str, index_url: str = "") -> dict:
    lines = [f"Hi {scrum_master or 'Scrum Master'},", "",
             f"Release {d.version} of {project} (team {team}) was released on {d.release_date.isoformat()}, {d.days} days ago "
             f"(that date starts the clock). {len(d.missing)} of {len(d.results)} required documents are not in the document index yet:", ""]
    group = None
    for r in d.missing:
        if r.group != group:
            group = r.group
            lines.append(group + ":")
        lines.append(f"- {r.name} ({r.status})")
    if index_url:
        lines += ["", f"Index: {index_url}"]
    lines += ["", "On day 15 after the release date the list goes to the Compliance Officer and the Development Lead.",
              "Automated reminder from Agile Compliance Assistant."]
    return {"title": f"Release {d.version}: {len(d.missing)} document(s) missing", "text": "\n".join(lines)}


def escalation_message(team: str, project: str, d: ReleaseDocs, excel_name: str) -> dict:
    lines = [f"Release {d.version} of {project} (team {team}) was released on {d.release_date.isoformat()}, {d.days} days ago "
             "(that date starts the clock).",
             f"{len(d.missing)} of {len(d.results)} required documents are still missing after 15 days:", ""]
    lines += [f"- {r.name} ({r.status})" for r in d.missing]
    lines += ["", f"Status workbook: {excel_name}", "Automated message from Agile Compliance Assistant."]
    return {"title": f"Release {d.version}: documents still missing after 15 days", "text": "\n".join(lines)}


def build_workbook(docs: list[ReleaseDocs], project: str, index_url: str, path: Path) -> Path:
    """Three sheets: Summary, Missing documents, All documents."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    s = wb.active
    s.title = "Summary"
    s.append(["Release", "Release date", "Days since release", "Documents present", "Documents total"])
    for d in docs:
        s.append([d.version, d.release_date.isoformat(), d.days, len(d.results) - len(d.missing), len(d.results)])
    m = wb.create_sheet("Missing documents")
    m.append(["Release", "Group", "Document", "Type", "Status", "Days since release", "Index"])
    for d in docs:
        for r in d.missing:
            m.append([d.version, r.group, r.name, r.type, r.status, d.days, index_url])
    a = wb.create_sheet("All documents")
    a.append(["Release", "Group", "Document", "Type", "Status", "Evidence"])
    for d in docs:
        for r in d.results:
            a.append([d.version, r.group, r.name, r.type, r.status, r.evidence])
    for ws in wb.worksheets:
        for c in ws[1]:
            c.font = Font(bold=True)
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(60, max(12, max(len(str(c.value or "")) for c in col) + 2))
    path.parent.mkdir(exist_ok=True)
    wb.save(path)
    return path
