"""The Teams card sender: turns the platform's card into an Adaptive Card and posts it to a Teams Workflows (Power Automate) webhook.

The webhook address is read from the environment variable named by `url_env` (default TEAMS_WORKFLOW_URL) when a card is sent. It is never
stored in a file, never printed and never put in an error message. A card is sent once per key: the sent keys are kept in a small log file,
so a rerun of the same sprint is refused here and not only in the graph.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from urllib.parse import quote

MAX_REMARK = 600
MAX_BYTES = 24000          # Teams refuses a message of about 28 KB; stay clear of it


def adaptive_card(card: dict, jira_base: str = "") -> dict:
    body = [{"type": "TextBlock", "text": card["title"], "weight": "Bolder", "size": "Medium", "wrap": True},
            {"type": "TextBlock", "text": card["text"], "wrap": True, "spacing": "Small"}]
    cols = card.get("columns") or []
    for r in card.get("rows") or []:
        cell = dict(zip(cols, r))
        remark = cell.get("Remarks", "")
        if len(remark) > MAX_REMARK:
            remark = remark[:MAX_REMARK - 1].rstrip() + "…"
        facts = [{"title": c, "value": cell[c]} for c in ("Points now", "Points suggested", "INVEST gaps") if c in cell]
        item = [{"type": "TextBlock", "text": f"**{cell.get('Key', r[0])}** {cell.get('Title', '')}", "wrap": True},
                {"type": "FactSet", "facts": facts}]
        if remark:
            item.append({"type": "TextBlock", "text": remark, "wrap": True, "isSubtle": True, "size": "Small"})
        body.append({"type": "Container", "separator": True, "spacing": "Medium", "items": item})
    for n in card.get("notes") or []:
        body.append({"type": "TextBlock", "text": n, "wrap": True, "isSubtle": True, "size": "Small"})
    out = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "version": "1.4", "body": body}
    keys = card.get("button_keys") or []
    if jira_base and keys:
        jql = quote("key in (" + ",".join(keys) + ") ORDER BY key")
        out["actions"] = [{"type": "Action.OpenUrl", "title": f"Open {len(keys)} stories in Jira", "url": f"{jira_base.rstrip('/')}/issues/?jql={jql}"}]
    return out


def payload(card: dict, jira_base: str = "") -> dict:
    """The message body a Teams workflow with the 'post card' action expects."""
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
                                                "content": adaptive_card(card, jira_base)}]}


def make_teams_sender(sent_log: str, url_env: str = "TEAMS_WORKFLOW_URL", jira_base: str = "", post=None, environ=None, timeout: int = 20):
    """Return send_card(key, card). `post(url, json=..., timeout=...)` defaults to requests.post; tests pass a fake."""
    env = environ if environ is not None else os.environ

    def send_card(key: str, card: dict) -> str:
        done = {}
        if os.path.exists(sent_log):
            with open(sent_log, encoding="utf-8") as f:
                done = json.load(f)
        if key in done:
            return "already posted"
        url = env.get(url_env, "")
        if not url:
            raise RuntimeError(f"environment variable {url_env} is not set: set it to the Teams workflow address, then run again")
        body = payload(card, jira_base)
        if len(json.dumps(body).encode("utf-8")) > MAX_BYTES:
            raise RuntimeError("the card is too large for Teams: lower max_rows in the blueprint")
        poster = post
        if poster is None:
            import requests
            poster = requests.post
        try:
            resp = poster(url, json=body, timeout=timeout)
        except Exception as e:                      # the address is part of the error text of some libraries: keep it out
            raise RuntimeError(f"Teams post failed ({type(e).__name__})") from None
        if not 200 <= resp.status_code < 300:
            raise RuntimeError(f"Teams refused the card: HTTP {resp.status_code}")
        done[key] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        os.makedirs(os.path.dirname(os.path.abspath(sent_log)), exist_ok=True)
        with open(sent_log, "w", encoding="utf-8") as f:
            json.dump(done, f, indent=1)
        return "posted"
    return send_card


def webhook_env_for(rules: dict, channel: str) -> str:
    """The NAME of the environment variable that holds a channel's webhook address, from the team rules (notifications.channels)."""
    cfg = ((rules.get("notifications") or {}).get("channels") or {}).get(channel)
    if cfg is None:
        known = ", ".join(((rules.get("notifications") or {}).get("channels") or {}).keys()) or "none"
        raise ValueError(f"channel '{channel}' is not in the team rules (known: {known})")
    env = cfg.get("webhook_env")
    if not env:
        raise ValueError(f"channel '{channel}' has no webhook_env in the team rules")
    return env
