"""Per-channel Teams sender. Dry run by default: planning makes no network call and apply=False never posts.
- Channels and their webhook variable NAMES come from rules (notifications.channels). The webhook URL itself lives only in the
  environment and is never printed, logged or written to a file.
- When a message is due comes from rules (schedule.jobs): a ladder of stages, for example 5 daily posts to the Release channel and then
  up to 4 escalation posts every 2 days. State (runs/teams_posts.json) counts what was already posted, so a limit survives between runs.
- Every message is an Adaptive Card; a table is the main view and an optional link points to the download page.
Input items are plain dicts: {job, key, title, columns?, row?, text?, download_url?}. Items with a row for the same job, channel and
title are grouped into one table card."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import requests

from .teams_card import _table, _text, message, size_ok

STATE_FILE = Path(__file__).resolve().parent.parent / "runs" / "teams_posts.json"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class SenderError(RuntimeError):
    pass


@dataclass
class Due:
    channel: str
    stage: object          # stage index, or "escalate" for the parallel escalation
    reason: str


@dataclass
class Post:
    channel: str
    job: str
    title: str
    text: str = ""
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    widths: list = field(default_factory=list)
    download_url: str = ""
    actions: list = field(default_factory=list)   # [{title, url}] buttons, https only
    tables: list = field(default_factory=list)   # extra tables after the main one: {heading, columns, rows, widths}
    keys: list = field(default_factory=list)      # [(item key, stage)]
    reasons: list = field(default_factory=list)
    card: dict = field(default_factory=dict)
    status: str = "planned"                      # planned | sent | failed


def load_state(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_state(state: dict, path: Path | None = None) -> None:
    path = path or STATE_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def stages_for(job: str, cfg: dict) -> tuple[list[dict], dict | None]:
    """(sequential stages, parallel escalation or None) read from one schedule job. max_posts None means until resolved."""
    if job == "release_documents":
        t = cfg.get("on_sprint_complete") or {}
        r, e = t.get("reminders") or {}, t.get("escalation") or {}
        st = [{"channel": r.get("channel"), "every_days": r.get("every_days", 1), "max_posts": r.get("times")},
              {"channel": e.get("channel"), "every_days": e.get("every_days", 1), "max_posts": e.get("times")}]
        return [s for s in st if s["channel"]], None
    if job == "prd_to_story":
        c = (cfg.get("publish") or {}).get("channel")
        return ([{"channel": c, "every_days": 0, "max_posts": 1}] if c else []), None
    if job == "release_plan":
        n = cfg.get("notify") or {}
        return [{"channel": n.get("channel"), "every_days": 0, "max_posts": n.get("times", 1)}], None
    stages = [{"channel": cfg.get("channel"), "every_days": cfg.get("every_days", 1), "max_posts": cfg.get("max_posts")}]
    esc = cfg.get("escalation")
    if esc:
        stages.append({"channel": esc.get("channel"), "every_days": esc.get("every_days", 1), "max_posts": esc.get("max_posts")})
    return [s for s in stages if s["channel"]], cfg.get("escalate")


def due(job: str, cfg: dict, entry: dict | None, today: date, working_days: list[str]) -> list[Due]:
    """What is due today for one item. The current stage is the first one not used up; a stage repeats every `every_days`;
    the first post of a later stage waits that stage's own spacing after the previous post. A parallel escalation fires once the item has been open `after_days`."""
    if DAYS[today.weekday()] not in working_days:
        return []
    stages, parallel = stages_for(job, cfg)
    posts = (entry or {}).get("posts", [])
    out: list[Due] = []
    last_any = max((date.fromisoformat(p["date"]) for p in posts), default=None)
    for i, st in enumerate(stages):
        n = sum(1 for p in posts if p["stage"] == i)
        cap = st["max_posts"]
        if cap is not None and n >= cap:
            continue
        mine = [date.fromisoformat(p["date"]) for p in posts if p["stage"] == i]
        if mine:
            ok = (today - max(mine)).days >= max(st["every_days"], 1)
        else:     # the first post of a later stage waits that stage's own spacing after the previous post (at least a day)
            ok = last_any is None or (today - last_any).days >= (max(st["every_days"], 1) if i > 0 else 1)
        if ok:
            out.append(Due(st["channel"], i, "post %d of %s to %s" % (n + 1, cap if cap is not None else "until resolved", st["channel"])))
        break
    if parallel and entry:
        opened = date.fromisoformat(entry["first"])
        n = sum(1 for p in posts if p["stage"] == "escalate")
        if (today - opened).days >= parallel.get("after_days", 0) and n < parallel.get("times", 1):
            out.append(Due(parallel["channel"], "escalate", "escalation %d of %d to %s" % (n + 1, parallel.get("times", 1), parallel["channel"])))
    return out


def forced(job: str, cfg: dict) -> list[Due]:
    """For a preview: the primary post of a job, and its escalation post if the job has one, ignoring the ladder and the counters."""
    stages, parallel = stages_for(job, cfg)
    out = [Due(stages[0]["channel"], 0, "preview")] if stages else []
    if len(stages) > 1:
        out.append(Due(stages[1]["channel"], 1, "preview of the escalation"))
    if parallel:
        out.append(Due(parallel["channel"], "escalate", "preview of the escalation"))
    return out


def _card(post: Post, limit: int = 28000) -> dict:
    body = [_text(post.title, weight="Bolder", size="Medium")]
    if post.text:
        body.append(_text(post.text))
    rows = list(post.rows)
    while True:
        b = list(body)
        if post.columns:
            b.append(_table(post.columns, rows, post.widths if len(post.widths) == len(post.columns) else [1] * len(post.columns)))
        if len(rows) < len(post.rows):
            b.append(_text("%d more rows: see the download." % (len(post.rows) - len(rows)), isSubtle=True))
        for t in post.tables:
            if t.get("heading"):
                b.append(_text(t["heading"], weight="Bolder"))
            n = len(t["columns"])
            b.append(_table(t["columns"], t["rows"], t.get("widths") if len(t.get("widths") or []) == n else [1] * n))
        card = {"type": "AdaptiveCard", "version": "1.5", "body": b}
        buttons = [{"type": "Action.OpenUrl", "title": a["title"], "url": a["url"]} for a in post.actions if str(a.get("url", "")).startswith("https://")]
        if post.download_url.startswith("https://"):
            buttons.append({"type": "Action.OpenUrl", "title": "Download CSV or Excel", "url": post.download_url})
        if buttons:
            card["actions"] = buttons
        msg = message(card)
        if size_ok(msg, limit) or not rows:
            return msg
        rows = rows[:max(len(rows) // 2, 0)]


def plan_posts(items: list[dict], rules: dict, state: dict, today: date, force: bool = False) -> list[Post]:
    sched = rules.get("schedule") or {}
    jobs = sched.get("jobs") or {}
    working = sched.get("working_days") or DAYS[:5]
    channels = (rules.get("notifications") or {}).get("channels") or {}
    posts: dict[tuple, Post] = {}
    for it in items:
        job = it.get("job")
        if job not in jobs:
            raise SenderError(f"Unknown job '{job}': it is not in schedule.jobs")
        dues = forced(job, jobs[job]) if force else due(job, jobs[job], state.get(f"{job}:{it['key']}"), today, working)
        for d in dues:
            if d.channel not in channels:
                raise SenderError(f"Channel '{d.channel}' (job {job}) is not in notifications.channels")
            grouped = it.get("row") is not None
            title = it.get("title") or job
            if force:
                title += " (preview)" if d.stage == 0 else " (preview of the escalation)"
            gk = (job, d.channel, title, "table" if grouped else it["key"])
            p = posts.get(gk)
            if p is None:
                p = posts[gk] = Post(d.channel, job, title, it.get("text", ""), list(it.get("columns") or []),
                                     rows=[list(r) for r in (it.get("rows_table") or [])], widths=list(it.get("widths") or []),
                                     download_url=it.get("download_url", ""), tables=[dict(t) for t in (it.get("tables") or [])])
            for a in it.get("actions") or []:
                if a not in p.actions:
                    p.actions.append(a)
            if grouped:
                p.rows.append(it["row"])
            p.keys.append((it["key"], d.stage))
            if d.reason not in p.reasons:
                p.reasons.append(d.reason)
    out = list(posts.values())
    for p in out:
        p.card = _card(p)
    return out


def webhook_env(rules: dict, channel: str) -> str:
    return ((rules.get("notifications") or {}).get("channels") or {}).get(channel, {}).get("webhook_env", "")


def describe(posts: list[Post], rules: dict) -> list[str]:
    lines = []
    for p in posts:
        env = webhook_env(rules, p.channel)
        size = len(json.dumps(p.card)) / 1024
        rows = f", {len(p.rows)} rows" if p.columns else ""
        lines.append(f"[{p.status}] {p.channel} channel (env {env}: {'set' if os.environ.get(env) else 'NOT SET'}): "
                     f"{p.job} '{p.title}'{rows}, {size:.1f} KB; {'; '.join(p.reasons)}")
    return lines


def send_posts(posts: list[Post], rules: dict, state: dict, today: date, post=None) -> None:
    """Really post. Needs each channel's webhook variable. State is updated after every successful post, so a failure keeps it exact."""
    post = post or requests.post   # looked up at call time
    for p in posts:
        env = webhook_env(rules, p.channel)
        url = os.environ.get(env or "-")
        if not url:
            raise SenderError(f"{env or 'the webhook variable for ' + p.channel} is not set")
        if not url.startswith("https://"):
            raise SenderError(f"{env} must be an https address")
        try:
            r = post(url, json=p.card, timeout=15)
            r.raise_for_status()
        except requests.RequestException as e:   # status only: the address is a secret and is never put in a message
            p.status = "failed"
            raise SenderError(f"Teams post to the {p.channel} channel failed ({getattr(getattr(e, 'response', None), 'status_code', 'no response')})") from None
        p.status = "sent"
        for key, stage in p.keys:
            entry = state.setdefault(f"{p.job}:{key}", {"first": today.isoformat(), "posts": []})
            entry["posts"].append({"stage": stage, "channel": p.channel, "date": today.isoformat()})


JOB_NAMES = {"sla_breach_watch": "SLA Breach Watch", "closed_ticket_open_link": "Closed With Open Linked Ticket", "estimate_review": "Story Review", "retro_pending": "Retro Pending", "mom_action_tracker": "MOM Action Items", "sprint_metrics": "Sprint Metrics", "worklog_vs_capacity": "Time Logged Against Capacity", "sprint_start_summary": "Sprint Start Summary", "hygiene_watch": "Hygiene Watch", "sprint_closure_watch": "Sprint Closure Watch", "data_quality": "Data Quality", "weekly_summary": "Weekly Summary", "daily_scrum_updates": "Daily Scrum Updates", "sprint_planning_compliance": "Sprint Planning Compliance", "overdue_release": "Overdue Release",
             "release_documents": "Release Documents", "prd_to_story": "PRD/PPD to Story", "release_plan": "Release Plan"}


def status_rows(rules: dict, state: dict) -> list[dict]:
    """One row per skill (schedule job) and channel it can post to: how many posts our records show, for which items, the last day,
    and whether the channel's webhook variable is set. Records only say what we sent and the workflow accepted: Teams itself is not read."""
    jobs = (rules.get("schedule") or {}).get("jobs") or {}
    channels = (rules.get("notifications") or {}).get("channels") or {}
    rows = []
    for job, cfg in jobs.items():
        stages, parallel = stages_for(job, cfg)
        used = []
        for ch in [s["channel"] for s in stages] + ([parallel["channel"]] if parallel else []):
            if ch and ch not in used:
                used.append(ch)
        for ch in used:
            posts = [(k.split(":", 1)[1], p) for k, e in state.items() if k.startswith(job + ":") for p in e.get("posts", []) if p.get("channel") == ch]
            env = webhook_env(rules, ch)
            rows.append({"job": job, "skill": JOB_NAMES.get(job, job), "channel": ch, "channel_name": channels.get(ch, {}).get("name", ch),
                         "env": env, "env_set": bool(os.environ.get(env or "-")), "known": ch in channels,
                         "posts": len(posts), "items": len({k for k, _ in posts}), "last": max((p["date"] for _, p in posts), default="")})
    return rows


def _reply(resp, url: str) -> str:
    """The first part of the service's error reply, with the address and any signature removed, to explain a rejected post."""
    import re
    try:
        text = (resp.text or "")[:300]
    except Exception:  # noqa: BLE001
        return ""
    text = text.replace(url, "<address>")
    text = re.sub(r"sig=[^&\s\"']+", "sig=<removed>", text)
    text = " ".join(text.split())
    return f"; reply: {text}" if text else ""


def test_card(channel_name: str, when: str) -> dict:
    return message({"type": "AdaptiveCard", "version": "1.5", "body": [
        _text("Test message from the compliance helper", weight="Bolder", size="Medium"),
        _text(f"Channel: {channel_name}. Sent {when}. This only checks that posting works: safe to ignore.")]})


def send_tests(rules: dict, only: str | None, apply: bool, when: str, post=None) -> list[dict]:
    """A harmless test card per channel. Dry run lists them. With apply it posts to every channel whose variable is set and
    reports the rest; one failing channel does not stop the others. It never touches the counters."""
    post = post or requests.post
    channels = (rules.get("notifications") or {}).get("channels") or {}
    if only and only not in channels:
        raise SenderError(f"Channel '{only}' is not in notifications.channels")
    out = []
    for ch, cfg in channels.items():
        if only and ch != only:
            continue
        env = cfg.get("webhook_env", "")
        url = os.environ.get(env or "-")
        r = {"channel": ch, "name": cfg.get("name", ch), "env": env, "env_set": bool(url), "status": "planned", "detail": ""}
        if apply:
            if not url:
                r.update(status="skipped", detail=f"{env} is not set")
            elif not url.startswith("https://"):
                r.update(status="skipped", detail=f"{env} must be an https address")
            else:
                try:
                    resp = post(url, json=test_card(cfg.get("name", ch), when), timeout=15)
                    resp.raise_for_status()
                    r["status"] = "sent"
                except requests.RequestException as e:   # the address is a secret: status and a cleaned reply only
                    resp_ = getattr(e, "response", None)
                    r.update(status="failed", detail=f"status {getattr(resp_, 'status_code', 'no response')}" + _reply(resp_, url))
        out.append(r)
    return out


def duplicate_webhooks(rules: dict) -> list[tuple[str, str]]:
    """Channels whose webhook variables hold the same address, so one channel's messages would land in another. Values are never shown."""
    channels = (rules.get("notifications") or {}).get("channels") or {}
    seen: dict[str, str] = {}
    out = []
    for ch, cfg in channels.items():
        v = os.environ.get(cfg.get("webhook_env") or "-")
        if not v:
            continue
        if v in seen:
            out.append((seen[v], ch))
        else:
            seen[v] = ch
    return out


def webhook_shape(url: str) -> str:
    """Safe facts about a webhook address, to diagnose a rejected post. Never the address itself: no path, no query, no signature value."""
    if not url:
        return "not set"
    from urllib.parse import urlparse, parse_qs
    u = urlparse(url.strip())
    host = ".".join(u.hostname.split(".")[-3:]) if u.hostname else "no host"
    q = parse_qs(u.query)
    import re as _re
    m = _re.search(r"/workflows/([0-9a-fA-F]{32})", u.path)
    wid = f"workflow id starts {m.group(1)[:8]}" if m else "no workflow id found"
    facts = [("https" if u.scheme == "https" else f"scheme {u.scheme or 'none'}"), f"host ...{host}", wid, f"length {len(url)}",
             "sig present" if q.get("sig") else "NO sig", "api-version present" if q.get("api-version") else "no api-version"]
    if url != url.strip() or any(c in url for c in (" ", chr(9), chr(13), chr(10), chr(34), chr(39))):
        facts.append("CONTAINS SPACE OR QUOTE")
    if "..." in url:
        facts.append("CONTAINS ...")
    return ", ".join(facts)


def alert_post(rules: dict, failed_jobs: list[str], today: date) -> Post:
    """A short alert for the Escalation channel when a job could not run, so a silent failure is never read as compliant.
    It names the jobs only: no error text, so no address or token can leak into a channel."""
    channel = "escalation" if "escalation" in ((rules.get("notifications") or {}).get("channels") or {}) else next(iter(rules["notifications"]["channels"]))
    p = Post(channel, "runner_alert", "Compliance helper: a job failed", text=f"{today.isoformat()}: these jobs could not run: " + ", ".join(failed_jobs) +
             ". Nothing was reported for them today: do not read the silence as compliant. Run python -m agent.doctor to find the cause.")
    p.card = _card(p)
    return p


def readable(post: Post, max_rows: int = 15) -> str:
    """The message as plain text, so a dry run shows what would be posted."""
    out = [f"--- {post.channel} channel: {post.title}"]
    if post.text:
        out.append(post.text)
    if post.columns:
        out.append(" | ".join(post.columns))
        out += [" | ".join(str(c) for c in r) for r in post.rows[:max_rows]]
        if len(post.rows) > max_rows:
            out.append(f"... {len(post.rows) - max_rows} more rows")
    for t in post.tables:
        out.append((t.get("heading") or "") + chr(10) + " | ".join(t["columns"]))
        out += [" | ".join(str(c) for c in r) for r in t["rows"][:max_rows]]
    for a in post.actions:
        out.append("[button] " + a["title"])
    if post.download_url:
        out.append("[button] Download CSV or Excel")
    return chr(10).join(out)


def notice_post(rules: dict, channel: str, job: str, title: str, text: str) -> Post:
    """A short plain card for a channel (used by the heartbeat). The text is written by our code, never by an error message."""
    channels = (rules.get("notifications") or {}).get("channels") or {}
    if channel not in channels:
        raise SenderError(f"Channel '{channel}' is not in notifications.channels")
    p = Post(channel, job, title, text=text)
    p.card = _card(p)
    return p
