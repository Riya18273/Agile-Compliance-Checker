"""Scheduler for the Docker container: does what the Windows Task Scheduler does on the laptop (scripts/run_compliance.ps1).
Mon-Fri at RUN_AT it runs `agent.cli run`, at HEARTBEAT_AT `agent.cli heartbeat`, in the time zone TZ. It is a DRY RUN unless COMPLIANCE_APPLY=1.
A job whose time has passed is still run if the container was down, but only within CATCH_UP_MINUTES and only once a day (runs/scheduler_state.json).
A short summary goes to runs/scheduler.log and to the container log; web addresses are removed from everything that is logged. Standard library only.
Settings (environment): TEAM=m5r BOARD=71 PROJECT=M5R TZ=Asia/Kolkata RUN_AT=12:00 HEARTBEAT_AT=14:00 DAYS=0,1,2,3,4 (Mon=0) CATCH_UP_MINUTES=120 COMPLIANCE_APPLY=0|1."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
KEEP = re.compile(r"^\*\*Result|^\[(sent|planned|failed|missing|ok|rest)\]|^Report:|Error|Traceback")


def settings(env=None) -> dict:
    e = os.environ if env is None else env
    return {"team": e.get("TEAM", "m5r"), "board": e.get("BOARD", "71"), "project": e.get("PROJECT", "M5R"), "tz": e.get("TZ", "Asia/Kolkata"),
            "at": {"run": e.get("RUN_AT", "12:00"), "heartbeat": e.get("HEARTBEAT_AT", "14:00")},
            "days": {int(d) for d in e.get("DAYS", "0,1,2,3,4").split(",") if d.strip()},
            "catch_up": int(e.get("CATCH_UP_MINUTES", "120")), "apply": e.get("COMPLIANCE_APPLY", "0") == "1"}


def command(job: str, cfg: dict) -> list[str]:
    if job == "run":
        args = ["run", "--team", cfg["team"], "--board", cfg["board"], "--project", cfg["project"]]
    else:
        args = ["heartbeat", "--team", cfg["team"]]
    return [sys.executable, "-m", "agent.cli"] + args + (["--apply"] if cfg["apply"] else [])


def due_jobs(now: datetime, done: dict, cfg: dict) -> list[str]:
    """The jobs to run now: today is a scheduled weekday, the time has passed (not by more than the catch-up window) and the job has not run today."""
    if now.weekday() not in cfg["days"]:
        return []
    out = []
    for job in ("run", "heartbeat"):
        hh, mm = (int(x) for x in cfg["at"][job].split(":"))
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if at <= now <= at + timedelta(minutes=cfg["catch_up"]) and done.get(job) != now.date().isoformat():
            out.append(job)
    return out


def log(line: str, path: Path) -> None:
    line = re.sub(r"https?://\S+", "<address>", line)
    print(line, flush=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_job(job: str, cfg: dict, now: datetime, logfile: Path) -> int:
    log(f"[{now:%Y-%m-%d %H:%M:%S}] {job} start, apply={cfg['apply']}", logfile)
    p = subprocess.run(command(job, cfg), cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for l in (p.stdout + p.stderr).splitlines():
        if KEEP.search(l):
            log("    " + l, logfile)
    log(f"[{datetime.now(ZoneInfo(cfg['tz'])):%Y-%m-%d %H:%M:%S}] {job} end, exit code {p.returncode}", logfile)
    return p.returncode


def main() -> None:
    cfg = settings()
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    state_file, logfile = runs / "scheduler_state.json", runs / "scheduler.log"
    log(f"scheduler started: {cfg['tz']}, run {cfg['at']['run']}, heartbeat {cfg['at']['heartbeat']}, days {sorted(cfg['days'])}, apply={cfg['apply']}", logfile)
    while True:
        now = datetime.now(ZoneInfo(cfg["tz"]))
        done = json.loads(state_file.read_text()) if state_file.exists() else {}
        for job in due_jobs(now, done, cfg):
            done[job] = now.date().isoformat()  # recorded before the run: a crash must not make it repeat in a loop
            state_file.write_text(json.dumps(done))
            run_job(job, cfg, now, logfile)
        time.sleep(30)


if __name__ == "__main__":
    main()
