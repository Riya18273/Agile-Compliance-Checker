"""Durable storage for Studio runs: one SQLite file holding (1) LangGraph's own checkpoints, so a run that paused at an approval gate can be
resumed after Studio restarts, and (2) a small table of run records, so Approvals, Runs and the report still show after a restart.

What is stored: the run's state as the graph saw it (Jira issue text it read, the rules, the cards it built), the run's inputs, and who decided.
What is never stored: a key, a token or a webhook address. Those are read from the environment when a run is rebuilt and are never in the state
(tests check the file's bytes). The file is on this computer only; `state/` carries its own .gitignore so it is not committed by accident.

Persistence is optional: with no path, Studio keeps runs in memory exactly as before.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading

SCHEMA = """CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, agent TEXT, mode TEXT, started TEXT, updated TEXT, status TEXT, by TEXT, posting INTEGER,
  bp_hash TEXT, inputs TEXT, options TEXT, pending TEXT, error TEXT, events TEXT, view TEXT)"""
JSON_COLS = ("inputs", "options", "pending", "events", "view")


def checkpointer(path: str):
    """The LangGraph SQLite checkpointer on its own connection. Raises ImportError (with the pip name) when the package is missing."""
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError as e:
        raise ImportError("pip install langgraph-checkpoint-sqlite") from e
    _prepare(path)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    return SqliteSaver(conn)


def _prepare(path: str):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    ig = os.path.join(d, ".gitignore")
    if os.path.basename(d) == "state" and not os.path.exists(ig):
        with open(ig, "w", encoding="utf-8") as f:
            f.write("*\n")


class Store:
    """Run records. Every method is safe to call from several request threads."""

    def __init__(self, path: str):
        _prepare(path)
        self.path, self.lock = path, threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute(SCHEMA)
        self.conn.commit()

    def save(self, rec: dict):
        cols = ["id", "agent", "mode", "started", "updated", "status", "by", "posting", "bp_hash", "inputs", "options", "pending", "error", "events", "view"]
        vals = [json.dumps(rec[c], default=str, ensure_ascii=False) if c in JSON_COLS else rec[c] for c in cols]
        with self.lock:
            self.conn.execute(f"INSERT OR REPLACE INTO runs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
            self.conn.commit()

    def load_all(self) -> list[dict]:
        with self.lock:
            cur = self.conn.execute("SELECT * FROM runs")
            names = [d[0] for d in cur.description]
            rows = cur.fetchall()
        out = []
        for r in rows:
            rec = dict(zip(names, r))
            for c in JSON_COLS:
                rec[c] = json.loads(rec[c]) if rec.get(c) else ({} if c != "events" else [])
            rec["posting"] = bool(rec["posting"])
            out.append(rec)
        return out

    def delete(self, ids: list[str]):
        with self.lock:
            self.conn.executemany("DELETE FROM runs WHERE id=?", [(i,) for i in ids])
            self.conn.commit()

    def count(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
