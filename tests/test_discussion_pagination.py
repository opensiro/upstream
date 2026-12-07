"""Regression: large Discussion inventory must be complete or fail closed."""
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError
from publication_history import ReadOnlyGitHub, MAX_DISCUSSIONS

REPO = "openai/codex"

class Fake(ReadOnlyGitHub):
    def __init__(self, total, fault=None):
        self.total = total
        self.fault = fault
        self.calls = 0

    def _query(self, query, variables):
        self.calls += 1
        start = int(variables["cursor"] or "0")
        end = min(start + 100, self.total)
        nodes = [{"number": i, "url": f"https://github.com/{REPO}/discussions/{i}",
                  "title": "mission policy", "body": "", "author": {"login": "contributor"}}
                 for i in range(start+1, end+1)]
        page = {"totalCount": self.total, "nodes": nodes,
                "pageInfo": {"hasNextPage": end < self.total, "endCursor": str(end)}}
        if self.calls == 2 and self.fault:
            self.fault(page)
        return {"repository": {"discussions": page}}

class DiscussionPaginationTests(unittest.TestCase):
    def test_codex_1271(self):
        c = Fake(1271)
        self.assertEqual(len(c.discussion_search(REPO, {"mission", "policy"})), 1271)
        self.assertEqual(c.calls, 13)

    def test_exact_cap_and_empty(self):
        for total in (0, MAX_DISCUSSIONS):
            c = Fake(total)
            self.assertEqual(len(c.discussion_search(REPO, {"mission"})), total)

    def test_above_cap_fails_closed(self):
        with self.assertRaises(APIError):
            Fake(MAX_DISCUSSIONS+1).discussion_search(REPO, {"mission"})

    def test_drift_partial_duplicate_cursor_wrong_identity_and_provider_error(self):
        def error(page):
            raise APIError(403, "rate limit")
        for fault in (
            lambda p: p.update(totalCount=1272),
            lambda p: p["nodes"].pop(),
            lambda p: p["nodes"][0].update(number=1, url=f"https://github.com/{REPO}/discussions/1"),
            lambda p: p["pageInfo"].update(endCursor="100"),
            lambda p: p["pageInfo"].update(hasNextPage=False),
            lambda p: p["nodes"][0].update(url="https://github.com/other/repo/discussions/101"),
            error,
        ):
            with self.subTest(fault=fault):
                with self.assertRaises(APIError):
                    Fake(1271, fault).discussion_search(REPO, {"mission"})

if __name__ == "__main__":
    unittest.main()
