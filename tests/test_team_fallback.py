"""A mistyped team name must never run with another team's settings: a real run stops, a dry run warns. No network."""
import io
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

from agent import cli
from agent.rules import DEFAULTS


class TeamRulesTest(unittest.TestCase):
    def call(self, source, apply=False):
        buf = io.StringIO()
        with mock.patch.object(cli, "load_rules", return_value=(DEFAULTS, "v1", source)), redirect_stdout(buf):
            result = cli.team_rules("m5", apply)
        return result, buf.getvalue()

    def test_the_teams_own_file_is_used_silently(self):
        (rules, ver, src), out = self.call("D:/x/rules/m5r.yaml", apply=True)
        self.assertEqual((src, out), ("D:/x/rules/m5r.yaml", ""))

    def test_the_example_file_gets_a_warning_in_a_dry_run(self):
        (_, _, src), out = self.call("D:/x/rules/team-rules.example.yaml")
        self.assertIn("WARNING: There is no rules/m5.yaml, so the example file would be used", out)
        self.assertIn("--team m5r", out)

    def test_built_in_defaults_get_a_warning_too(self):
        _, out = self.call("built-in defaults")
        self.assertIn("built-in defaults would be used", out)

    def test_a_real_run_stops_before_anything_happens(self):
        for source in ("D:/x/rules/team-rules.example.yaml", "built-in defaults"):
            with self.assertRaises(SystemExit) as ctx:
                self.call(source, apply=True)
            self.assertIn("STOPPED", str(ctx.exception))
            self.assertIn("Nothing was posted or written", str(ctx.exception))

    def test_commands_use_it_and_the_send_flag_counts_as_real(self):
        with mock.patch.object(cli, "load_rules", return_value=(DEFAULTS, "v1", "built-in defaults")), self.assertRaises(SystemExit) as ctx:
            cli.run_runner(types.SimpleNamespace(team="m5", board=1, project="AB", jobs=None, date=None, preview=False, apply=True))
        self.assertIn("STOPPED", str(ctx.exception))
        with mock.patch.object(cli, "load_rules", return_value=(DEFAULTS, "v1", "built-in defaults")), mock.patch.object(cli.notify, "webhook_url", return_value="https://x.test"),                 self.assertRaises(SystemExit) as ctx:
            cli.run_docs(types.SimpleNamespace(team="m5", project="AB", send=True))
        self.assertIn("STOPPED", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
