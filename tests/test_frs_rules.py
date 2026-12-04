"""FRS agent reads its split threshold and point scale from the team rules (no network, no LLM).
The graph libraries are stubbed only if they are not installed, so these tests run anywhere."""
import sys
import types
import unittest
from unittest import mock


def _stub(name: str, **attrs) -> None:
    try:
        __import__(name)
    except ImportError:
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        sys.modules[name] = m


_stub("langgraph")
_stub("langgraph.types", interrupt=lambda x: x)
_stub("bs4", BeautifulSoup=object)
_stub("requests")

from agent import nodes  # noqa: E402
from agent.rules import DEFAULTS  # noqa: E402
from agent.state import FIBONACCI, SPLIT_THRESHOLD, Story  # noqa: E402


def story(points, **kw):
    base = dict(id="US-1", title="t", persona="user", acceptance_criteria=["a", "b"], frs_ref="R-1", points=points)
    base.update(kw)
    return Story(**base)


class FrsRulesTest(unittest.TestCase):
    def test_single_source_of_defaults(self):
        self.assertEqual(SPLIT_THRESHOLD, DEFAULTS["story"]["split_threshold"])
        self.assertEqual(FIBONACCI, DEFAULTS["story"]["point_scale"])

    def test_fetch_frs_loads_team_rules(self):
        rules = {"story": {"split_threshold": 8, "point_scale": [1, 2, 3, 5, 8]}}
        with mock.patch.object(nodes, "load_rules", return_value=(rules, "abc123", "rules/t.yaml")), \
                mock.patch.object(nodes.confluence, "fetch_frs", return_value=("text", {"id": "1"})):
            out = nodes.fetch_frs({"team": "t"})
        self.assertEqual(out["split_threshold"], 8)
        self.assertEqual(out["point_scale"], [1, 2, 3, 5, 8])
        self.assertEqual(out["rules_source"], "rules/t.yaml")
        self.assertEqual(out["rules_version"], "abc123")

    def test_story_rules_fallback_and_override(self):
        self.assertEqual(nodes.story_rules({}), (SPLIT_THRESHOLD, FIBONACCI))
        self.assertEqual(nodes.story_rules({"split_threshold": 8, "point_scale": [1, 8]}), (8, [1, 8]))

    def test_snap_uses_given_scale(self):
        self.assertEqual(nodes._snap(4), 3)  # tie goes to the lower value
        self.assertEqual(nodes._snap(6, [1, 2, 4, 8]), 4)
        self.assertEqual(nodes._snap(7, [1, 2, 4, 8]), 8)

    def test_routing_follows_team_threshold(self):
        stories = [story(8)]
        base = {"stories": stories, "split_loops": 0}
        self.assertEqual(nodes.route_after_estimate({**base, "split_threshold": 5}), "split_large")
        self.assertEqual(nodes.route_after_estimate({**base, "split_threshold": 8}), "scrum_master")

    def test_definition_of_ready_uses_threshold(self):
        ok, _ = nodes._definition_of_ready(story(8), 8)
        self.assertTrue(ok)
        ok, why = nodes._definition_of_ready(story(8), 5)
        self.assertFalse(ok)
        self.assertIn("above 5", why)


class FrsAuditTest(unittest.TestCase):
    """Every terminal path of the FRS graph leaves one audit JSON in the shared format."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from agent import audit
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(audit, "RUNS_DIR", Path(self.tmp.name) / "runs")
        p.start()
        self.addCleanup(p.stop)
        self.base = {"team": "t", "rules_source": "rules/t.yaml", "rules_version": "abc123", "velocity": 30,
                     "frs_source": {"id": "42", "title": "Payments FRS", "version": 3}}

    def _read(self, path):
        import json
        from pathlib import Path
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def test_gap_report_is_audited(self):
        report = {"verdict": "fail", "sections": [{"name": "Scope", "found": False, "note": ""}],
                  "issues": [{"frs_ref": "FR-3", "problem": "untestable", "question": "What is the limit?"}]}
        out = nodes.gap_report({**self.base, "template_report": report})
        rec = self._read(out["audit_path"])
        self.assertEqual((rec["agent"], rec["team"], rec["rules_version"]), ("frs", "t", "abc123"))
        self.assertEqual(rec["inputs"]["outcome"], "gap_report")
        self.assertEqual([f["rule"] for f in rec["findings"]], ["frs_section_missing", "frs_content"])

    def test_rejection_is_audited_with_feedback(self):
        stories = [story(8, ready=False, ready_reason="estimate above 5")]
        state = {**self.base, "stories": stories, "sprint_plan": [], "sm_report": ""}
        with mock.patch.object(nodes, "interrupt", return_value={"approved": False, "feedback": "split US-1"}):
            out = nodes.human_approval(state)
        self.assertFalse(out["approved"])
        rec = self._read(out["audit_path"])
        self.assertEqual(rec["inputs"]["outcome"], "rejected")
        self.assertEqual(rec["inputs"]["feedback"], "split US-1")
        self.assertEqual(rec["findings"][0]["issue_key"], "US-1")

    def test_approval_does_not_audit_until_export(self):
        state = {**self.base, "stories": [story(3)], "sprint_plan": [], "sm_report": ""}
        with mock.patch.object(nodes, "interrupt", return_value={"approved": True}):
            out = nodes.human_approval(state)
        self.assertTrue(out["approved"])
        self.assertNotIn("audit_path", out)

    def test_export_is_audited_and_links_report(self):
        with mock.patch.dict("os.environ", {"OUTPUT_DIR": self.tmp.name + "/out"}):
            s = story(3, ready=True, rank=1, sprint=1)
            out = nodes.export({**self.base, "stories": [s], "sm_report": "ok", "approved": True})
        rec = self._read(out["audit_path"])
        self.assertEqual(rec["inputs"]["outcome"], "approved")
        self.assertEqual(rec["report"], out["output_path"])
        from pathlib import Path
        self.assertIn("rules/t.yaml @ abc123", Path(out["output_path"]).read_text(encoding="utf-8"))

    def test_audit_failure_is_not_fatal(self):
        with mock.patch.object(nodes.audit, "record_run", side_effect=OSError("disk full")):
            self.assertIsNone(nodes._audit(self.base, "approved", []))


if __name__ == "__main__":
    unittest.main()
