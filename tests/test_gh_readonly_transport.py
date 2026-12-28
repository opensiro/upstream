"""Offline transport contract tests: no live requests and no writes."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError
from gh_readonly_transport import GhReadOnlyTransport, DISCUSSION_QUERY, DISCUSSION_SEARCH_QUERY
from publication_history import GhPublicationGitHub, ReadOnlyGitHub


class GhReadOnlyTransportTests(unittest.TestCase):
    def setUp(self):
        self.transport = GhReadOnlyTransport()

    @staticmethod
    def response(data, code=0, stderr=""):
        return subprocess.CompletedProcess([], code, json.dumps(data), stderr)

    @patch("gh_readonly_transport.subprocess.run")
    def test_exact_rest_get_and_page_passthrough(self, run):
        path = "/search/issues?q=repo%3Aopensiro/upstream&per_page=100&page=2"
        expected = {"items": [], "total_count": 0}
        run.return_value = self.response(expected)
        self.assertEqual(self.transport.get(path), expected)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["gh", "api", "--hostname", "github.com",
                                  "-H", "Accept: application/vnd.github+json",
                                  "-H", "X-GitHub-Api-Version: 2022-11-28",
                                  "--method", "GET", "--", path[1:]])
        self.assertIsNone(kwargs["input"])
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], 30)

    @patch("gh_readonly_transport.subprocess.run")
    def test_read_paths_and_no_host_or_operation_injection(self, run):
        run.return_value = self.response({})
        for path in ("/repos/opensiro/upstream", "/repos/opensiro/upstream/contents/docs",
                     "/repos/opensiro/upstream/git/ref/heads/main",
                     "/repos/opensiro/upstream/issues/109/comments?per_page=100&page=1",
                     "/repos/opensiro/upstream/pulls/127", "/orgs/opensiro/repos",
                     "/repos/opensiro/upstream/pulls/127/reviews?per_page=100&page=1",
                     "/repos/opensiro/upstream/pulls/127/comments?per_page=100&page=1"):
            self.transport.get(path)
        run.reset_mock()
        for path in ("graphql", "/graphql", "/user", "//evil.example/repos/a/b",
                     "https://evil.example/repos/a/b", "/repos/a/b/actions/secrets",
                     "/repos/a/b/pulls/7/reviews/1", "/repos/a/b/pulls/7/merge",
                     "/repos/a/b/pulls/0/comments", "/repos/a/b/issues/7/reviews",
                     "/repos/a/b/../c", "/repos/a/b/contents/%2e%2e",
                     "/repos/a/b/contents/%5c", "/repos/a/b/contents/%0a",
                     "/repos/a/b/contents/{branch}", "/repos/a/b?x={owner}",
                     "/repos/a/b\n", "/repos/a/b#fragment"):
            with self.subTest(path=path), self.assertRaises(APIError):
                self.transport.get(path)
        run.assert_not_called()

    @patch("gh_readonly_transport.subprocess.run")
    def test_error_status_no_fallback_and_no_raw_error_output(self, run):
        for status in (401, 403, 404, 429, 500):
            run.return_value = self.response({"private": "do not log"}, 1,
                                             f"gh: private text (HTTP {status})")
            with self.assertRaises(APIError) as error:
                self.transport.get("/repos/opensiro/upstream")
            self.assertEqual(error.exception.status, status)
            self.assertNotIn("private", str(error.exception))
        self.assertEqual(run.call_count, 5)
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("gh", 30)):
            run.side_effect = error
            with self.assertRaises(APIError):
                self.transport.get("/repos/opensiro/upstream")

    @patch("gh_readonly_transport.subprocess.run")
    def test_non_json_and_graphql_errors_fail_closed(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "login redirect", "")
        with self.assertRaises(APIError):
            self.transport.get("/repos/opensiro/upstream")
        variables = {"owner": "opensiro", "name": "upstream", "number": 1}
        for data in ({"errors": [{"message": "unavailable"}], "data": {}},
                     {"data": None}, []):
            run.return_value = self.response(data)
            with self.assertRaises(APIError):
                self.transport.query(DISCUSSION_QUERY, variables)

    @patch("gh_readonly_transport.subprocess.run")
    def test_fixed_graphql_queries_only_and_typed_variables(self, run):
        run.return_value = self.response({"data": {"repository": {}}})
        for query, variables in ((DISCUSSION_QUERY, {"owner": "opensiro", "name": "upstream", "number": 1}),
                                 (DISCUSSION_SEARCH_QUERY, {"owner": "opensiro", "name": "upstream", "cursor": None})):
            self.assertEqual(self.transport.query(query, variables), {"repository": {}})
            args, kwargs = run.call_args
            self.assertEqual(args[0][-6:], ["--method", "POST", "--input", "-", "--", "graphql"])
            self.assertEqual(json.loads(kwargs["input"]), {"query": query, "variables": variables})
        run.reset_mock()
        for query, variables in (("mutation { createIssue(input: {}) { clientMutationId }}", {}),
                                 ("query { viewer { login }}", {}),
                                 (DISCUSSION_QUERY, {"owner": "opensiro", "name": "upstream"})):
            with self.assertRaises(APIError):
                self.transport.query(query, variables)
        run.assert_not_called()

    @patch("gh_readonly_transport.subprocess.run")
    def test_existing_discussion_projection_unchanged(self, run):
        data = {"repository": {"discussion": {"title": "test", "body": "example"}}}
        run.return_value = self.response({"data": data})
        legacy = ReadOnlyGitHub()
        with patch.object(legacy, "_query", return_value=data):
            expected = legacy.discussion("opensiro/upstream", 1)
        self.assertEqual(GhPublicationGitHub().discussion("opensiro/upstream", 1), expected)


if __name__ == "__main__":
    unittest.main()
