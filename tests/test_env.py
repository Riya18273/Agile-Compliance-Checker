"""Loading settings from a local .env file: parsing, the real environment wins, only names are returned, the file stays out of git."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent import env

ROOT = Path(__file__).resolve().parent.parent


class ParseTest(unittest.TestCase):
    def test_basic_forms(self):
        got = env.parse_env('# comment\n\nA=1\nexport B = two\nC="quoted value"\nD=\'single\'\nE=with=equals\nF=plain # trailing\nG="keep # inside"\n')
        self.assertEqual(got, {"A": "1", "B": "two", "C": "quoted value", "D": "single", "E": "with=equals", "F": "plain", "G": "keep # inside"})

    def test_bad_lines_are_skipped(self):
        self.assertEqual(env.parse_env("no equals sign\n1BAD=x\nbad name=x\n=x\nOK=y\n"), {"OK": "y"})

    def test_url_with_a_fragment_character_and_query_is_kept(self):
        url = "https://hook.example.test/path?api-version=1&sig=ab-cd_ef"
        self.assertEqual(env.parse_env(f"W={url}\n")["W"], url)


class LoadTest(unittest.TestCase):
    def test_sets_only_missing_variables_and_returns_names_not_values(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".env"
            f.write_text("A=from-file\nB=from-file\nEMPTY=\n", encoding="utf-8")
            environ = {"A": "already-set"}
            names = env.load_env(f, environ)
        self.assertEqual(names, ["B"])
        self.assertEqual(environ, {"A": "already-set", "B": "from-file"})   # the real environment wins; an empty value is not set

    def test_missing_file_is_fine(self):
        self.assertEqual(env.load_env(Path("does-not-exist.env"), {}), [])

    def test_byte_order_mark_is_handled(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".env"
            f.write_bytes(b"\xef\xbb\xbfNAME=value\n")
            environ = {}
            env.load_env(f, environ)
        self.assertEqual(environ, {"NAME": "value"})


class ShadowTest(unittest.TestCase):
    def test_a_shell_value_that_differs_from_the_file_is_named_without_its_value(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".env"
            f.write_text("SAME=1" + chr(10) + "DIFF=from-file" + chr(10) + "ONLYFILE=x" + chr(10), encoding="utf-8")
            names = env.shadowed(f, {"SAME": "1", "DIFF": "old-shell-value"})
        self.assertEqual(names, ["DIFF"])
        self.assertNotIn("old-shell-value", str(names))

    def test_nothing_shadowed_when_the_file_is_missing_or_values_match(self):
        self.assertEqual(env.shadowed(Path("missing.env"), {}), [])


class DuplicateTest(unittest.TestCase):
    def test_a_name_on_two_lines_is_reported(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".env"
            f.write_text(chr(10).join(["# comment", "A=1", "B=2", "export A=3", "C=4", ""]), encoding="utf-8")
            self.assertEqual(env.duplicates(f), ["A"])
            self.assertEqual(env.duplicates(Path("missing.env")), [])


class PlaceholderTest(unittest.TestCase):
    def test_a_value_left_as_the_example_is_named_without_showing_it(self):
        with tempfile.TemporaryDirectory() as t:
            ex = Path(t) / ".env.example"
            ex.write_text(chr(10).join(["URL=https://your-site.atlassian.net/wiki", "EMAIL=", "TOKEN="]), encoding="utf-8")
            names = env.placeholders(ex, {"URL": "https://your-site.atlassian.net/wiki", "EMAIL": "me@example.test"})
        self.assertEqual(names, ["URL"])

    def test_a_real_value_or_a_missing_template_is_fine(self):
        with tempfile.TemporaryDirectory() as t:
            ex = Path(t) / ".env.example"
            ex.write_text("URL=https://your-site.atlassian.net/wiki", encoding="utf-8")
            self.assertEqual(env.placeholders(ex, {"URL": "https://real.atlassian.net/wiki"}), [])
        self.assertEqual(env.placeholders(Path("missing.example"), {}), [])


class MalformedUrlTest(unittest.TestCase):
    def test_bad_addresses_are_named_good_ones_are_not(self):
        env_ = {"CONFLUENCE_BASE_URL": "https:/x.atlassian.net/wiki", "JIRA_BASE_URL": "https://x.atlassian.net", "TEAMS_WEBHOOK_URL": "http://x.example.test",
                "CONFLUENCE_EMAIL": "not a url", "OTHER_URL": "nonsense", "RELEASE_NOTIFY_WEBHOOK_URL": "https://hook.example.test:443/a?b=1"}
        self.assertEqual(sorted(env.malformed_urls(env_)), ["CONFLUENCE_BASE_URL", "TEAMS_WEBHOOK_URL"])

    def test_a_space_or_quote_is_flagged(self):
        self.assertEqual(env.malformed_urls({"JIRA_BASE_URL": '"https://x.atlassian.net"'}), ["JIRA_BASE_URL"])
        self.assertEqual(env.malformed_urls({"JIRA_BASE_URL": "https://x.atlassian.net/ wiki"}), ["JIRA_BASE_URL"])


class DiagnoseTest(unittest.TestCase):
    def diag(self, text, name="CONF_WRITE_TOKEN"):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".env"
            f.write_text(text, encoding="utf-8")
            return env.diagnose_missing(name, f)

    def test_each_cause_is_named_without_a_value(self):
        self.assertIn("no line starts with CONF_WRITE_TOKEN=", self.diag("OTHER=1"))
        self.assertIn("value is empty", self.diag("CONF_WRITE_TOKEN="))
        self.assertIn("commented out", self.diag("# CONF_WRITE_TOKEN=abc"))
        self.assertIn("commented out", self.diag("#CONF_WRITE_TOKEN=abc"))
        self.assertIn("similar names in the file: CONF_API_TOKEN", self.diag("CONF_API_TOKEN=secret-value"))
        self.assertNotIn("secret-value", self.diag("CONF_API_TOKEN=secret-value"))
        self.assertIn("set in the file", self.diag("CONF_WRITE_TOKEN=abc"))

    def test_a_value_pasted_on_its_own_line_is_noticed_without_showing_it(self):
        out = self.diag("CONF_WRITE_TOKEN=" + chr(10) + "ATATT3xFfGF0-pasted-value=7E62EDBC" + chr(10) + "OTHER=1")
        self.assertIn("value is empty", out)
        self.assertIn("1 other line(s) are not in NAME=VALUE form", out)
        self.assertNotIn("ATATT", out)
        self.assertNotIn("7E62EDBC", out)

    def test_a_missing_file_is_said(self):
        self.assertIn("no .env file", env.diagnose_missing("X", Path("missing-dir/.env")))


class GitTest(unittest.TestCase):
    def test_gitignore_lists_env(self):
        self.assertTrue(env.gitignore_covers_env(ROOT))

    def test_env_is_ignored_and_the_template_is_not(self):
        def ignored(name):
            return subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode == 0
        self.assertTrue(ignored(".env"))
        self.assertFalse(ignored(".env.example"))

    def test_template_has_no_values(self):
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                name, value = line.split("=", 1)
                self.assertTrue(value == "" or value.startswith("https://your-site"), name)


if __name__ == "__main__":
    unittest.main()
