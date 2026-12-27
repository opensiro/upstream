"""Reproduce the three failures of a bounded publication inventory using fixtures."""
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError
from publication_history import publication_history
from roadmap_view import roadmap_view
from test_roadmap_view import Fake, ROOT, FORK, ORIGINAL, META, NOW, CASES, file_blob, state_blob
from test_publication_history import PublicationFake, CASE, publication_event, provider_fixture
from test_publication_archive import archive_fixture, HEAD, ROOT as ARCHIVE_ROOT, STAR, STAR_PR

CURRENT = "example/starnet-next"
OLD = "https://github.com/" + ORIGINAL
ROOT_DIR = ROOT + "/contents/.opensiro?ref=" + META
BASE = f"{ROOT}/contents/.opensiro/issues/{CASE}?ref={META}"
RECORD = f"{ROOT}/contents/.opensiro/contributions/first-result.json?ref={META}"


def pr_source(client, repo, number, identity=31):
    prefix = f"/repos/{repo}"
    client.routes[f"{prefix}/pulls/{number}"] = dict(
        provider_fixture(), number=number, html_url=f"https://github.com/{repo}/pull/{number}",
        review_comments=0, head={"sha": "c" * 40},
        base={"repo": {"id": identity, "full_name": repo, "private": False}})
    for path in (f"issues/{number}/comments", f"pulls/{number}/reviews", f"pulls/{number}/comments"):
        client.routes[f"{prefix}/{path}?per_page=100&page=1"] = []


def renamed():
    client = archive_fixture(Fake().fork())
    del client.routes[CASES]
    client.routes[ROOT]["parent"] = {"full_name": CURRENT, "id": 31, "private": False}
    client.routes["/repos/" + STAR] = dict(client.routes[ROOT]["parent"])
    client.routes[ROOT + "/contents/.opensiro/state.json?ref=" + META] = state_blob(original=STAR)
    client.routes[ROOT_DIR] = [
        {"name": "state.json", "type": "file", "path": ".opensiro/state.json", "sha": "a" * 40}]
    casebook = ARCHIVE_ROOT + "/contents/cases/starnet.md?ref=" + HEAD
    client.routes[casebook] = file_blob(f"- **Original contributor PR:** {STAR_PR}")
    pr_source(client, CURRENT, 56)
    return client


def contribution(**fields):
    client = PublicationFake()
    event = {"schema_version": 1, "kind": "PUBLICATION", "decision": "EXTERNAL_PR_PUBLISHED",
             "contribution_id": "first-result",
             "evidence_urls": [OLD + "/pull/17", OLD + "/issues/2"]}
    client.event(dict(event, **fields), "earlier-pr-published.json")
    record = {"schema_version": 1, "id": "first-result", "original_repository": ORIGINAL,
              "work_state": "DELIVERED", "external_prs": [OLD + "/pull/17"]}
    client.routes[RECORD] = file_blob(json.dumps(record))
    pr_source(client, ORIGINAL, 17)
    return client


class HistoryIntegrity(unittest.TestCase):
    def read(self, client, **kwargs):
        return publication_history(client, requested=[FORK], observed_at=NOW, **kwargs)

    def test_only_direct_pinned_evidence_is_opaque(self):
        entry = {"path": f".opensiro/issues/{CASE}/evidence",
                 "type": "dir", "name": "evidence", "sha": "4"*40}
        for change in ({}, {"name": "more"}, {"path": ".opensiro/issues/other/evidence"},
                       {"type": "symlink"}, {"sha": "short"}, {"sha": None}):
            client = PublicationFake()
            client.routes[BASE].append(dict(entry, **change))
            report = self.read(client)
            self.assertEqual(report["coverage"]["scan_complete"], not change, change)
            self.assertFalse(any("/evidence" in route for route in client.seen))
            self.assertEqual(report["publications"], [])
        client = PublicationFake()
        client.routes[BASE].extend([entry, entry])
        self.assertFalse(self.read(client)["coverage"]["scan_complete"])

    def test_evidence_directory_does_not_replace_top_level_documents(self):
        client = Fake().fork().case(CASE, {})
        client.routes[BASE] = [{"path": f".opensiro/issues/{CASE}/evidence",
                               "type": "dir", "name": "evidence", "sha": "4"*40}]
        self.assertFalse(self.read(client)["coverage"]["scan_complete"])

    def test_case_less_contribution_stays_separate_from_later_roadmap(self):
        client = contribution().event(publication_event()).verified_issue()
        report = self.read(client)
        self.assertTrue(report["coverage"]["scan_complete"], report["warnings"])
        by_kind = {item["kind"]: item for item in report["publications"]}
        self.assertEqual(set(by_kind), {"original_issue", "original_pr"})
        self.assertEqual(by_kind["original_issue"]["case_id"], CASE)
        pr = by_kind["original_pr"]
        self.assertIsNone(pr["case_id"])
        self.assertEqual(pr["contribution_id"], "first-result")
        self.assertEqual(pr["url"], OLD + "/pull/17")
        self.assertEqual(pr["contribution_blob_sha"], "a"*40)
        self.assertEqual(pr["provider"]["status"], "OPEN")
        self.assertIn(RECORD, client.seen)

    def test_archive_counts_only_its_own_unmatched_publications(self):
        for url, expected in ((STAR_PR, 1), (OLD + "/pull/17", 0)):
            with self.subTest(archived=url):
                client = archive_fixture(contribution())
                casebook = ARCHIVE_ROOT + "/contents/cases/starnet.md?ref=" + HEAD
                client.routes[casebook] = file_blob(f"- **Original contributor PR:** {url}")
                source = STAR if url == STAR_PR else ORIGINAL
                result = self.read(client, include_archive=True, candidate_original=source,
                                   candidate_title="A new title", candidate_case="other",
                                   live=False, search=False)
                scope = result["coverage"]["archive"]
                self.assertEqual(scope["status"], "CHECKED_BOUNDED")
                self.assertEqual(scope["candidate_records"], 1)
                self.assertEqual(scope["unmatched_records"], expected)
                self.assertEqual(len(result["publications"]), 1 + scope["unmatched_records"])
                self.assertFalse(result["preflight"]["permits_automatic_publication"])

    def test_pinned_contribution_requires_integer_version_and_matching_fork(self):
        for fields in ({"schema_version": True}, {"schema_version": 1.0},
                       {"working_fork": "opensiro-contributions/another"}):
            with self.subTest(fields=fields):
                client = contribution()
                record = {"schema_version": 1, "id": "first-result", "original_repository": ORIGINAL,
                          "work_state": "DELIVERED", "external_prs": [OLD + "/pull/17"]}
                client.routes[RECORD] = file_blob(json.dumps(dict(record, **fields)))
                report = self.read(client)
                self.assertFalse(report["coverage"]["scan_complete"])
                self.assertEqual(report["publications"], [])

    def test_multiple_cases_do_not_multiply_one_contribution(self):
        client = contribution().case("another", {"README.md": "# Another"})
        report = self.read(client)
        self.assertTrue(report["coverage"]["scan_complete"], report["warnings"])
        self.assertEqual(len(report["publications"]), 1)
        self.assertIsNone(report["publications"][0]["case_id"])

    def test_ambiguous_events_or_mismatched_metadata_never_pass(self):
        for fields in ({"evidence_urls": [OLD + "/issues/2"]},
                       {"evidence_urls": [OLD + "/pull/1", OLD + "/pull/17"]},
                       {"evidence_urls": ["https://github.com/other/product/pull/17"]},
                       {"evidence_urls": [OLD + "/pull/99"]},
                       {"evidence_urls": [OLD + "/pull/17", "https://github.com/x/y/pull/1"]},
                       {"schema_version": True}, {"schema_version": 3},
                       {"contribution_id": "../other"}, {"contribution_id": None},
                       {"original_issue_url": OLD + "/issues/2"},
                       {"working_fork": "opensiro-contributions/other"},
                       {"original_repository": "other/repo"}):
            with self.subTest(fields=fields):
                report = self.read(contribution(**fields))
                self.assertFalse(report["coverage"]["scan_complete"])
                self.assertEqual(report["publications"], [])
        for bad in (APIError(404, "absent"), file_blob("{}"), file_blob("[]")):
            client = contribution()
            client.routes[RECORD] = bad
            self.assertFalse(self.read(client)["coverage"]["scan_complete"])

    def test_identity_conflicts_on_same_publication_keep_coverage_incomplete(self):
        client = contribution()
        different = {"id": "second", "original_repository": ORIGINAL,
                     "schema_version": 1, "work_state": "DELIVERED", "external_prs": [OLD + "/pull/17"]}
        client.routes[RECORD.replace("first-result", "second")] = file_blob(json.dumps(different))
        client.event({"kind": "PUBLICATION", "schema_version": 1, "decision": "EXTERNAL_PR_PUBLISHED",
                      "contribution_id": "second", "evidence_urls": [OLD + "/pull/17"]},
                     "second-pr-published.json")
        self.assertFalse(self.read(client)["coverage"]["scan_complete"])

    def test_renamed_pr_in_an_offline_scan_has_no_verified_outcome(self):
        result = self.read(renamed(), include_archive=True, candidate_original=CURRENT,
                           candidate_title="A new title", candidate_case="other", live=False, search=False)
        self.assertFalse(result["coverage"]["scan_complete"])
        self.assertEqual(result["publications"][0]["provider"]["status"], "UNVERIFIED")
        self.assertFalse(result["preflight"]["permits_automatic_publication"])

    def test_confirmed_rename_without_cases_retains_old_url_and_current_parent(self):
        client = renamed()
        result = self.read(client, include_archive=True, candidate_original=CURRENT,
                           candidate_title="A new title", candidate_case="other", search=False)
        self.assertTrue(result["coverage"]["scan_complete"], result["warnings"])
        self.assertEqual(result["coverage"]["no_issues_directory"], 1)
        self.assertEqual(result["cases"], [])
        self.assertEqual(len(result["publications"]), 1)
        pr = result["publications"][0]
        self.assertEqual(pr["recorded_urls"], [STAR_PR])
        self.assertEqual(pr["url"], f"https://github.com/{CURRENT}/pull/56")
        self.assertEqual(pr["renamed_repository_id"], 31)
        self.assertEqual(pr["original_repository"], CURRENT)
        self.assertEqual(pr["provider"]["status"], "OPEN")
        self.assertFalse(result["preflight"]["permits_automatic_publication"])

    def test_changed_parent_id_or_hidden_case_never_inherits_a_rename(self):
        for kind in ("different parent", "private", "stale state", "cases", "masked", "denied"):
            client = renamed()
            if kind == "different parent":
                client.routes["/repos/" + STAR]["id"] = 32
            if kind == "private":
                client.routes["/repos/" + STAR]["private"] = True
            if kind == "stale state":
                client.routes[ROOT_DIR][0]["sha"] = "b"*40
            if kind == "cases":
                client.routes[CASES] = []
            if kind == "masked":
                client.routes[ROOT_DIR].append(
                    {"name": "issues", "path": ".opensiro/issues", "type": "dir"})
            if kind == "denied":
                client.routes[CASES] = APIError(403, "denied")
            report = roadmap_view(client, requested=[FORK], observed_at=NOW)
            self.assertFalse(report["coverage"]["scan_complete"], kind)
            self.assertFalse(report.get("verified_renames"))

    def test_redirect_must_also_match_live_pull_request_identity(self):
        for field, value in (("id", 999), ("private", True), ("full_name", "example/other")):
            client = renamed()
            client.routes[f"/repos/{CURRENT}/pulls/56"]["base"]["repo"][field] = value
            result = self.read(client, include_archive=True, candidate_original=CURRENT,
                               candidate_title="A new title", candidate_case="other", search=False)
            self.assertFalse(result["coverage"]["scan_complete"])
            self.assertEqual(result["publications"][0]["provider"]["status"], "UNVERIFIED")
