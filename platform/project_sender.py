"""Post the platform's review card through the project's own Teams sender (agent/teams_sender.py).

The project already owns the rules for where and how often a job posts (schedule.jobs.estimate_review: channel, max_posts, working days) and
keeps the counters in runs/teams_posts.json. This adapter hands the card to that code, so the platform and the project's own runner share
one record: a sprint's story review is posted once, whichever of the two produced it. The card's key is mapped to the project's key
('<sprint id>:invest'). The webhook address stays in the environment; nothing here reads or prints it.
"""
from __future__ import annotations

from datetime import date

import agent_bridge
import live_ops

JOB = "estimate_review"


def card_to_item(card: dict, jira_base: str = "") -> dict:
    key = card["key"].replace(":estimate", ":invest")
    cols, rows = card.get("columns") or [], card.get("rows") or []
    item = {"job": JOB, "key": key, "title": card["title"], "text": card["text"], "columns": cols, "row": None, "rows_table": [list(r) for r in rows]}
    if cols:
        item["widths"] = live_ops.auto_widths(cols, item["rows_table"])
    keys = card.get("button_keys") or []
    if jira_base.startswith("https://") and keys:
        from urllib.parse import quote
        item["actions"] = [{"title": f"Open {len(keys)} stories in Jira",
                            "url": f"{jira_base.rstrip('/')}/issues/?jql={quote('key in (' + ','.join(keys) + ') ORDER BY key')}"}]
    return item


def make_project_sender(rules: dict, jira_base: str = "", today_fn=date.today, post=None, state_path=None, manual: bool = False):
    """Return send_card(key, card). `post` and `state_path` are for tests; by default the project's own HTTP call and state file are used."""
    agent_bridge.agent()
    from agent import teams_sender as ts

    def send_card(key: str, card: dict) -> str:
        today = today_fn()
        state = ts.load_state(state_path)
        item = card_to_item(card, jira_base)
        posts = live_ops.manual_plan(ts, [item], rules, today) if manual else ts.plan_posts(live_ops.with_widths([item]), rules, state, today)
        if not posts:
            return "not due: already posted for this sprint, or today is not a working day in the team rules"
        try:
            ts.send_posts(posts, rules, state, today, post=post)
        finally:
            ts.save_state(state, state_path)          # keeps the counter exact even when a later post fails
        return f"posted to the {posts[0].channel} channel"
    return send_card
