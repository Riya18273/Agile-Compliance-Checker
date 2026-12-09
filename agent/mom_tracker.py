"""MOM action item tracker: the open action items in the team's minutes of meeting (refinement, show and tell, retro) as one weekly reminder.
The meeting notes use the Confluence meeting-notes template, which has an "Action items" section. An item is read from there as:
  - a Confluence task (a check box): open until it is ticked. Its owner is the person mentioned in it, its due date is the date set on it.
  - a plain bullet: it cannot be ticked, so it counts as open while the meeting is recent. Its owner is the person mentioned in it, if any.
The owner and the due date are shown when the notes mention them, and as 'Not mentioned' otherwise. An owner is a person mentioned in the item or, failing that,
a person on the meeting page whose first name appears in the item (for example 'Ronak to confirm'); a due date is the date set on the item. Nothing else is guessed.
Reads are GET requests only; nothing is written to Confluence. The item text, the owner and the date are shown as written in the notes: this tracker lists
who an item was given to, it never counts, scores or ranks people."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

NOT_MENTIONED = "Not mentioned"
_TITLE_DATE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})")


@dataclass
class ActionItem:
    text: str
    done: bool | None                 # True or False for a task, None for a plain bullet (no status)
    owners: list[str] = field(default_factory=list)    # Atlassian account ids of the people mentioned
    due: date | None = None
    kind: str = "list"                # task | list


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def _clean(node) -> tuple[str, list[str], date | None]:
    """The text of an item without mentions and dates, the account ids mentioned and the first date in it."""
    owners = [u.get("ri:account-id") for u in node.find_all("ri:user") if u.get("ri:account-id")]
    due = next((d for d in (_date(t.get("datetime")) for t in node.find_all("time")) if d), None)
    for t in node.find_all(["ac:link", "time"]):
        t.decompose()
    return " ".join(node.get_text(" ", strip=True).split()), list(dict.fromkeys(owners)), due


def parse_action_items(html: str) -> list[ActionItem]:
    """The items under the 'Action items' heading, up to the next heading. Empty bullets and tasks are skipped."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    head = next((h for h in soup.find_all(["h1", "h2", "h3", "h4"]) if "action item" in h.get_text(" ", strip=True).lower()), None)
    if head is None:
        return []
    out: list[ActionItem] = []
    for sib in head.find_next_siblings():
        if sib.name in ("h1", "h2", "h3", "h4"):
            break
        for task in sib.find_all("ac:task"):
            status = task.find("ac:task-status")
            body = task.find("ac:task-body")
            text, owners, due = _clean(body) if body else ("", [], None)
            if text:
                out.append(ActionItem(text, (status.get_text(strip=True).lower() == "complete") if status else False, owners, due, "task"))
        for li in sib.find_all("li"):
            if li.find_parent("ac:task") or li.find("li"):          # a task's own list, or a parent bullet: the inner bullets are the items
                continue
            text, owners, due = _clean(li)
            if text:
                out.append(ActionItem(text, None, owners, due, "list"))
    return out


def meeting_date(html: str, title: str = "", when: date | None = None) -> date | None:
    """The date of the meeting: the date at the start of the title, else the first date in the notes (the Date section), else the last edit."""
    m = _TITLE_DATE.match(title or "")
    if m:
        d = _date("-".join(m.groups()))
        if d:
            return d
    from bs4 import BeautifulSoup
    t = BeautifulSoup(html or "", "html.parser").find("time")
    return (_date(t.get("datetime")) if t else None) or when


def category_of(folder_title: str, categories: dict) -> str | None:
    """The category whose words appear in the folder's title (case ignored), or None."""
    low = (folder_title or "").lower()
    for name, words in categories.items():
        if any(w.lower() in low for w in words):
            return name
    return None


def load_pages(cfg: dict, today: date, preview: bool = False, only: str | None = None) -> list[dict]:
    """The meeting pages under the MOM page or folder, with their text (read only). A page whose title starts with a date older than the lookback is not read.
    A preview ignores the lookback and takes the newest few pages of each category, so something can be shown for a quiet team."""
    from . import confluence
    if not cfg.get("root_id"):
        raise ValueError("mom_tracker.root_id is not set")
    cats = cfg.get("categories") or {}
    tree = confluence.descendants(str(cfg["root_id"]), cfg.get("root_type", "page"), cfg.get("depth", 3))
    folders = {str(r["id"]): category_of(r.get("title", ""), cats) for r in tree if r.get("type") == "folder"}
    for r in tree:                                              # a category can also be a page with children
        if r.get("type") == "page" and category_of(r.get("title", ""), cats) and str(r["id"]) not in folders:
            folders[str(r["id"])] = category_of(r.get("title", ""), cats)
    cutoff = today - timedelta(days=cfg.get("lookback_days", 90))
    per_cat: dict[str, list[dict]] = {}
    folders = {k: v for k, v in folders.items() if v and (only is None or v == only)}     # `only`: read just one category
    for r in tree:
        cat = folders.get(str(r.get("parentId")))
        if r.get("type") != "page" or not cat:
            continue
        m = _TITLE_DATE.match(r.get("title", ""))
        d = _date("-".join(m.groups())) if m else None
        if d and d < cutoff and not preview:
            continue
        per_cat.setdefault(cat, []).append({"id": str(r["id"]), "title": r.get("title", ""), "category": cat, "dated": d})
    pages = []
    for cat, items in per_cat.items():
        items.sort(key=lambda p: (p["dated"] or date.min, p["title"]), reverse=True)
        for p in (items[: cfg.get("preview_pages_per_category", 2)] if preview else items):
            data = confluence._get(f"/rest/api/content/{p['id']}", {"expand": "body.storage,version"})
            when = _date(((data.get("version") or {}).get("when")))
            pages.append({**p, "html": data["body"]["storage"]["value"], "when": when})
    return pages


def clean_name(name: str | None) -> str | None:
    """A display name as people write it: without a leading employee number ('1325 - ') and without a trailing '(Unlicensed)' or similar."""
    if not name:
        return None
    name = re.sub(r"^\s*\d+\s*[-:]\s*", "", name)
    name = re.sub(r"\s*\((?:unlicensed|deactivated|inactive)\)\s*$", "", name, flags=re.I)
    return " ".join(name.split()) or None


def page_people(html: str) -> list[str]:
    """Every account mentioned anywhere on the page (the Participants section and the items): the people who were in the meeting."""
    from bs4 import BeautifulSoup
    ids = [u.get("ri:account-id") for u in BeautifulSoup(html or "", "html.parser").find_all("ri:user") if u.get("ri:account-id")]
    return list(dict.fromkeys(ids))


def named_in_text(text: str, people: list[str]) -> list[str]:
    """The people (full names) whose first name appears as a whole word in the item, for example 'Ronak to confirm'. Only people who are on the meeting page are
    considered, and a first name shared by two of them is skipped, because it cannot tell which one is meant."""
    firsts: dict[str, list[str]] = {}
    for full in people:
        tok = full.split()[0].lower() if full.split() else ""
        if len(tok) >= 3:
            firsts.setdefault(tok, []).append(full)
    out = []
    for tok, fulls in firsts.items():
        if len(fulls) == 1 and re.search(r"(?<![A-Za-z])" + re.escape(tok) + r"(?![A-Za-z])", text, re.I):
            out.append(fulls[0])
    return out


def rows_for(pages: list[dict], today: date, cfg: dict, name_of, preview: bool = False) -> list[dict]:
    """The open items as rows: category, meeting, owner, due, overdue. Items of meetings older than `lookback_days` are left out (a preview keeps them).
    `name_of(account_id)` gives a display name or None. Sorted: overdue first, then the nearest due date, then the newest meeting."""
    lookback = cfg.get("lookback_days", 90)
    rows = []
    for p in pages:
        held = meeting_date(p["html"], p["title"], p.get("when"))
        if held and (today - held).days > lookback and not preview:
            continue
        people = [n for n in (clean_name(name_of(o)) for o in page_people(p["html"])) if n]
        for it in parse_action_items(p["html"]):
            if it.done:
                continue
            names = [n for n in (clean_name(name_of(o)) for o in it.owners) if n] or named_in_text(it.text, people)
            rows.append({"category": p["category"], "meeting": p["title"], "meeting_id": p["id"], "held": held, "text": it.text, "kind": it.kind,
                         "owner": ", ".join(names) if names else NOT_MENTIONED, "due": it.due, "overdue": bool(it.due and it.due < today)})
    rows.sort(key=lambda r: (not r["overdue"], r["due"] or date.max, -(r["held"] or date.min).toordinal()))
    return rows
