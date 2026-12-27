"""Offline tests for the read-only fork-local portfolio aggregation.

All API reads are fake. No GitHub access, writes, permanent jobs or credentials.
"""
import base64
import csv
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError, aggregate, csv_output, markdown, pr_observation, transitions  # noqa: E402

TIME = "2026-11-16T00:00:00Z"
META_SHA = "b" * 40


def file_blob(value, sha="a" * 40):
    return {"type": "file", "sha": sha, "encoding": "base64",
            "content": base64.b64encode(json.dumps(value).encode()).decode()}


class FakeGitHub:
    def __init__(self):
        self.routes = {}
        self.seen = []

    def get(self, path):
        self.seen.append(path)
        value = self.routes.get(path)
        if value is None:
            raise APIError(404, f"missing test route: {path}")
        if isinstance(value, Exception):
            raise value
        return value

    def add(self, fork="opensiro-contributions/Citadel", original="SethGammon/Citadel",
            attention="DORMANT", control="PAUSE", identifiers=("citadel-claims",),
            prs=("https://github.com/SethGammon/Citadel/pull/366",),
            merged_at="2026-10-25T21:26:14Z", pr_state="closed"):
        root = f"/repos/{fork}"
        self.routes[root] = {"fork": True, "parent": {"full_name": original}}
        self.routes[root + "/git/ref/heads/opensiro/meta"] = {"object": {"sha": "b" * 40}}
        self.routes[root + "/contents/.opensiro/state.json?ref=" + META_SHA] = file_blob(
            {"schema_version": 1, "original_repository": original,
             "working_fork": fork, "attention": attention, "owner_control": control,
             "last_event_id": None})
        entries = []
        for identifier in identifiers:
            path = f".opensiro/contributions/{identifier}.json"
            entries.append({"type": "file", "name": identifier + ".json", "path": path})
            self.routes[root + "/contents/" + path + "?ref=" + META_SHA] = file_blob(
                {"schema_version": 1, "id": identifier, "original_repository": original,
                 "work_state": "DELIVERED", "external_prs": list(prs), "title": "Fix"})
        self.routes[root + "/contents/.opensiro/contributions?ref=" + META_SHA] = entries
        for pr in prs:
            match = pr.split("/")
            self.routes[f"/repos/{match[3]}/{match[4]}/pulls/{match[6]}"] = {
                "state": pr_state, "merged_at": merged_at, "draft": False,
                "updated_at": "2026-11-15T12:00:00Z"}
        return self


class AggregatorTests(unittest.TestCase):
    def test_plans_without_contributions_do_not_block_either_consumer(self):
        from issue_watch_batch import discover
        from refresh_dashboard import validate_snapshot
        from activity import linked_prs

        client = FakeGitHub().add()
        plan = "opensiro-contributions/Plan"
        placeholder = "opensiro-contributions/Placeholder"
        client.add(plan, "example/Plan", identifiers=(), prs=())
        client.add(placeholder, "example/Placeholder", identifiers=(), prs=())
        client.routes["/orgs/opensiro-contributions/repos?per_page=100&page=1&type=all"] = [
            {"full_name": name} for name in ("opensiro-contributions/Citadel", plan, placeholder)]
        root = f"/repos/{plan}/contents/.opensiro"
        del client.routes[f"{root}/contributions?ref={META_SHA}"]
        client.routes[f"{root}?ref={META_SHA}"] = [
            {"type": "file", "name": "state.json", "path": ".opensiro/state.json", "sha": "a" * 40},
            {"type": "dir", "name": "issues", "path": ".opensiro/issues"}]
        client.routes[f"/repos/{placeholder}/contents/.opensiro/contributions?ref={META_SHA}"] = [
            {"type": "file", "name": ".gitkeep", "path": ".opensiro/contributions/.gitkeep"}]

        report = aggregate(client, live_prs=False, observed_at=TIME)
        self.assertTrue(report["coverage"]["scan_complete"], report["warnings"])
        self.assertEqual(report["coverage"]["included_forks"], 3)
        self.assertEqual(report["summary"]["independent_contributions"], 1)
        self.assertEqual([len(f["contributions"]) for f in report["forks"]], [1, 0, 0])
        self.assertFalse(report["historical_inventory_complete"])
        self.assertEqual(discover(report), [])
        validate_snapshot(report)
        self.assertEqual(len(linked_prs(report)), 1)
        self.assertFalse(any("/pulls/" in url for url in client.seen))

    def test_missing_contributions_needs_positive_pinned_directory_evidence(self):
        repo = "opensiro-contributions/Citadel"
        root = f"/repos/{repo}/contents/.opensiro"
        state = {"type": "file", "name": "state.json", "path": ".opensiro/state.json", "sha": "a" * 40}
        issues = {"type": "dir", "name": "issues", "path": ".opensiro/issues"}
        present = {"type": "dir", "name": "contributions", "path": ".opensiro/contributions"}
        for code, listing in ((403, [state, issues]), (429, [state, issues]),
                              (404, APIError(404, "root unavailable")), (404, [state]),
                              (404, [state, issues, present]), (404, [dict(state, sha="f" * 40), issues]),
                              (404, [state, dict(issues, type="file")]), (404, [state, issues, None]),
                              (404, [state, issues, dict(present, name="Contributions", path=".opensiro/Contributions")]),
                              (404, [state, issues] * 500)):
            with self.subTest(code=code, listing_type=type(listing)):
                client = FakeGitHub().add()
                client.routes[f"{root}/contributions?ref={META_SHA}"] = APIError(code, "unavailable")
                client.routes[f"{root}?ref={META_SHA}"] = listing
                report = aggregate(client, requested=[repo], live_prs=False)
                self.assertFalse(report["coverage"]["scan_complete"])
                self.assertEqual(report["coverage"]["errors"], 1)
                self.assertEqual(report["forks"], [])

    def test_only_exact_gitkeep_file_is_a_placeholder_and_json_is_still_checked(self):
        repo = "opensiro-contributions/Citadel"
        url = f"/repos/{repo}/contents/.opensiro/contributions?ref={META_SHA}"
        placeholder = {"type": "file", "name": ".gitkeep", "path": ".opensiro/contributions/.gitkeep"}
        for entry in (placeholder, dict(placeholder, type="dir"), dict(placeholder, name="README"),
                      dict(placeholder, path=".opensiro/contributions/unexpected"), None):
            with self.subTest(entry=entry):
                client = FakeGitHub().add()
                client.routes[url].append(entry)
                report = aggregate(client, requested=[repo], live_prs=False)
                self.assertEqual(report["coverage"]["scan_complete"], entry == placeholder)
                self.assertEqual(report["summary"]["independent_contributions"], int(entry == placeholder))

    def test_parent_rename_is_derived_only_after_github_id_and_name_match(self):
        from aggregate import check_state
        from activity import linked_prs

        repo = "opensiro-contributions/Citadel"
        client = FakeGitHub().add(merged_at=None, pr_state="open")
        previous = aggregate(client, requested=[repo], observed_at=TIME)
        client.seen.clear()
        client.add()
        parent = {"full_name": "example/renamed", "id": 789}
        client.routes[f"/repos/{repo}"]["parent"] = parent
        old = "/repos/SethGammon/Citadel"
        client.routes[old] = dict(parent, private=False)
        client.routes["/repos/example/renamed/pulls/366"] = client.routes.pop(old + "/pulls/366")
        report = aggregate(client, requested=[repo], observed_at=TIME)
        self.assertTrue(report["coverage"]["scan_complete"], report["warnings"])
        fork = report["forks"][0]
        self.assertEqual(fork["original_repository"], "example/renamed")
        self.assertEqual(fork["recorded_original_repository"], "SethGammon/Citadel")
        self.assertEqual(fork["original_repository_id"], 789)
        self.assertEqual(fork["owner_control"], "PAUSE")
        pr = fork["contributions"][0]["external_prs"][0]
        self.assertEqual(pr["url"], "https://github.com/example/renamed/pull/366")
        self.assertEqual(pr["recorded_url"], "https://github.com/SethGammon/Citadel/pull/366")
        self.assertEqual(pr["status"], "MERGED")
        self.assertEqual(linked_prs(report), [(pr["url"], "example/renamed", "366")])
        self.assertEqual(transitions(report, previous),
                         [{"url": pr["url"], "from": "OPEN", "to": "MERGED"}])
        # A read-only identity resolution must never relax the shared write gate.
        original_state = client.routes[f"/repos/{repo}/contents/.opensiro/state.json?ref={META_SHA}"]
        with self.assertRaises(ValueError):
            check_state(json.loads(base64.b64decode(original_state["content"])), repo, "example/renamed")
        self.assertNotIn(old + "/pulls/366", client.seen)
        client.seen.clear()
        metadata = aggregate(client, requested=[repo], live_prs=False)
        self.assertEqual(linked_prs(metadata), linked_prs(report))
        self.assertFalse(any("/pulls/" in path for path in client.seen))

    def test_verified_rename_does_not_retarget_unrelated_prs(self):
        repo = "opensiro-contributions/Citadel"
        client = FakeGitHub().add(prs=("https://github.com/unrelated/project/pull/366",))
        parent = {"full_name": "example/renamed", "id": 789}
        client.routes[f"/repos/{repo}"]["parent"] = parent
        client.routes["/repos/SethGammon/Citadel"] = dict(parent, private=False)
        report = aggregate(client, requested=[repo])
        self.assertFalse(report["coverage"]["scan_complete"])
        self.assertFalse(any("/pulls/" in path for path in client.seen))

    def test_repository_name_or_number_alone_cannot_resolve_a_mismatch(self):
        repo = "opensiro-contributions/Citadel"
        parent = {"full_name": "example/renamed", "id": 789}
        for response in (dict(parent, id=321), dict(parent, full_name="other/repo"),
                         dict(parent, private=True), {"full_name": "example/renamed"},
                         APIError(404, "gone"), APIError(403, "denied")):
            with self.subTest(response=response):
                client = FakeGitHub().add()
                client.routes[f"/repos/{repo}"]["parent"] = parent
                client.routes["/repos/SethGammon/Citadel"] = response
                report = aggregate(client, requested=[repo], live_prs=False)
                self.assertFalse(report["coverage"]["scan_complete"])
                self.assertEqual(report["forks"], [])

    def test_real_metadata_shape_and_verified_external_merge(self):
        client = FakeGitHub().add()
        result = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(result["summary"]["forks_with_metadata"], 1)
        self.assertEqual(result["summary"]["independent_contributions"], 1)
        self.assertEqual(result["summary"]["pr_statuses"]["MERGED"], 1)
        self.assertEqual(result["summary"]["contribution_types"]["UNCLASSIFIED_LEGACY"], 1)
        self.assertEqual(result["forks"][0]["contributions"][0]["contribution_type"], "UNCLASSIFIED_LEGACY")
        self.assertEqual(result["forks"][0]["meta_head_sha"], "b" * 40)
        self.assertEqual(result["forks"][0]["attention"], "DORMANT")
        self.assertFalse(result["historical_inventory_complete"])
        self.assertFalse(result["coverage"]["portfolio_complete"])
        self.assertEqual(result["coverage"]["errors"], 0)
        self.assertTrue(all(not path.startswith(("/write", "/post")) for path in client.seen))
        self.assertIn("MERGED", markdown(result))
        rows = list(csv.reader(io.StringIO(csv_output(result))))
        self.assertEqual(rows[1][9], "MERGED")

    def test_schema_v2_origin_propagates_without_legacy_guess(self):
        client = FakeGitHub().add()
        path = "/repos/opensiro-contributions/Citadel/contents/.opensiro/contributions/citadel-claims.json?ref=" + META_SHA
        record = json.loads(base64.b64decode(client.routes[path]["content"]))
        record.update({
            "schema_version": 2, "contribution_type": "GENERAL_UPSTREAM",
            "classification_rationale": "A first-party source issue identified a need; no prior Index-first prediction was established.",
            "classification_evidence": ["https://github.com/SethGammon/Citadel/issues/1"],
        })
        client.routes[path] = file_blob(record)
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["coverage"]["errors"], 0)
        self.assertEqual(report["coverage"]["unclassified_legacy"], 0)
        self.assertEqual(report["summary"]["contribution_types"]["GENERAL_UPSTREAM"], 1)
        self.assertEqual(report["forks"][0]["contributions"][0]["contribution_type"], "GENERAL_UPSTREAM")
        self.assertIn("GENERAL_UPSTREAM", markdown(report))
        rows = list(csv.reader(io.StringIO(csv_output(report))))
        self.assertEqual(rows[0][6], "contribution_type")
        self.assertEqual(rows[1][6], "GENERAL_UPSTREAM")

    def test_closed_unmerged_and_open_are_distinct(self):
        client = FakeGitHub().add(merged_at=None)
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["summary"]["pr_statuses"]["CLOSED_UNMERGED"], 1)
        client.add(merged_at=None, pr_state="open")
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["summary"]["pr_statuses"]["OPEN"], 1)

    def test_unknown_pr_on_http_error_does_not_become_closed(self):
        client = FakeGitHub().add()
        client.routes["/repos/SethGammon/Citadel/pulls/366"] = APIError(403, "rate limit")
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["summary"]["pr_statuses"]["UNKNOWN"], 1)
        pr = report["forks"][0]["contributions"][0]["external_prs"][0]
        self.assertEqual(pr["reason"], "GITHUB_HTTP_403")
        self.assertEqual(report["coverage"]["pr_readback"], "PARTIAL")
        self.assertFalse(report["coverage"]["scan_complete"])
        self.assertEqual(pr["status"], "UNKNOWN")

    def test_wrong_original_pr_is_unknown_and_not_fetched(self):
        client = FakeGitHub().add(prs=("https://github.com/other/repo/pull/77",))
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        pr = report["forks"][0]["contributions"][0]["external_prs"][0]
        self.assertEqual(pr["reason"], "NOT_ORIGINAL_SOURCE_REPOSITORY")
        self.assertNotIn("/repos/other/repo/pulls/77", client.seen)

    def test_multiple_improvements_one_fork_multiple_prs(self):
        client = FakeGitHub().add(identifiers=("claim-lock", "lock-release"),
                                  prs=("https://github.com/SethGammon/Citadel/pull/366",
                                       "https://github.com/SethGammon/Citadel/pull/367"))
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["summary"]["independent_contributions"], 2)
        self.assertEqual(report["summary"]["linked_unique_external_prs"], 2)
        self.assertEqual(client.seen.count("/repos/SethGammon/Citadel/pulls/366"), 1)

    def test_no_meta_is_missing_not_migrated(self):
        client = FakeGitHub()
        client.routes["/repos/opensiro-contributions/NoMeta"] = {
            "fork": True, "parent": {"full_name": "original/NoMeta"}}
        report = aggregate(client, requested=["opensiro-contributions/NoMeta"], observed_at=TIME)
        self.assertEqual(report["coverage"]["missing_meta"], 1)
        self.assertEqual(report["summary"]["forks_with_metadata"], 0)
        self.assertFalse(report["coverage"]["portfolio_complete"])

    def test_mismatched_parent_does_not_contribute(self):
        client = FakeGitHub().add()
        client.routes["/repos/opensiro-contributions/Citadel"]["parent"]["full_name"] = "other/Citadel"
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["coverage"]["errors"], 1)
        self.assertFalse(report["coverage"]["scan_complete"])
        self.assertEqual(report["summary"]["forks_with_metadata"], 0)

    def test_unexpected_record_failure_is_not_silent(self):
        client = FakeGitHub().add()
        entry = client.routes["/repos/opensiro-contributions/Citadel/contents/.opensiro/contributions/citadel-claims.json?ref=" + META_SHA]
        item = json.loads(base64.b64decode(entry["content"]))
        item["work_state"] = "AUTOMATICALLY_ADOPTED"
        client.routes["/repos/opensiro-contributions/Citadel/contents/.opensiro/contributions/citadel-claims.json?ref=" + META_SHA] = file_blob(item)
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        self.assertEqual(report["coverage"]["errors"], 1)
        self.assertEqual(report["summary"]["forks_with_metadata"], 0)

    def test_only_active_filters_dormant_before_pr_reads(self):
        client = FakeGitHub().add()
        report = aggregate(client, requested=["opensiro-contributions/Citadel"],
                           only_active=True, observed_at=TIME)
        self.assertEqual(report["coverage"]["filtered_by_attention"], 1)
        self.assertEqual(report["summary"]["linked_unique_external_prs"], 0)
        self.assertNotIn("/repos/SethGammon/Citadel/pulls/366", client.seen)

    def test_no_pr_readback_produces_unknown(self):
        client = FakeGitHub().add()
        report = aggregate(client, requested=["opensiro-contributions/Citadel"],
                           live_prs=False, observed_at=TIME)
        self.assertEqual(report["summary"]["pr_statuses"]["UNKNOWN"], 1)
        self.assertNotIn("/repos/SethGammon/Citadel/pulls/366", client.seen)
        self.assertEqual(report["coverage"]["pr_readback"], "NOT_REQUESTED")

    def test_compare_reports_lifecycle_transition_only_when_known(self):
        client = FakeGitHub().add()
        report = aggregate(client, requested=["opensiro-contributions/Citadel"], observed_at=TIME)
        old = json.loads(json.dumps(report))
        old["forks"][0]["contributions"][0]["external_prs"][0]["status"] = "OPEN"
        changes = transitions(report, old)
        self.assertEqual(changes, [{
            "url": "https://github.com/SethGammon/Citadel/pull/366",
            "from": "OPEN", "to": "MERGED"}])
        old["forks"][0]["contributions"][0]["external_prs"][0]["status"] = "UNKNOWN"
        self.assertEqual(transitions(report, old), [])

    def test_reject_repo_outside_org(self):
        with self.assertRaises(ValueError):
            aggregate(FakeGitHub(), requested=["thirdparty/repo"])

    def test_discovery_uses_org_pages_and_warns_about_missing_meta(self):
        client = FakeGitHub().add()
        client.routes["/orgs/opensiro-contributions/repos?per_page=100&page=1&type=all"] = [
            {"full_name": "opensiro-contributions/Citadel"}]
        report = aggregate(client, observed_at=TIME)
        self.assertEqual(report["scope"], "public_organization_repositories")
        self.assertEqual(report["coverage"]["repositories_discovered"], 1)
        self.assertFalse(report["historical_inventory_complete"])


if __name__ == "__main__":
    unittest.main()
