"""Explicit read-only GitHub CLI transport for publication evidence.

GitHub CLI owns authentication. No credentials are extracted or printed.
No implicit retry, alternative account, transport fallback or write operation.
"""
import json
import re
import subprocess
from urllib.parse import unquote, urlsplit

from aggregate import APIError

DISCUSSION_QUERY = """query($owner:String!, $name:String!, $number:Int!) {
          repository(owner:$owner, name:$name) {
            discussion(number:$number) {
              title body createdAt updatedAt author { login }
              comments(first: 100) {
                totalCount pageInfo { hasNextPage }
                nodes { url body author { login } authorAssociation createdAt updatedAt }
              }
            }
          }
        }"""
DISCUSSION_SEARCH_QUERY = """query($owner:String!, $name:String!, $cursor:String) {
          repository(owner:$owner, name:$name) {
            discussions(first: 100, after:$cursor) {
              totalCount pageInfo { hasNextPage endCursor }
              nodes { number url title body updatedAt author { login } }
            }
          }
        }"""

READ_QUERIES = {
    DISCUSSION_QUERY: {"owner", "name", "number"},
    DISCUSSION_SEARCH_QUERY: {"owner", "name", "cursor"},
}


class GhReadOnlyTransport:
    """One explicit host; REST GET and two fixed GraphQL query documents."""

    def _run(self, args, data=None):
        command = ["gh", "api", "--hostname", "github.com",
                   "-H", "Accept: application/vnd.github+json",
                   "-H", "X-GitHub-Api-Version: 2022-11-28", *args]
        try:
            result = subprocess.run(command, input=data, text=True, capture_output=True,
                                    check=False, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise APIError(0, "GitHub CLI read unavailable") from exc
        if result.returncode:
            # Do not echo stderr/stdout, command payload, or credential information.
            status = re.search(r"\bHTTP ([45][0-9]{2})\b", result.stderr or "")
            code = int(status.group(1)) if status else 0
            raise APIError(code, f"GitHub CLI read failed (HTTP {code})" if code
                           else "GitHub CLI read failed")
        try:
            return json.loads(result.stdout)
        except (ValueError, TypeError) as exc:
            raise APIError(0, "GitHub CLI response is not JSON") from exc

    def get(self, path):
        if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
                or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or any(c in path for c in ("{", "}"))):
            raise APIError(0, "Unsupported GitHub REST read path")
        parsed = urlsplit(path)
        decoded = unquote(parsed.path)
        if (parsed.scheme or parsed.netloc or parsed.fragment
                or any(ord(c) < 32 or ord(c) == 127 for c in decoded)
                or any(c in decoded for c in (chr(92), "{", "}"))
                or any(s in (".", "..") for s in decoded.split("/"))
                or not re.fullmatch(r"/(?:repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/(?:contents(?:/[^?]*)?|git/ref/heads/[^?]+|issues/[1-9][0-9]*(?:/comments)?|pulls/[1-9][0-9]*(?:/(?:reviews|comments))?))?|orgs/[A-Za-z0-9_.-]+/repos|search/issues)", parsed.path)):
            raise APIError(0, "Unsupported GitHub REST read path")
        return self._run(["--method", "GET", "--", path.lstrip("/")])

    def query(self, query, variables):
        if query not in READ_QUERIES or not isinstance(variables, dict) or set(variables) != READ_QUERIES[query]:
            raise APIError(0, "Unsupported GitHub GraphQL read operation")
        result = self._run(["--method", "POST", "--input", "-", "--", "graphql"],
                           json.dumps({"query": query, "variables": variables}))
        if not isinstance(result, dict) or result.get("errors") or not isinstance(result.get("data"), dict):
            raise APIError(0, "GraphQL readback errors")
        return result["data"]
