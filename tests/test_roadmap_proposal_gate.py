"""Regression: a syntactically valid local Roadmap is not a persisted approval source."""
import base64
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError
from assessment_freshness import verify_assessment_freshness, INDEX
from roadmap_proposal_gate import (BLOCKED, VERIFIED, digest, verify_persisted_case,
                                    review_evidence_sha256)
from publication_history import attach_roadmap_gate, candidate_snapshot, apply_recheck
from validate_public_issue_payload import (verify_issue_approval_case, main as payload_main)
from validate_roadmap_publication import check_publication_ready
from test_roadmap_publication_template_gate import PROPOSAL, fill

FORK = "opensiro-contributions/synthetic"
ORIGINAL = "example/harness"
CASE = "case-example"
REF = "b" * 40
HEAD = "a" * 40
TITLE = "Proposal: scheduled option review for Synthetic — Opensiro VSM architecture review"
BODY = b"# Exact original proposal\n"
DEST = "https://github.com/" + ORIGINAL
PREFIX = ".opensiro/issues/" + CASE + "/"
INDEX_REF = "b" * 40
CURRENT_INDEX = "e" * 40
ASSESSMENT_PATH = "assessments/ex/example.md"
REVIEW_REF = "d" * 40
TODAY = datetime.now(timezone.utc).date()


class Provider:
    def __init__(self):
        self.routes = {}
        self.calls = []
        self.routes["/repos/" + FORK] = {
            "full_name": FORK, "fork": True, "parent": {"full_name": ORIGINAL}}
        self.routes["/repos/" + ORIGINAL] = {
            "full_name": ORIGINAL, "default_branch": "main"}
        self.routes["/repos/" + FORK + "/git/ref/heads/opensiro/meta"] = {"object": {"sha": REF}}
        self.routes["/repos/" + ORIGINAL + "/git/ref/heads/main"] = {"object": {"sha": HEAD}}
        self.store(".opensiro/state.json", json.dumps({
            "schema_version": 1, "working_fork": FORK, "original_repository": ORIGINAL,
            "attention": "ACTIVE", "owner_control": "ALLOW"}))

    def store(self, name, text):
        raw = text.encode("utf-8") if isinstance(text, str) else text
        self.routes["/repos/" + FORK + "/contents/" + name + "?ref=" + REF] = {
            "type": "file", "encoding": "base64",
            "content": base64.b64encode(raw).decode("ascii"), "sha": "c" * 40}

    def index_file(self, path, text, ref=CURRENT_INDEX, sha="c" * 40):
        self.routes["/repos/" + INDEX + "/contents/" + path + "?ref=" + ref] = {
            "type": "file", "encoding": "base64",
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"), "sha": sha}

    def index_assessment(self, reviewed=TODAY, extra="", status="included", review_ref=REVIEW_REF):
        self.routes["/repos/" + INDEX + "/git/ref/heads/main"] = {"object": {"sha": CURRENT_INDEX}}
        raw = ("---\nharness_id: example\nrepository: https://github.com/" + ORIGINAL
               + "\nreview_ref: " + review_ref + "\nreviewed_at: " + reviewed.isoformat()
               + "\nstatus: " + status + "\nprofile_version: 0.2.4\nassessment_procedure_version: 0.3.8"
               + "\nautonomy_s1: A\nautonomy_s2: A\nautonomy_s3: A(P)\nautonomy_s3_star: A"
               + "\nautonomy_s4: —\nautonomy_s5: P\n" + extra + "---\n# Example\n")
        for ref in (INDEX_REF, CURRENT_INDEX):
            self.index_file(ASSESSMENT_PATH, raw, ref)
        self.index_file("data/catalog.psv", "harness_id|repository|review_ref\nexample|https://github.com/" + ORIGINAL + "|" + review_ref + "\n")

    def get(self, url):
        self.calls.append(url)
        if url not in self.routes:
            raise APIError(404, "missing fixture: " + url)
        return copy.deepcopy(self.routes[url])


def scan(action="original_issue"):
    return {"scope": "selected_repositories",
            "coverage": {"scan_complete": True, "archive": {"status": "CHECKED_BOUNDED",
                            "head": "e" * 40}},
            "cases": [{"original_repository": ORIGINAL, "working_fork": FORK,
                       "id": CASE, "meta_head_sha": REF}],
            "publications": [], "warnings": [],
            "preflight": {"original": ORIGINAL, "case_id": CASE,
                          "candidate_title": TITLE, "candidate_kind": action,
                          "status": "NEW_PROPOSAL" if action == "original_issue" else "HISTORY_UNVERIFIED",
                          "search_errors": [], "reasons": [], "possible_overlaps": [],
                          "original_search_results": [], "user_visible_delta": "distinct outcome"}}


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.case = Path(self.temp.name) / ".opensiro" / "issues" / CASE
        self.case.mkdir(parents=True)
        self.client = Provider()
        self.client.index_assessment()
        self.report = scan()
        self.history = review_evidence_sha256(self.report, HEAD, DEST)
        self.files = {
            "README.md": "# Case\n[roadmap.md](roadmap.md) [issue.md](issue.md) "
                         "[constructor-sufficiency.md](constructor-sufficiency.md)\n",
            "roadmap.md": self.receipt(),
            "issue.md": fill("FORK_CAPABILITY_ROADMAP_ISSUE.md"),
            "constructor-sufficiency.md": fill("ROADMAP_AI_CONSTRUCTOR_CONTRACT.md"),
            "original-issue-draft.md": BODY.decode("utf-8"),
        }
        for name, data in self.files.items():
            (self.case / name).write_text(data, encoding="utf-8")
            self.client.store(PREFIX + name, data)

    def tearDown(self):
        self.temp.cleanup()

    def receipt(self, action="original_issue", destination=DEST, history=None):
        return PROPOSAL.replace("Accepted reviewed at: 2026-11-16", "Accepted reviewed at: " + TODAY.isoformat()) + "\n- Assessment freshness source HEAD: " + HEAD + "\n- Assessment source relevance: NO_MATERIAL_DRIFT\n- Assessment source evidence: compared https://github.com/" + ORIGINAL + "/compare/" + REVIEW_REF + "..." + HEAD + "; no relevant architectural change.\n## External proposal reconciliation\n" + "\n".join([
            "- Publication review source HEAD: " + HEAD,
            "- Publication review action: " + action,
            "- Publication review destination: " + destination,
            "- Publication review title SHA256: " + digest(TITLE.encode("utf-8")),
            "- Publication review history SHA256: " + (history or self.history),
            "- Publication review resolution: " + ("REUSE_EXISTING" if action == "original_issue_comment"
                                                  else "NEW_DISTINCT_OUTCOME"),
            "- Publication review rationale: Native alternatives and previous evidence were reconciled in this synthetic fixture.",
        ]) + "\n"

    def verify(self, **overrides):
        args = dict(client=self.client, fork=FORK, case_id=CASE, case_ref=REF,
                    original=ORIGINAL, source_head=HEAD, action="original_issue",
                    destination=DEST, title=TITLE, body=BODY, history_sha=self.history,
                    local_case=self.case)
        args.update(overrides)
        return verify_persisted_case(**args)

    def attach(self, **overrides):
        args = dict(client=self.client, report=self.report, case_ref=REF, body=BODY,
                    source_before=HEAD)
        args.update(overrides)
        attach_roadmap_gate(**args)
        return self.report["roadmap_gate"]

    def test_freshness_boundary_and_stale_round_rejection(self):
        receipt = self.receipt()
        for age, allowed in ((30, True), (31, False), (66, False), (-1, False)):
            with self.subTest(age=age):
                reviewed = TODAY - timedelta(days=age)
                self.client.index_assessment(reviewed)
                changed = receipt.replace("Accepted reviewed at: " + TODAY.isoformat(),
                                          "Accepted reviewed at: " + reviewed.isoformat())
                if allowed:
                    self.assertEqual(verify_assessment_freshness(
                        self.client, changed, ORIGINAL, HEAD, today=TODAY)["latest_verified_review_date"],
                        reviewed.isoformat())
                else:
                    with self.assertRaisesRegex(ValueError, "review age"):
                        verify_assessment_freshness(self.client, changed, ORIGINAL, HEAD, today=TODAY)

    def test_newly_detected_drift_or_missing_source_check_blocks_outward_gate(self):
        for status in ("MATERIAL_DRIFT", "UNKNOWN"):
            self.client.store(PREFIX + "roadmap.md", self.receipt().replace("NO_MATERIAL_DRIFT", status))
            self.assertEqual(self.attach()["status"], BLOCKED)
            self.assertIn("source relevance", self.report["roadmap_gate"]["reason"])
        self.client.store(PREFIX + "roadmap.md", self.receipt().replace(
            "- Assessment freshness source HEAD: " + HEAD, "- Assessment freshness source HEAD: " + REVIEW_REF))
        self.assertEqual(self.attach()["status"], BLOCKED)

    def test_new_index_blob_invalidates_prior_outward_case(self):
        self.client.routes["/repos/" + INDEX + "/contents/" + ASSESSMENT_PATH + "?ref=" + CURRENT_INDEX]["sha"] = "f" * 40
        self.assertEqual(self.attach()["status"], BLOCKED)
        self.assertIn("assessment changed", self.report["roadmap_gate"]["reason"])

    def test_later_round_requires_successful_matching_ledger_event(self):
        for size in (40, 64):
            with self.subTest(size=size):
                self.check_later_round("9" * size)

    def check_later_round(self, round_ref):
        reviewed = TODAY - timedelta(days=66)
        checked = TODAY - timedelta(days=10)
        self.client.index_assessment(reviewed, extra=(
            "last_checked_at: " + checked.isoformat() + "\nlast_checked_ref: " + round_ref
            + "\nlast_reassessment_round: R2\n"))
        receipt = self.receipt().replace("Accepted reviewed at: " + TODAY.isoformat(),
                                         "Accepted reviewed at: " + reviewed.isoformat()).replace(
                                         "/compare/" + REVIEW_REF, "/compare/" + round_ref)
        header = "round_id|harness_id|checked_ref|accepted_review_ref|checked_at|profile_version|assessment_procedure_version|outcome\n"
        row = "|".join(("R2", "example", round_ref, REVIEW_REF, checked.isoformat(), "0.2.4", "0.3.8", "no-material-change"))
        self.client.index_file("data/reassessment-history.psv", header + row + "\n")
        self.assertEqual(verify_assessment_freshness(
            self.client, receipt, ORIGINAL, HEAD, today=TODAY)["latest_verified_review_ref"], round_ref)
        self.client.index_file("data/reassessment-history.psv", header + row.replace("no-material-change", "blocked") + "\n")
        with self.assertRaisesRegex(ValueError, "ledger mismatch"):
            verify_assessment_freshness(self.client, receipt, ORIGINAL, HEAD, today=TODAY)

    def test_full_original_revisions_survive_the_persisted_gate(self):
        head, review = HEAD + "1" * 24, REVIEW_REF + "2" * 24
        self.client.routes["/repos/" + ORIGINAL + "/git/ref/heads/main"]["object"]["sha"] = head
        self.client.index_assessment(review_ref=review)
        history = review_evidence_sha256(self.report, head, DEST)
        receipt = self.receipt(history=history).replace(HEAD, head).replace(REVIEW_REF, review)
        (self.case / "roadmap.md").write_text(receipt, encoding="utf-8")
        self.client.store(PREFIX + "roadmap.md", receipt)
        proof = self.verify(source_head=head, history_sha=history)
        self.assertEqual(proof["status"], VERIFIED)
        self.assertEqual(proof["source_head"], head)
        self.assertEqual(candidate_snapshot(self.client, self.report, BODY)["original_head"], head)
        with self.assertRaises(ValueError):
            self.verify(source_head=head[:40], history_sha=history)
        with self.assertRaises(ValueError):
            self.verify(source_head=head, history_sha=history, case_ref=REF + "0" * 24)

    def test_review_evidence_does_not_match_a_longer_revision_by_prefix(self):
        for ref in (HEAD, REVIEW_REF):
            start, evidence = self.receipt().split("- Assessment source evidence: ")
            receipt = start + "- Assessment source evidence: " + evidence.replace(ref, ref + "0" * 24)
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "source relevance"):
                verify_assessment_freshness(self.client, receipt, ORIGINAL, HEAD, today=TODAY)

    def test_current_committed_case_and_exact_payload_pass(self):
        proof = self.verify()
        self.assertEqual(proof["status"], VERIFIED)
        self.assertIn("/blob/" + REF + "/", proof["roadmap_url"])
        self.assertEqual(proof["body_sha256"], digest(BODY))
        self.assertEqual(proof["target_transition"], "S4=— -> S4=C")

    def test_hypothetical_go_needs_evidence_passes_without_empirical_benefit(self):
        proof = self.verify()
        self.assertEqual(proof["status"], VERIFIED)
        self.assertEqual(proof["proposal_decision"], "GO")
        self.assertEqual(proof["research_disposition"], "NEEDS_EVIDENCE")
        self.assertEqual(proof["promotion_decision"], "OWNER_RESERVED")
        self.assertIs(proof["empirical_benefit_required_for_roadmap_proposal"], False)

    def test_hermes_regression_local_valid_but_stored_roadmap_stale(self):
        self.assertEqual(check_publication_ready(self.case), [])
        self.client.store(PREFIX + "roadmap.md", PROPOSAL)
        with self.assertRaisesRegex(ValueError, "local case differs from committed bytes"):
            self.verify()
        self.assertEqual(self.attach()["status"], BLOCKED)
        self.assertIn("missing/ambiguous canonical", self.report["roadmap_gate"]["reason"])

    def test_claimed_case_ref_cannot_be_old(self):
        self.client.routes["/repos/" + FORK + "/git/ref/heads/opensiro/meta"] = {
            "object": {"sha": "d" * 40}}
        with self.assertRaisesRegex(ValueError, "current opensiro/meta HEAD"):
            self.verify()

    def test_missing_remote_file_and_pause_fail_closed(self):
        del self.client.routes["/repos/" + FORK + "/contents/" + PREFIX + "README.md?ref=" + REF]
        self.assertEqual(self.attach()["status"], BLOCKED)
        self.client.store(".opensiro/state.json", json.dumps({
            "schema_version": 1, "working_fork": FORK, "original_repository": ORIGINAL,
            "attention": "ACTIVE", "owner_control": "PAUSE"}))
        with self.assertRaisesRegex(ValueError, "ACTIVE/ALLOW"):
            self.verify()

    def test_source_head_drift_and_history_drift_fail(self):
        with self.assertRaisesRegex(ValueError, "history SHA256"):
            self.verify(history_sha="f" * 64)
        self.client.routes["/repos/" + ORIGINAL + "/git/ref/heads/main"] = {
            "object": {"sha": "d" * 40}}
        with self.assertRaisesRegex(ValueError, "original HEAD changed"):
            self.verify()

    def test_changed_outbound_bytes_and_title_fail(self):
        with self.assertRaisesRegex(ValueError, "exact outbound body"):
            self.verify(body=BODY + b"changed")
        with self.assertRaisesRegex(ValueError, "title SHA256"):
            self.verify(title=TITLE + " edited")

    def test_duplicate_review_fields_are_not_accepted(self):
        self.client.store(PREFIX + "roadmap.md", self.receipt()
                          + "- Publication review source HEAD: " + HEAD + "\n")
        with self.assertRaisesRegex(ValueError, "missing/ambiguous canonical"):
            self.verify(local_case=None)

    def test_history_scan_is_preparation_only_without_case_ref(self):
        result = self.attach(case_ref=None)
        self.assertEqual(result["status"], BLOCKED)
        self.assertEqual(self.report["review_evidence_sha256"], self.history)

    def test_reconciliation_digest_stable_across_case_persistence_but_not_new_evidence(self):
        report = copy.deepcopy(self.report)
        report["cases"][0]["meta_head_sha"] = "f" * 40
        report["generated_at"] = "later"
        report["coverage"]["events_seen"] = 1  # a non-publication preparation event
        self.assertEqual(review_evidence_sha256(report, HEAD, DEST), self.history)
        report["preflight"]["possible_overlaps"] = [{"url": DEST + "/issues/17", "reason": "RELATED"}]
        self.assertNotEqual(review_evidence_sha256(report, HEAD, DEST), self.history)

    def test_changed_overlap_requires_fresh_canonical_record(self):
        self.report["preflight"]["possible_overlaps"] = [{"url": DEST + "/issues/17", "reason": "RELATED"}]
        self.report["preflight"]["status"] = "POSSIBLE_OVERLAP"
        self.assertEqual(self.attach()["status"], BLOCKED)
        self.assertIn("history SHA256", self.report["roadmap_gate"]["reason"])

    def test_prior_publication_and_partial_scan_block(self):
        for status in ("ALREADY_PUBLISHED", "REUSE_EXISTING", "HISTORY_UNVERIFIED"):
            with self.subTest(status=status):
                self.report["preflight"]["status"] = status
                self.assertEqual(self.attach()["status"], BLOCKED)
        self.report["preflight"]["status"] = "NEW_PROPOSAL"
        self.report["coverage"]["scan_complete"] = False
        self.assertEqual(self.attach()["status"], BLOCKED)

    def test_existing_issue_comment_requires_exact_target_and_body(self):
        self.report = scan("original_issue_comment")
        dest = DEST + "/issues/17"
        self.client.routes["/repos/" + ORIGINAL + "/issues/17"] = {
            "html_url": dest, "state": "open", "updated_at": "2026-11-24T00:00:00Z",
            "title": "Native existing request", "body": "Existing need", "comments": 0}
        self.assertEqual(self.attach(destination=dest)["status"], BLOCKED)
        history = self.report["review_evidence_sha256"]
        self.client.store(PREFIX + "roadmap.md", self.receipt("original_issue_comment", dest, history))
        self.client.store(PREFIX + "maintainer-comment-draft.md", BODY)
        self.assertEqual(self.attach(destination=dest)["status"], VERIFIED)
        self.assertEqual(self.report["preflight"]["status"], "HISTORY_UNVERIFIED")
        self.assertEqual(self.attach(destination=DEST + "/issues/18")["status"], BLOCKED)

    def test_discussion_requires_committed_separate_draft(self):
        self.report = scan("original_discussion")
        self.assertEqual(self.attach()["status"], BLOCKED)
        history = self.report["review_evidence_sha256"]
        self.client.store(PREFIX + "roadmap.md", self.receipt("original_discussion", DEST, history))
        self.assertEqual(self.attach()["status"], BLOCKED)
        self.client.store(PREFIX + "original-discussion-draft.md", BODY)
        self.assertEqual(self.attach()["status"], VERIFIED)

    def test_payload_gate_reads_remote_again_and_binds_report(self):
        self.assertEqual(self.attach()["status"], VERIFIED)
        self.report["candidate_snapshot"] = candidate_snapshot(self.client, self.report, BODY)
        proof = verify_issue_approval_case(self.client, self.report, "original", self.case,
                                           ORIGINAL, REF, TITLE, BODY, HEAD)
        self.assertEqual(proof["status"], VERIFIED)
        report2 = copy.deepcopy(self.report)
        report2["preflight"]["user_visible_delta"] = "different evidence"
        with self.assertRaisesRegex(ValueError, "digest"):
            verify_issue_approval_case(self.client, report2, "original", self.case,
                                       ORIGINAL, REF, TITLE, BODY, HEAD)
        with self.assertRaisesRegex(ValueError, "snapshot"):
            verify_issue_approval_case(self.client, self.report, "original", self.case,
                                       ORIGINAL, REF, TITLE, BODY + b"edited", HEAD)

    def test_prepost_snapshot_detects_metadata_drift(self):
        self.assertEqual(self.attach()["status"], VERIFIED)
        self.report["candidate_snapshot"] = candidate_snapshot(self.client, self.report, BODY)
        new = copy.deepcopy(self.report)
        new["cases"][0]["meta_head_sha"] = "f" * 40
        new["roadmap_gate"] = {"status": BLOCKED, "reason": "metadata changed"}
        new["candidate_snapshot"] = candidate_snapshot(self.client, new, BODY)
        self.assertEqual(apply_recheck(new, self.report)["recheck"]["status"],
                         "CHANGED_OR_UNVERIFIED")

    def test_cli_local_pass_never_masquerades_as_approval(self):
        title_path = self.case / "title.txt"
        body_path = self.case / "original-issue-draft.md"
        title_path.write_text(TITLE + "\n", encoding="utf-8")
        args = ["validate_public_issue_payload", "--kind", "original",
                "--case-dir", str(self.case), "--repo", ORIGINAL,
                "--case-ref", REF, "--source-head", HEAD,
                "--title-file", str(title_path), "--body-file", str(body_path)]
        # Structural pass is isolated here: the original regression was exactly
        # a successful local payload check with no verified remote commit.
        with patch("validate_public_issue_payload.check_payload", return_value=[]):
            for extra, code, marker in (([], 1, BLOCKED),
                                        (["--draft-only"], 0, "LOCAL_DRAFT_PAYLOAD_PASS_NOT_APPROVAL_READY")):
                with self.subTest(extra=extra), patch.object(sys, "argv", args + extra):
                    out = StringIO()
                    with redirect_stdout(out):
                        self.assertEqual(payload_main(), code)
                    self.assertIn(marker, out.getvalue())


if __name__ == "__main__":
    unittest.main()
