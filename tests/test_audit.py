"""Audit log: one JSON per run, and two runs in the same second never overwrite each other."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from agent import audit


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(audit, "RUNS_DIR", Path(self.tmp.name) / "runs")
        p.start()
        self.addCleanup(p.stop)

    def files(self):
        return sorted(f.name for f in (Path(self.tmp.name) / "runs").glob("*.json"))

    def test_record_contains_the_run(self):
        path = audit.record_run("frs", "teamx", "abc", "rules/teamx.yaml", {"outcome": "approved"}, [{"rule": "x"}], "r.md")
        rec = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((rec["agent"], rec["team"], rec["rules_version"], rec["report"]), ("frs", "teamx", "abc", "r.md"))
        self.assertEqual(rec["findings"], [{"rule": "x"}])

    def test_same_second_runs_get_separate_files(self):
        fixed = datetime(2026, 12, 4, 17, 33, 0)
        with mock.patch.object(audit, "datetime") as dt:
            dt.now.return_value = fixed
            for outcome in ("gap_report", "draft_not_approved", "approved"):
                audit.record_run("frs", "teamx", "abc", "rules/teamx.yaml", {"outcome": outcome}, [])
        names = self.files()
        self.assertEqual(len(names), 3)
        self.assertEqual(len(set(names)), 3)
        outcomes = sorted(json.loads((Path(self.tmp.name) / "runs" / n).read_text(encoding="utf-8"))["inputs"]["outcome"]
                          for n in names)
        self.assertEqual(outcomes, ["approved", "draft_not_approved", "gap_report"])

    def test_different_agents_in_the_same_second_keep_plain_names(self):
        fixed = datetime(2026, 12, 4, 17, 33, 0)
        with mock.patch.object(audit, "datetime") as dt:
            dt.now.return_value = fixed
            audit.record_run("frs", "teamx", "abc", "x", {}, [])
            audit.record_run("planning", "teamx", "abc", "x", {}, [])
        self.assertEqual(self.files(), ["20261204_173300_frs_teamx.json", "20261204_173300_planning_teamx.json"])


if __name__ == "__main__":
    unittest.main()
