"""Read the three public PR feedback channels without changing any GitHub state."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError
from publication_history import provider_observation, parse_url
from roadmap_proposal_gate import review_evidence_sha256

REPO = "example/product"
PR = f"/repos/{REPO}/pulls/7"
URL = f"https://github.com/{REPO}/pull/7"
DISCUSSION = f"/repos/{REPO}/issues/7/comments?per_page=100&page="
REVIEWS = PR + "/reviews?per_page=100&page="
INLINE = PR + "/comments?per_page=100&page="
WHEN = "2026-10-12T10:00:00Z"
HEAD = "1" * 40


def event(channel=REVIEWS, ident=41):
    fragment = {DISCUSSION: "issuecomment-", REVIEWS: "pullrequestreview-",
                INLINE: "discussion_r"}[channel]
    item = {"id": ident, "html_url": f"{URL}#{fragment}{ident}",
            "body": "Please cover the empty list.",
            "user": {"login": "reviewer", "type": "User"},
            "author_association": "CONTRIBUTOR"}
    if channel != REVIEWS:
        item.update(created_at=WHEN, updated_at=WHEN)
    if channel == DISCUSSION:
        item.update(issue_url="https://api.github.com/repos/example/product/issues/7")
    else:
        item.update(pull_request_url="https://api.github.com" + PR, commit_id=HEAD)
        if channel == REVIEWS:
            item.update(state="CHANGES_REQUESTED", submitted_at=WHEN)
        else:
            item.update(original_commit_id="2" * 40, pull_request_review_id=41)
    return item


class Source:
    def __init__(self):
        self.calls = []
        self.pr = {"html_url": URL, "number": 7, "head": {"sha": HEAD},
                   "title": "Handle lists", "body": "Improve list handling",
                   "user": {"login": "author"}, "state": "open", "updated_at": WHEN,
                   "comments": 0, "review_comments": 0}
        self.after = None
        self.pages = {DISCUSSION + "1": [], REVIEWS + "1": [event()], INLINE + "1": []}

    def get(self, path):
        self.calls.append(path)
        if path == PR:
            return deepcopy(self.after if self.after is not None and
                            self.calls.count(PR) > 1 else self.pr)
        data = self.pages[path]
        if isinstance(data, Exception):
            raise data
        return deepcopy(data)

    def report(self):
        return provider_observation(self, parse_url(URL, REPO, "fork/product"), WHEN)


class PullRequestFeedback(unittest.TestCase):
    def assert_incomplete(self, src):
        result = src.report()
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertNotEqual(result.get("feedback", {}).get("status"), "COMPLETE")

    def test_request_for_changes_without_conversation_is_retained(self):
        src = Source()
        result = src.report()
        self.assertEqual(result["status"], "OPEN")
        report = result["feedback"]
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(report["head_sha"], HEAD)
        self.assertEqual(len(report["items"]), 1)
        item = report["items"][0]
        self.assertEqual(item["url"], event()["html_url"])
        self.assertEqual(item["kind"], "review")
        self.assertEqual(item["state"], "CHANGES_REQUESTED")
        self.assertEqual(item["commit_id"], HEAD)
        self.assertEqual(item["created_at"], WHEN)
        self.assertFalse(item["is_bot"])

    def test_channels_preserve_same_numeric_id_bot_and_historical_commit(self):
        src = Source()
        src.pr.update(comments=1, review_comments=1, state="closed", merged_at=WHEN)
        src.pages[DISCUSSION + "1"] = [event(DISCUSSION)]
        src.pages[INLINE + "1"] = [event(INLINE)]
        src.pages[REVIEWS + "1"][0].update(state="DISMISSED", commit_id="a"*64, body=None,
                                          user={"login": "check[bot]", "type": "User"})
        result = src.report()
        self.assertEqual(result["status"], "MERGED")
        items = {x["kind"]: x for x in result["feedback"]["items"]}
        self.assertEqual(set(items), {"review", "inline", "conversation"})
        self.assertEqual(items["review"]["state"], "DISMISSED")
        self.assertTrue(items["review"]["is_bot"])
        self.assertEqual(items["review"]["commit_id"], "a"*64)
        self.assertEqual(items["inline"]["pull_request_review_id"], 41)
        self.assertEqual(items["inline"]["original_commit_id"], "2"*40)

    def test_empty_pages_precede_complete_zero(self):
        src = Source()
        src.pages[REVIEWS + "1"] = []
        self.assertEqual(src.report()["feedback"]["items"], [])
        self.assertEqual(src.calls.count(PR), 2)
        for channel in (DISCUSSION, REVIEWS, INLINE):
            self.assertIn(channel + "1", src.calls)

    def test_later_review_pages_and_exact_page_boundary(self):
        for count in (100, 101, 500, 501):
            with self.subTest(count=count):
                src = Source()
                for i in range(count // 100 + 1):
                    src.pages[REVIEWS + str(i+1)] = [
                        event(REVIEWS, n+1) for n in range(i*100, min(i*100+100, count))]
                if count > 500:
                    self.assert_incomplete(src)
                else:
                    self.assertEqual(len(src.report()["feedback"]["items"]), count)
                    self.assertIn(REVIEWS + str(1 + count // 100), src.calls)

    def test_missing_duplicate_unreadable_or_hidden_is_incomplete(self):
        for channel in (DISCUSSION, REVIEWS, INLINE):
            item = event(channel)
            for bad in (APIError(403, "read unavailable"), None, {}, [item, item], [None],
                        [dict(item, id=True)], [dict(item, user=None)],
                        [dict(item, html_url=item["html_url"].replace("/7#", "/8#"))],
                        [dict(item, body=[])], [dict(item, submitted_at=None, created_at=None)]):
                with self.subTest(channel=channel, bad=bad):
                    src = Source()
                    if channel != REVIEWS:
                        src.pr["comments" if channel == DISCUSSION else "review_comments"] = (
                            len(bad) if isinstance(bad, list) else 1)
                    src.pages[channel+"1"] = bad
                    self.assert_incomplete(src)
        for patch in ({"state": "PENDING"}, {"state": "OTHER"}, {"commit_id": "abc"},
                      {"submitted_at": "yesterday"}, {"user": {"login": "untyped"}},
                      {"commit_id": int(HEAD)},
                      {"pull_request_url": "https://api.github.com/repos/other/product/pulls/7"}):
            src = Source()
            src.pages[REVIEWS + "1"][0].update(patch)
            self.assert_incomplete(src)

    def test_counts_changed_head_and_unverifiable_parent_fail_closed(self):
        for field in ("comments", "review_comments"):
            for count in (True, None, -1, 1, 501):
                with self.subTest(field=field, value=count):
                    src = Source()
                    src.pr[field] = count
                    self.assert_incomplete(src)
        for patch in ({"head": {"sha": "2"*40}}, {"number": 8}, {"comments": 1},
                      {"state": "closed"}, {"updated_at": "2026-10-12T10:05:00Z"},
                      {"user": {"login": "different"}}, {"comments": False}):
            src = Source()
            src.after = dict(src.pr, **patch)
            self.assert_incomplete(src)
        for patch in ({"number": 8}, {"head": {}}, {"html_url": None}, {"updated_at": None}):
            src = Source()
            src.pr.update(patch)
            self.assert_incomplete(src)

    def test_duplicate_unavailable_or_oversized_later_page_discarded(self):
        for bad in ([event(REVIEWS, 7)], APIError(503, "not available"),
                    [event(REVIEWS, n) for n in range(101, 202)]):
            src = Source()
            src.pages[REVIEWS + "1"] = [event(REVIEWS, n) for n in range(1, 101)]
            src.pages[REVIEWS + "2"] = bad
            result = src.report()
            self.assertEqual(result["status"], "UNVERIFIED")
            self.assertEqual(result["feedback"]["items"], [])

    def test_inline_ancestry_preserved_and_checked(self):
        for value in (1, -1, True, "2"):
            src = Source()
            src.pr["review_comments"] = 1
            src.pages[INLINE + "1"] = [dict(event(INLINE), in_reply_to_id=value)]
            if type(value) is int and value == 1:
                result = src.report()
                inline = next(i for i in result["feedback"]["items"] if i["kind"] == "inline")
                self.assertEqual(inline["in_reply_to_id"], value)
            else:
                self.assert_incomplete(src)

    def test_review_changes_reach_the_evidence_fingerprint(self):
        def digest(change):
            src = Source()
            src.pages[REVIEWS + "1"][0].update(change)
            report = {"coverage": {}, "cases": [], "publications": [src.report()],
                      "preflight": {}}
            return review_evidence_sha256(report, HEAD, "original_issue")
        initial = digest({"body": "x"*400})
        self.assertNotEqual(initial, digest({"body": "x"*400+"!"}))
        self.assertNotEqual(initial, digest({"body": "x"*400, "state": "APPROVED"}))
        self.assertNotEqual(initial, digest({"body": "x"*400, "commit_id": "2"*40}))
