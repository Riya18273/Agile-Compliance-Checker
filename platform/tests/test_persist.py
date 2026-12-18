"""Offline tests: runs survive a restart. Run: python tests/test_persist.py
(needs the project's agent/ and langgraph-checkpoint-sqlite: set AGENT_PROJECT_ROOT if platform/ is not inside the project)"""
import json, os, sqlite3, sys, tempfile, threading
from datetime import datetime, timedelta, timezone
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import studio
n = fails = 0
def check(name, ok):
    global n, fails
    n += 1
    if not ok: fails += 1
    print(("ok   " if ok else "FAIL ") + name)

TMP = tempfile.mkdtemp()
DB = os.path.join(TMP, "state", "studio.sqlite")
AUDIT = os.path.join(TMP, "audit.jsonl")
def S(**kw):
    return studio.Studio("tok", gen_dir=os.path.join(TMP, "gen"), audit_path=AUDIT, db_path=DB, **kw)
def events(name):
    return [json.loads(l) for l in open(AUDIT, encoding="utf-8")] if os.path.exists(AUDIT) else []

# ---- 1. a run waits for approval, Studio "stops", a new Studio starts on the same file
s1 = S()
check("persistence is on, and the state folder keeps itself out of version control", s1.store is not None and s1.saver is not None and open(os.path.join(TMP, "state", ".gitignore")).read().strip() == "*")
r = s1.start("sprint_metrics", "demo", {}, {})
rid = r["id"]
check("the run pauses at its gate", r["status"] == "paused" and r["pending"]["node"] == "send_gate")
r_qa = s1.start("qa_compliance_checker", "demo", {}, {})
done = s1.start("sprint_metrics", "demo", {}, {}); done = s1.resume(done["id"], {"send_ok": False, "by": "Riya"})
check("a finished run is recorded too", done["status"] == "done")
del s1

s2 = S()
check("after the restart the runs are listed, with their status and category", {x["id"]: x["status"] for x in s2.runs_list()}.get(rid) == "paused" and len(s2.runs_list()) == 3)
v = s2.view(s2.runs[rid])
check("the preview of what would be sent is still there", "Sprint metrics: Demo Sprint 24" in v["report_md"] and v["pending"]["node"] == "send_gate" and len(v["events"]) == 4)
check("the restart is in the audit log", any(e["event"] == "restored" and e["waiting_for_approval"] == 2 for e in events("")))
fin = s2.view(s2.runs[done["id"]])
check("a finished run keeps its by and status after the restart", fin["status"] == "done" and fin["by"] == "Riya")
r2 = s2.resume(rid, {"send_ok": True, "by": "Riya Badlani"})
check("the run is approved after the restart and finishes: the card is posted once", r2["status"] == "done" and "posted to the weekly channel" in r2["result"]["sent"] and r2["by"] == "Riya Badlani")
check("the decision is audited with the name", any(e["event"] == "decision" and e["run"] == rid and e["by"] == "Riya Badlani" and e["approved"] for e in events("")))
check("an approved run cannot be approved twice", "error" in s2.resume(rid, {"send_ok": True, "by": "x"}))
del s2
s3 = S()
check("the finished state survives a second restart", s3.view(s3.runs[rid])["status"] == "done" and "posted" in s3.view(s3.runs[rid])["result"]["sent"])
check("the other paused run is still waiting", s3.runs[r_qa["id"]]["status"] == "paused")
r3 = s3.resume(r_qa["id"], {"send_ok": False, "by": "QA Lead"})
check("Reject after a restart posts nothing", r3["status"] == "done" and "sent" not in r3["result"])

# ---- 2. what must not happen
raw = open(DB, "rb").read() + open(DB + "-wal", "rb").read() if os.path.exists(DB + "-wal") else open(DB, "rb").read()
check("the database never holds a webhook address or key (names of the demo secrets are absent)", b"DEMO-SECRET" not in raw and b"hooks.example" not in raw)
check("the database does hold the run (so the check above is not vacuous)", b"Demo Sprint 24" in raw)

# ---- 3. old runs are not approved
old = S(max_age_hours=0.0001)
import time; time.sleep(0.5)
r4 = old.start("sprint_metrics", "demo", {}, {})
time.sleep(0.5)
e = old.resume(r4["id"], {"send_ok": True, "by": "Riya"})
check("a run older than the approval window is refused with a plain reason, and nothing is posted", "error" in e and "out of date" in e["error"] and old.runs[r4["id"]]["status"] == "paused")
check("the refusal is audited", any(x["event"] == "refused" and x["run"] == r4["id"] for x in events("")))
del old

# ---- 4. a blueprint that changed after the run started
s5 = S(); r5 = s5.start("sprint_metrics", "demo", {}, {}); del s5
con = sqlite3.connect(DB); con.execute("UPDATE runs SET bp_hash='0000' WHERE id=?", (r5["id"],)); con.commit(); con.close()
s6 = S()
e = s6.resume(r5["id"], {"send_ok": True, "by": "Riya"})
check("a run whose blueprint changed is refused, not resumed onto a graph it was not started on", "error" in e and "blueprint changed" in e["error"])

# ---- 5. checkpoint missing
r6 = s6.start("sprint_metrics", "demo", {}, {}); del s6
con = sqlite3.connect(DB); con.execute("DELETE FROM checkpoints WHERE thread_id=?", (r6["id"],)); con.commit(); con.close()
s7 = S()
e = s7.resume(r6["id"], {"send_ok": True, "by": "Riya"})
check("a run whose saved progress is gone is refused with a plain reason", "error" in e and "not in the database" in e["error"])

# ---- 6. interrupted and purge
con = sqlite3.connect(DB)
con.execute("UPDATE runs SET status='running' WHERE id=?", (r6["id"],))
old_date = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds")
con.execute("UPDATE runs SET started=? WHERE id=?", (old_date, rid)); con.commit(); con.close()
s8 = S()
check("a run that was working when Studio stopped is shown as failed, not left running", s8.runs[r6["id"]]["status"] == "failed" and "stopped while this run was working" in s8.runs[r6["id"]]["error"])
check("a run older than the retention period is deleted, with its checkpoints", rid not in s8.runs and not sqlite3.connect(DB).execute("SELECT 1 FROM checkpoints WHERE thread_id=?", (rid,)).fetchall()
      and not sqlite3.connect(DB).execute("SELECT 1 FROM runs WHERE id=?", (rid,)).fetchall())
check("the purge is audited", any(e["event"] == "purged" and e["runs"] >= 1 for e in events("")))

# ---- 7. without persistence nothing changes; readiness says which
m = studio.Studio("tok", gen_dir=os.path.join(TMP, "gen2"), audit_path=os.path.join(TMP, "a2.jsonl"))
rm = m.start("sprint_metrics", "demo", {}, {})
check("with no database path, runs live in memory as before", m.store is None and rm["status"] == "paused" and m.resume(rm["id"], {"send_ok": True, "by": "x"})["status"] == "done")
item = lambda st: next(i for g in st.health()["groups"] for i in g["items"] if i["name"].startswith("Runs survive"))
check("readiness says runs are not durable, and why", not item(m)["ok"] and "lost when Studio stops" in item(m)["detail"])
it = item(s8)
check("readiness says runs are durable, how many are saved, and the file name", it["ok"] and "runs saved" in it["detail"] and "studio.sqlite" in it["detail"] and "approval window 48 hours" in it["detail"])
open(os.path.join(TMP, "nope"), "w").write("a file where the folder should be")
bad = studio.Studio("tok", gen_dir=os.path.join(TMP, "g3"), audit_path=os.path.join(TMP, "a3.jsonl"), db_path=os.path.join(TMP, "nope", "x.sqlite"))
check("a database that cannot be opened does not stop Studio: it falls back to memory and says so", bad.store is None and "could not be opened" in bad.durable_note and bad.start("sprint_metrics", "demo", {}, {})["status"] == "paused")

# ---- 8. several approvals at once do not corrupt the file
s9 = S()
ids = [s9.start("sprint_metrics", "demo", {}, {})["id"] for _ in range(4)]
res = {}
def go(i): res[i] = s9.resume(i, {"send_ok": False, "by": "t"})["status"]
ts = [threading.Thread(target=go, args=(i,)) for i in ids]; [t.start() for t in ts]; [t.join() for t in ts]
s10 = S()
check("four runs decided at the same time are all saved correctly", set(res.values()) == {"done"} and all(s10.runs[i]["status"] == "done" for i in ids))
print(f"\n{n - fails}/{n} checks passed"); sys.exit(1 if fails else 0)
