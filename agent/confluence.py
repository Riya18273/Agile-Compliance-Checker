"""Minimal Confluence Cloud reader. Credentials come from environment variables:
CONFLUENCE_BASE_URL (e.g. https://yourco.atlassian.net/wiki), CONFLUENCE_EMAIL,
CONFLUENCE_API_TOKEN. Never hard-code them."""
from __future__ import annotations

import os

from .retry import get_json


def _get(path: str, params: dict | None = None, attempts: int = 3) -> dict:
    """Read-only GET with retries (see agent/retry.py)."""
    base = os.environ["CONFLUENCE_BASE_URL"].rstrip("/")
    auth = (os.environ["CONFLUENCE_EMAIL"], os.environ["CONFLUENCE_API_TOKEN"])
    return get_json(base + path, params=params, auth=auth, attempts=attempts, label=f"Confluence {path}")


def _storage_to_text(html: str) -> str:
    from bs4 import BeautifulSoup   # imported here: only turning page HTML into text needs it
    soup = BeautifulSoup(html, "html.parser")
    for h in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        h.insert_before("\n" + "#" * int(h.name[1]) + " ")
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        tr.replace_with("\n| " + " | ".join(cells) + " |")
    return soup.get_text("\n").strip()


def fetch_frs(space: str, title: str | None = None, page_id: str | None = None) -> tuple[str, dict]:
    if not page_id:
        safe = (title or "").replace('"', '\\"')
        cql = f'space="{space}" and type=page and title ~ "{safe}"'
        results = _get("/rest/api/content/search", {"cql": cql, "limit": 5})["results"]
        if not results:
            raise LookupError(f"No page matching '{title}' in space {space}")
        page_id = results[0]["id"]
    page = _get(f"/rest/api/content/{page_id}", {"expand": "body.storage,version"})
    text = _storage_to_text(page["body"]["storage"]["value"])
    source = {"id": page["id"], "title": page["title"], "version": page["version"]["number"]}
    return text, source


def descendants(root_id: str, root_type: str = "folder", depth: int = 3) -> list[dict]:
    """All descendants of a folder or page (v2 API, read-only): [{id, type, title, parentId, depth}], following the cursor.
    Do not rely on the childTypes field of search results: it is empty even for pages that have children."""
    kind = "folders" if root_type == "folder" else "pages"
    out, cursor = [], None
    while True:
        params = {"depth": depth, "limit": 250}
        if cursor:
            params["cursor"] = cursor
        data = _get(f"/api/v2/{kind}/{root_id}/descendants", params)
        out.extend(data.get("results", []))
        nxt = (data.get("_links") or {}).get("next")
        if not nxt or "cursor=" not in nxt:
            return out
        cursor = nxt.split("cursor=")[1].split("&")[0]


_NAMES: dict[str, str | None] = {}


def user_display_name(account_id: str) -> str | None:
    """The display name of an Atlassian account (read only, remembered for the run). None when it cannot be read: the caller shows 'Not mentioned'."""
    if account_id not in _NAMES:
        try:
            _NAMES[account_id] = (_get("/rest/api/user", {"accountId": account_id}, attempts=2).get("displayName") or None)
        except Exception:  # noqa: BLE001
            _NAMES[account_id] = None
    return _NAMES[account_id]


def page_text_length(page_id: str) -> int:
    """Length of a page's text, to tell an empty page from a real one."""
    page = _get(f"/rest/api/content/{page_id}", {"expand": "body.storage"})
    return len(_storage_to_text(page["body"]["storage"]["value"]))
