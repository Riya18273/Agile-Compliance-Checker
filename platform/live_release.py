"""Live wiring for the release skills. Reads use the project's own read-only clients; the notice sender is the project's own notify.send
(the same call as `agent.cli releases --send`). The counters are the project's own files (runs/release_doc_notifications.json and
runs/release_notifications.json), so the platform and the project's own commands share one record: nothing goes out twice."""
from __future__ import annotations

import os

import agent_bridge


def make_live_index_fetch():
    """Context(fetch_index_fn=...): every page and folder under the document index root, read-only (the project's load_doc_pages)."""
    def fetch(rules):
        return agent_bridge.module("runner").load_doc_pages(rules)
    return fetch


def live_index_url(rules):
    return agent_bridge.module("runner").index_url(rules)


def make_live_notice_io(paths=None, post=None):
    """Returns (get_state, save_state, send). `paths` overrides the state files (tests). `send` needs RELEASE_NOTIFY_WEBHOOK_URL or TEAMS_WEBHOOK_RELEASE."""
    mods = {"release_documents": "release_docs", "release_overdue": "notify"}

    def _path(name):
        return (paths or {}).get(name)

    def get_state(name):
        m = agent_bridge.module(mods[name])
        p = _path(name)
        return m.load_state(p) if p else m.load_state()

    def save_state(name, state):
        m = agent_bridge.module(mods[name])
        p = _path(name)
        m.save_state(state, p) if p else m.save_state(state)

    def send(kind, message, roles, attachment):
        notify = agent_bridge.module("notify")
        kw = {"post": post} if post else {}
        try:
            url = os.environ.get("RELEASE_NOTIFY_WEBHOOK_URL")
            if url:                                        # the project's own simple webhook: title and text
                notify.send({"title": message["title"], "text": message["text"]}, url=url, **kw)
            else:                                          # the release channel of the team rules: Teams workflows of that kind expect an adaptive card
                url = os.environ.get("TEAMS_WEBHOOK_RELEASE")
                if not url:
                    raise RuntimeError("RELEASE_NOTIFY_WEBHOOK_URL (or TEAMS_WEBHOOK_RELEASE) is not set; cannot send")
                if not url.startswith("https://"):
                    raise RuntimeError("TEAMS_WEBHOOK_RELEASE must be an https address")
                ts = agent_bridge.module("teams_sender")
                card = ts._card(ts.Post("release", "overdue_release" if kind == "release_overdue" else "release_documents",
                                        message["title"], text=message["text"]))
                (post or notify.requests.post)(url, json=card, timeout=15).raise_for_status()
        except RuntimeError as e:                       # the address is not set: say which variable, not the address
            raise RuntimeError(str(e)) from None
        except Exception as e:                           # a refused post: the status only, the address is a secret
            code = getattr(getattr(e, "response", None), "status_code", "no response")
            raise RuntimeError(f"the webhook refused the message ({code})") from None
        return "sent" + (" (the webhook cannot carry the Excel: attach it when forwarding)" if attachment else "")
    return get_state, save_state, send
