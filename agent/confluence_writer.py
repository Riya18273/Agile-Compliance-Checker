"""The one place that writes to Confluence. Rules:
- Dry run by default: it lists what it would do and makes NO network call. Writing needs apply=True.
- It writes only to a space on the allow list (rules: confluence_writes.allowed_spaces), never anywhere else.
- It needs its own write token in CONFLUENCE_WRITE_TOKEN (the read token is never used to write). The token is never printed or logged.
- publish(): a page or attachment that already exists is left alone (no overwrite). A new space is created private.
- refresh(): updates an existing page and its attachments as a NEW VERSION, only for pages whose title is on confluence_writes.refresh_pages.
  Confluence keeps the earlier versions, so a refresh can always be undone from the page history.
Input is a bundle made by agent/confluence_pages.py."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import requests

TOKEN_ENV = "CONFLUENCE_WRITE_TOKEN"



_MIME = {".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def _mime(path) -> str:
    """An explicit content type for the uploaded part: Confluence answers 415 to a replaced attachment when the part has none."""
    return _MIME.get(Path(path).suffix.lower(), "application/octet-stream")

class PublishError(RuntimeError):
    pass


@dataclass
class Action:
    kind: str     # space | page | attachment
    target: str
    detail: str = ""
    status: str = "planned"   # planned | created | updated | exists | failed
    page_id: str = ""         # for a page action: its id once known

    def line(self) -> str:
        return f"[{self.status}] {self.kind}: {self.target}" + (f" ({self.detail})" if self.detail else "")


def load_bundle(directory: Path) -> dict:
    directory = Path(directory)
    mf = directory / "manifest.json"
    if not mf.exists():
        raise PublishError(f"No manifest.json in {directory}")
    manifest = json.loads(mf.read_text(encoding="utf-8"))
    for p in manifest.get("pages", []):
        for name in [p["file"], *p.get("attachments", [])]:
            if not (directory / name).exists():
                raise PublishError(f"Bundle file missing: {name}")
    manifest["_dir"] = str(directory)
    return manifest


def check_allowed(space_key: str, allowed: list[str]) -> None:
    if not allowed:
        raise PublishError("No space is allowed for writing: set confluence_writes.allowed_spaces in the team rules")
    if space_key not in allowed:
        raise PublishError(f"Space {space_key} is not on the write allow list {allowed}")


def plan(bundle: dict, space_key: str, create_space: bool = False) -> list[Action]:
    """What a publish would do. Pure: no network."""
    acts = []
    if create_space:
        acts.append(Action("space", space_key, f"create private space '{bundle.get('space', {}).get('name', space_key)}'"))
    for p in bundle.get("pages", []):
        acts.append(Action("page", p["title"], f"under {p['parent']}" if p.get("parent") else "top level"))
        for a in p.get("attachments", []):
            acts.append(Action("attachment", a, f"on page '{p['title']}'"))
    return acts


class ConfluenceWriter:
    def __init__(self, base_url: str, email: str, token: str, http=requests):
        self.base = base_url.rstrip("/")
        self.auth = (email, token)
        self.http = http

    @classmethod
    def from_env(cls) -> "ConfluenceWriter":
        missing = [n for n in ("CONFLUENCE_BASE_URL", "CONFLUENCE_EMAIL", TOKEN_ENV) if not os.environ.get(n)]
        if missing:
            raise PublishError("Writing needs these environment variables: " + ", ".join(missing))
        return cls(os.environ["CONFLUENCE_BASE_URL"], os.environ["CONFLUENCE_EMAIL"], os.environ[TOKEN_ENV])

    def _call(self, method: str, path: str, **kw):
        try:
            r = getattr(self.http, method)(self.base + path, auth=self.auth, timeout=30, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:  # message carries the status and path only, never the credentials
            status = getattr(getattr(e, "response", None), "status_code", "no response")
            raise PublishError(f"Confluence {method.upper()} {path} failed ({status})") from None

    def space_exists(self, key: str) -> bool:
        try:
            self.http.get(self.base + f"/rest/api/space/{key}", auth=self.auth, timeout=30).raise_for_status()
            return True
        except requests.RequestException:
            return False

    def create_private_space(self, key: str, name: str, description: str = "") -> None:
        body = {"key": key, "name": name, "description": {"plain": {"value": description, "representation": "plain"}}}
        self._call("post", "/rest/api/space/_private", json=body)   # private: visible only to the creator until shared

    def find_page(self, space_key: str, title: str) -> str | None:
        r = self._call("get", "/rest/api/content", params={"spaceKey": space_key, "title": title, "type": "page", "limit": 1})
        res = r.json().get("results", [])
        return str(res[0]["id"]) if res else None

    def create_page(self, space_key: str, title: str, html: str, parent_id: str | None) -> str:
        body = {"type": "page", "title": title, "space": {"key": space_key}, "body": {"storage": {"value": html, "representation": "storage"}}}
        if parent_id:
            body["ancestors"] = [{"id": parent_id}]
        return str(self._call("post", "/rest/api/content", json=body).json()["id"])

    def has_attachment(self, page_id: str, filename: str) -> bool:
        r = self._call("get", f"/rest/api/content/{page_id}/child/attachment", params={"filename": filename})
        return bool(r.json().get("results"))

    def attach(self, page_id: str, path: Path) -> None:
        with open(path, "rb") as f:
            self._call("post", f"/rest/api/content/{page_id}/child/attachment", files={"file": (Path(path).name, f, _mime(path))},
                       headers={"X-Atlassian-Token": "no-check"})

    def publish(self, bundle: dict, space_key: str, allowed: list[str], parent_page_id: str | None = None,
                create_space: bool = False) -> list[Action]:
        check_allowed(space_key, allowed)
        out: list[Action] = []
        directory = Path(bundle["_dir"])
        if create_space:
            a = Action("space", space_key)
            if self.space_exists(space_key):
                a.status = "exists"
            else:
                sp = bundle.get("space", {})
                self.create_private_space(space_key, sp.get("name", space_key), sp.get("description", ""))
                a.status = "created"
            out.append(a)
        ids: dict[str, str] = {}
        for p in bundle.get("pages", []):
            a = Action("page", p["title"])
            parent = ids.get(p.get("parent")) if p.get("parent") else parent_page_id
            existing = self.find_page(space_key, p["title"])
            if existing:
                a.status, pid = "exists", existing
            else:
                pid = self.create_page(space_key, p["title"], (directory / p["file"]).read_text(encoding="utf-8"), parent)
                a.status = "created"
            ids[p["title"]] = pid
            out.append(a)
            for name in p.get("attachments", []):
                b = Action("attachment", name, f"on '{p['title']}'")
                if self.has_attachment(pid, name):
                    b.status = "exists"
                else:
                    self.attach(pid, directory / name)
                    b.status = "created"
                out.append(b)
        return out


    # ---------------------------------------------------------------- refresh: update what we manage, nothing else
    def page_with_version(self, space_key: str, title: str) -> tuple[str, int] | None:
        r = self._call("get", "/rest/api/content", params={"spaceKey": space_key, "title": title, "type": "page", "limit": 1, "expand": "version"})
        res = r.json().get("results", [])
        return (str(res[0]["id"]), int(res[0]["version"]["number"])) if res else None

    def update_page(self, page_id: str, title: str, html: str, current_version: int, message: str) -> None:
        body = {"id": page_id, "type": "page", "title": title, "version": {"number": current_version + 1, "message": message},
                "body": {"storage": {"value": html, "representation": "storage"}}}
        self._call("put", f"/rest/api/content/{page_id}", json=body)

    def attachment_id(self, page_id: str, filename: str) -> str | None:
        r = self._call("get", f"/rest/api/content/{page_id}/child/attachment", params={"filename": filename})
        res = r.json().get("results", [])
        return str(res[0]["id"]) if res else None

    def replace_attachment(self, page_id: str, att_id: str, path: Path) -> None:
        with open(path, "rb") as f:
            self._call("post", f"/rest/api/content/{page_id}/child/attachment/{att_id}/data", files={"file": (Path(path).name, f, _mime(path))},
                       data={"minorEdit": "true"}, headers={"X-Atlassian-Token": "no-check"})

    def refresh(self, bundle: dict, space_key: str, allowed: list[str], managed: list[str], message: str = "Automatic refresh by the compliance helper") -> list[Action]:
        """Update the pages of a bundle in place (a new page version each) and replace their attachments (a new attachment version each).
        A page that does not exist yet is created. Every page title must be on `managed`, so nothing else can be overwritten."""
        check_allowed(space_key, allowed)
        titles = [p["title"] for p in bundle.get("pages", [])]
        def allowed_title(t: str) -> bool:      # an entry ending in * is a prefix, for example "Release plan *"
            return any(t == m or (m.endswith("*") and t.startswith(m[:-1])) for m in (managed or []))
        not_managed = [t for t in titles if not allowed_title(t)]
        if not_managed:
            raise PublishError("Not on confluence_writes.refresh_pages, so it will not be updated: " + ", ".join(not_managed))
        out: list[Action] = []
        directory = Path(bundle["_dir"])
        for p in bundle.get("pages", []):
            html = (directory / p["file"]).read_text(encoding="utf-8")
            found = self.page_with_version(space_key, p["title"])
            a = Action("page", p["title"])
            if found:
                pid, ver = found
                self.update_page(pid, p["title"], html, ver, message)
                a.status, a.detail = "updated", f"version {ver + 1}"
            else:
                pid = self.create_page(space_key, p["title"], html, None)
                a.status = "created"
            a.page_id = pid
            out.append(a)
            for name in p.get("attachments", []):
                b = Action("attachment", name, f"on '{p['title']}'")
                att = self.attachment_id(pid, name)
                if att:
                    self.replace_attachment(pid, att, directory / name)
                    b.status = "updated"
                else:
                    self.attach(pid, directory / name)
                    b.status = "created"
                out.append(b)
        return out
