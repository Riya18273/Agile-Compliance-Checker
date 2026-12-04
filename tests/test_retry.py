"""Shared GET retry (agent/retry.py) and the Jira and Confluence clients that use it. No network."""
import sys
import types
import unittest
from unittest import mock

try:
    import bs4  # noqa: F401
except ImportError:
    stub = types.ModuleType("bs4")
    stub.BeautifulSoup = object
    sys.modules["bs4"] = stub

import requests  # noqa: E402

from agent import confluence, retry  # noqa: E402
from agent.jira import JiraClient  # noqa: E402

ENV = {"CONFLUENCE_BASE_URL": "https://x.atlassian.net/wiki/", "CONFLUENCE_EMAIL": "a@b.c",
       "CONFLUENCE_API_TOKEN": "t", "JIRA_BASE_URL": "https://x.atlassian.net/", "JIRA_EMAIL": "a@b.c",
       "JIRA_API_TOKEN": "t"}


def resp(status, body=None, headers=None):
    r = mock.Mock()
    r.status_code = status
    r.headers = headers or {}
    r.json.return_value = body or {}
    r.raise_for_status.side_effect = requests.HTTPError(f"{status}", response=r) if status >= 400 else None
    return r


class RetryTest(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.dict("os.environ", ENV), mock.patch.object(retry, "_sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.sleep = retry._sleep

    def call(self, fn, *side_effect):
        """Run fn with requests.get returning side_effect in order; return (result or exception, get mock)."""
        with mock.patch.object(requests, "get", side_effect=list(side_effect)) as g:
            try:
                return fn(), g
            except Exception as e:  # noqa: BLE001
                return e, g

    def waits(self):
        return [c.args[0] for c in self.sleep.call_args_list]

    # --- generic behaviour, exercised through the Confluence wrapper
    def conf(self):
        return confluence._get("/rest/api/content/1")

    def test_success_first_try(self):
        out, g = self.call(self.conf, resp(200, {"ok": 1}))
        self.assertEqual(out, {"ok": 1})
        self.assertEqual(g.call_count, 1)
        self.sleep.assert_not_called()

    def test_retries_then_succeeds_with_backoff(self):
        out, g = self.call(self.conf, resp(503), resp(500), resp(200, {"ok": 1}))
        self.assertEqual(out, {"ok": 1})
        self.assertEqual(g.call_count, 3)
        self.assertEqual(self.waits(), [1, 2])

    def test_honours_retry_after_and_caps_it(self):
        self.call(self.conf, resp(429, headers={"Retry-After": "7"}), resp(429, headers={"Retry-After": "999"}),
                  resp(200))
        self.assertEqual(self.waits(), [7, retry.MAX_WAIT])

    def test_retry_after_http_date_falls_back_to_backoff(self):
        self.call(self.conf, resp(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}), resp(200))
        self.assertEqual(self.waits(), [1])

    def test_gives_up_after_three_attempts(self):
        out, g = self.call(self.conf, resp(503), resp(503), resp(503))
        self.assertIsInstance(out, requests.HTTPError)
        self.assertEqual(g.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)  # no pointless wait after the last attempt

    def test_client_errors_fail_at_once(self):
        for status in (401, 403, 404):
            self.sleep.reset_mock()
            out, g = self.call(self.conf, resp(status))
            self.assertIsInstance(out, requests.HTTPError)
            self.assertEqual(g.call_count, 1)
            self.sleep.assert_not_called()

    def test_connection_errors_and_timeouts_are_retried(self):
        out, g = self.call(self.conf, requests.ConnectionError("reset"), requests.Timeout("slow"),
                           resp(200, {"ok": 1}))
        self.assertEqual(out, {"ok": 1})
        self.assertEqual(g.call_count, 3)

    def test_connection_error_is_raised_after_last_attempt(self):
        out, _ = self.call(self.conf, *[requests.ConnectionError(n) for n in "abc"])
        self.assertIsInstance(out, requests.ConnectionError)

    # --- the two clients
    def test_confluence_url_trailing_slash_trimmed(self):
        _, g = self.call(self.conf, resp(200))
        self.assertEqual(g.call_args.args[0], "https://x.atlassian.net/wiki/rest/api/content/1")

    def test_jira_retries_connection_errors(self):
        jira = JiraClient()
        out, g = self.call(lambda: jira._get("/rest/api/3/myself"), requests.ConnectionError("reset"),
                           resp(200, {"accountId": "1"}))
        self.assertEqual(out, {"accountId": "1"})
        self.assertEqual(g.call_count, 2)
        self.assertEqual(g.call_args.args[0], "https://x.atlassian.net/rest/api/3/myself")

    def test_jira_retries_5xx_and_honours_retries_argument(self):
        jira = JiraClient()
        out, g = self.call(lambda: jira._get("/x", retries=2), resp(502), resp(502), resp(200))
        self.assertIsInstance(out, requests.HTTPError)
        self.assertEqual(g.call_count, 2)

    def test_jira_auth_error_fails_at_once(self):
        out, g = self.call(lambda: JiraClient()._get("/x"), resp(401))
        self.assertIsInstance(out, requests.HTTPError)
        self.assertEqual(g.call_count, 1)


if __name__ == "__main__":
    unittest.main()
