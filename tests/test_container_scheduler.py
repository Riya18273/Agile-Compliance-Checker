"""The container scheduler: which job is due when. Nothing runs and nothing touches the network."""
import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

spec = importlib.util.spec_from_file_location("cs", Path(__file__).resolve().parent.parent / "scripts" / "container_scheduler.py")
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)

CFG = cs.settings({})
IST = ZoneInfo("Asia/Kolkata")


def at(day, h, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=IST)  # 9 Dec 2026 is a Wednesday


class DueTest(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual((CFG["tz"], CFG["at"], CFG["days"], CFG["catch_up"], CFG["apply"]),
                         ("Asia/Kolkata", {"run": "12:00", "heartbeat": "14:00"}, {0, 1, 2, 3, 4}, 120, False))

    def test_nothing_before_the_time_each_job_at_its_time(self):
        self.assertEqual(cs.due_jobs(at(9, 11, 59), {}, CFG), [])
        self.assertEqual(cs.due_jobs(at(9, 12, 0), {}, CFG), ["run"])
        self.assertEqual(cs.due_jobs(at(9, 14, 0), {"run": "2026-12-09"}, CFG), ["heartbeat"])

    def test_once_a_day(self):
        self.assertEqual(cs.due_jobs(at(9, 12, 5), {"run": "2026-12-09"}, CFG), [])
        self.assertEqual(cs.due_jobs(at(9, 12, 5), {"run": "2026-12-08"}, CFG), ["run"])

    def test_a_restart_catches_up_within_the_window_only(self):
        self.assertEqual(cs.due_jobs(at(9, 13, 59), {}, CFG), ["run"])
        self.assertEqual(cs.due_jobs(at(9, 14, 1), {"run": "x"}, CFG), ["heartbeat"])
        self.assertEqual(cs.due_jobs(at(9, 16, 1), {}, CFG), [])

    def test_no_weekend(self):
        self.assertEqual(cs.due_jobs(at(12, 12, 0), {}, CFG), [])  # Saturday

    def test_dry_run_unless_apply_is_set(self):
        self.assertNotIn("--apply", cs.command("run", CFG))
        on = cs.settings({"COMPLIANCE_APPLY": "1", "BOARD": "5", "TEAM": "t", "PROJECT": "P"})
        self.assertEqual(cs.command("run", on)[-7:], ["--team", "t", "--board", "5", "--project", "P", "--apply"])
        self.assertEqual(cs.command("heartbeat", on)[-4:], ["heartbeat", "--team", "t", "--apply"])

    def test_addresses_are_removed_from_the_log(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "l.log"
            cs.log("failed https://prod.example.com/webhook?sig=SECRET end", f)
            self.assertEqual(f.read_text(), "failed <address> end\n")


if __name__ == "__main__":
    unittest.main()
