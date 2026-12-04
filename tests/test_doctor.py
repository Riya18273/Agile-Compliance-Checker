import copy
import unittest

from agent.doctor import check_confluence, check_jira
from agent.rules import DEFAULTS

FIELDS = [{"id": "customfield_10016", "name": "Story point estimate"}, {"id": "customfield_10021", "name": "Flagged"},
          {"id": "customfield_10099", "name": "Acceptance Criteria"}]


def fake(routes, fail=()):
    def get(path, params=None):
        for bad in fail:
            if bad in path:
                raise RuntimeError("HTTP 403")
        for k, v in routes.items():
            if path.endswith(k):
                return v
        raise RuntimeError(f"unexpected {path}")
    return get


def routes(points=3, state_counts=(1, 1, 3)):
    mk = lambda n: [{"id": i, "name": f"S{i}"} for i in range(n)]  # noqa: E731
    sprint_vals = {"active": mk(state_counts[0]), "future": mk(state_counts[1]), "closed": mk(state_counts[2])}
    issues = [{"fields": {"customfield_10016": points, "description": "d"}} for _ in range(4)]

    def sprint_list(path, params):
        return {"values": sprint_vals[params["state"]]}

    r = {"/myself": {}, "/board/7": {"name": "Team Board", "type": "scrum"}, "/rest/api/3/field": FIELDS,
         "/issue": {"issues": issues}}
    return r, sprint_list


def make_get(points=3, counts=(1, 1, 3), fail=()):
    r, sprint_list = routes(points, counts)
    base = fake(r, fail)

    def get(path, params=None):
        if path.endswith("/sprint"):
            return sprint_list(path, params)
        return base(path, params)
    return get


def status(res, text):
    return [s for s, m in res if text in m]


class Doctor(unittest.TestCase):
    def rules(self):
        return copy.deepcopy(DEFAULTS)

    def test_healthy_site(self):
        res = check_jira(make_get(), 7, self.rules())
        self.assertFalse([s for s, _ in res if s == "FAIL"])
        self.assertEqual(status(res, "Story points field"), ["PASS"])
        self.assertEqual(status(res, "with story points"), ["PASS"])

    def test_auth_failure_stops_early(self):
        res = check_jira(make_get(fail=("/myself",)), 7, self.rules())
        self.assertEqual([s for s, _ in res], ["FAIL"])

    def test_wrong_story_points_field_names_candidates(self):
        r = self.rules()
        r["jira"]["story_points_field"] = "customfield_10028"
        res = check_jira(make_get(), 7, r)
        fail = [m for s, m in res if s == "FAIL"]
        self.assertTrue(fail and "customfield_10016" in fail[0])

    def test_missing_points_warns(self):
        res = check_jira(make_get(points=None), 7, self.rules())
        self.assertEqual(status(res, "with story points"), ["WARN"])

    def test_few_closed_sprints_warn(self):
        res = check_jira(make_get(counts=(1, 0, 1)), 7, self.rules())
        self.assertEqual(status(res, "Fewer than"), ["WARN"])

    def test_unreadable_board_fails(self):
        res = check_jira(make_get(fail=("/board/7",)), 7, self.rules())
        self.assertEqual(res[-1][0], "FAIL")

    def test_confluence(self):
        ok = check_confluence(lambda p, q=None: {"results": [{"id": "1"}]}, "TPE")
        self.assertEqual(ok[0][0], "PASS")

        def boom(p, q=None):
            raise RuntimeError("403")
        self.assertEqual(check_confluence(boom, "TPE")[0][0], "FAIL")


if __name__ == "__main__":
    unittest.main()
