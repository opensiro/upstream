"""Deterministic, network-free checks for Index-first roadmap selection."""
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import APIError
from roadmap_select import hypotheses, index_text, load_index, shortlist, rank, live_screen, markdown

SHA = "b" * 40
ORIGINAL = "sample/orchestra"
FORK = "opensiro-contributions/orchestra"
WHEN = datetime(2026, 11, 18, tzinfo=timezone.utc)
RANKINGS = """# Index accepted rows
| Rank | Harness | Period | Agent-owned | Metasystem A | C | P | ? | Vector |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 5 | <a id="orchestra"></a>[Orchestra](assessments/or/orchestra.md) ([source](https://github.com/sample/orchestra)) | 2026-Q4 | 1/6 | 0/5 | 1 | 0 | 0 | `A C — — — —` |
| 4 | <a id="reviewer"></a>[Reviewer](assessments/re/reviewer.md) ([source](https://github.com/sample/reviewer)) | 2026-Q4 | 3/6 | 2/5 | 0 | 1 | 0 | `A A A — — P` |
"""
TLDR = """# Included assessments in catalog order
| <a id="reviewer"></a>[Reviewer](assessments/re/reviewer.md) ([source](https://github.com/sample/reviewer)) | 2026-Q4 | A | A | A | — | — | P | Review. |
| <a id="orchestra"></a>[Orchestra](assessments/or/orchestra.md) ([source](https://github.com/sample/orchestra)) | 2026-Q4 | A | C | — | — | — | — | Compose. |
"""
CATALOG = """catalog_position|harness_id|project_name|repository|repository_created_at|source_membership|review_ref|pinned_at
1|orchestra|Orchestra|https://github.com/sample/orchestra|2026-10-01T00:00:00Z|adapted-source|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|2026-11-18
2|reviewer|Reviewer|https://github.com/sample/reviewer|2026-10-01T00:00:00Z|adapted-source|cccccccccccccccccccccccccccccccccccccccc|2026-11-16
"""
STARS = {"schema_version": 1, "records": [
    {"harness_id": "orchestra", "stars": 100, "fetch_status": "ok"},
    {"harness_id": "reviewer", "stars": 10000, "fetch_status": "ok"}]}
METRICS = {"schema_version": 1, "corpus": {"included_assessments": 2, "catalog_entries": 2}}
SIGNATURES = "catalog_position|harness_id|signature\n1|orchestra|Compose.\n2|reviewer|Review.\n"


class FakeGitHub:
    def __init__(self):
        self.routes = {}
        self.reads = []

    def get(self, path):
        self.reads.append(path)
        if path not in self.routes:
            raise APIError(404, "missing route " + path)
        value = self.routes[path]
        if isinstance(value, Exception):
            raise value
        return value

    def add_original(self, original=ORIGINAL, license_id="MIT"):
        self.routes["/repos/" + original] = {
            "full_name": original, "license": {"spdx_id": license_id},
            "pushed_at": "2026-11-18T12:00:00Z", "archived": False,
            "disabled": False, "has_issues": True, "stargazers_count": 150}
        self.routes["/repos/" + original +
                    "/issues?state=open&per_page=100&sort=updated&direction=desc"] = [
            {"title": "Shared browser agents race over resource leases",
             "html_url": "https://github.com/" + original + "/issues/8",
             "updated_at": "2026-11-16T00:00:00Z"},
            {"title": "Feature request unrelated to S3",
             "html_url": "https://github.com/" + original + "/issues/7"},
            {"title": "PR in issue sample", "pull_request": {"url": "..."},
             "html_url": "https://github.com/" + original + "/pull/9"}]
        return self


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        d = Path(self.temp.name)
        (d / "data").mkdir()
        (d / "RANKINGS.md").write_text(RANKINGS)
        (d / "TLDR.md").write_text(TLDR)
        (d / "data" / "catalog.psv").write_text(CATALOG)
        (d / "data" / "github-stars.json").write_text(json.dumps(STARS))
        (d / "data" / "metrics.json").write_text(json.dumps(METRICS))
        (d / "data" / "signatures.psv").write_text(SIGNATURES)
        self.path = d

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
             "-c", "commit.gpgsign=false", *args], cwd=self.path, text=True).strip()

    def pin(self):
        if not (self.path / ".git").exists():
            self.git("init", "--quiet", "--object-format=sha1")
        self.git("add", "-A")
        return self.git("commit-tree", self.git("write-tree"), "-m", "Index fixture")

    def load(self):
        return load_index(FakeGitHub(), self.path, self.pin())[1]

    def test_local_pin_reads_the_commit_despite_later_edits_and_another_checkout(self):
        first = self.pin()
        (self.path / "data/catalog.psv").write_text(CATALOG.replace("a" * 40, "d" * 40))
        second = self.pin()
        self.git("update-ref", "HEAD", second)
        client = FakeGitHub()
        self.assertEqual(load_index(client, self.path, first)[1][0]["review_ref"], "a" * 40)
        (self.path / "TLDR.md").write_text("dirty")
        self.assertEqual(load_index(client, self.path, second)[1][0]["review_ref"], "d" * 40)
        self.assertEqual((self.path / "TLDR.md").read_text(), "dirty")
        self.assertEqual(self.git("rev-parse", "HEAD"), second)
        self.assertEqual(client.reads, [])

    def test_missing_local_commit_tree_or_export_cannot_trigger_live_screening(self):
        client = FakeGitHub()
        with self.assertRaisesRegex(ValueError, "Git"):
            rank(client, index_dir=self.path, index_sha=SHA)
        commit = self.pin()
        for ref in (SHA, self.git("rev-parse", commit + "^{tree}")):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "Index commit"):
                rank(client, index_dir=self.path, index_sha=ref)
        self.assertEqual(client.reads, [])

    def test_missing_blob_at_pin_is_not_filled_from_checkout(self):
        path = self.path / "data/metrics.json"
        path.unlink()
        commit = self.pin()
        path.write_text(json.dumps(METRICS))
        with self.assertRaisesRegex(ValueError, "metrics.json"):
            load_index(FakeGitHub(), self.path, commit)

    def test_unknown_functions_are_not_roadmap_targets(self):
        self.assertEqual(hypotheses(["A", "A", "A", "?", "?", "?"]), {})
        self.assertEqual(hypotheses(["A", "A", "A", "?", "—", "?"]), {"s4": 4})
        self.assertEqual(hypotheses(["A", "?", "?", "?", "?", "?"]), {})

    def test_only_included_index_rankings_and_exact_pin(self):
        records = self.load()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["vector"], ["A", "C", "—", "—", "—", "—"])
        self.assertEqual(records[0]["review_ref"], "a" * 40)
        with self.assertRaises(ValueError):
            load_index(FakeGitHub(), self.path)
        with self.assertRaises(ValueError):
            load_index(FakeGitHub(), self.path, "main")

    def test_full_source_ids_do_not_change_the_index_pin_contract(self):
        path = self.path / "data/catalog.psv"
        long_ref = "a" * 40 + "F" * 24
        path.write_text(CATALOG.replace("a" * 40, long_ref))
        rows = self.load()
        self.assertEqual([row["review_ref"] for row in rows], [long_ref, "c" * 40])
        with self.assertRaisesRegex(ValueError, "Index commit pin"):
            load_index(FakeGitHub(), self.path, long_ref)
        for ref in ("", "a" * 39, "a" * 41, "a" * 63, "a" * 65, "z" * 64):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "review_ref"):
                path.write_text(CATALOG.replace("a" * 40, ref))
                self.load()

    def test_index_catalog_mismatch_is_fatal(self):
        p = self.path / "data/catalog.psv"
        p.write_text(p.read_text().replace("sample/orchestra", "another/orchestra"))
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.load()

    def test_partial_rankings_never_reach_live_screening(self):
        first = next(line for line in RANKINGS.splitlines() if 'id="orchestra"' in line)
        for change in ("", first.replace("id=", "name=")):
            client = FakeGitHub()
            (self.path / "RANKINGS.md").write_text(RANKINGS.replace(first, change))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "included_assessments"):
                rank(client, index_dir=self.path, index_sha=self.pin())
            self.assertEqual(client.reads, [])

    def test_misdirected_assessment_path_cannot_substitute_another_record(self):
        for relative in ("zz/orchestra", "or/reviewer", "reviewer", "or/nested/orchestra"):
            (self.path / "RANKINGS.md").write_text(
                RANKINGS.replace("assessments/or/orchestra.md", f"assessments/{relative}.md"))
            with self.subTest(path=relative), self.assertRaisesRegex(ValueError, "assessment path"):
                self.load()
        (self.path / "RANKINGS.md").write_text(
            RANKINGS.replace("assessments/or/orchestra.md", "assessments/orchestra.md"))
        (self.path / "TLDR.md").write_text(
            TLDR.replace("assessments/or/orchestra.md", "assessments/orchestra.md"))
        self.assertEqual(self.load()[0]["assessment_path"], "assessments/orchestra.md")

    def test_equal_counts_cannot_hide_a_different_included_record_or_vector(self):
        for old, new in (('id="orchestra"', 'id="other"'),
                         ("or/orchestra.md", "orchestra.md"),
                         ("sample/orchestra", "other/orchestra"),
                         ("A | C |", "C | C |")):
            (self.path / "TLDR.md").write_text(TLDR.replace(old, new))
            with self.subTest(field=old), self.assertRaisesRegex(ValueError, "TLDR"):
                self.load()

    def test_missing_or_repeated_summary_rows_are_incomplete(self):
        last = TLDR.splitlines()[-1]
        for text in (TLDR.replace(last, ""), TLDR + last + "\n"):
            (self.path / "TLDR.md").write_text(text)
            with self.assertRaisesRegex(ValueError, "TLDR"):
                self.load()

    def test_counts_are_checked_separately_and_exclusions_are_permitted(self):
        file = self.path / "data/metrics.json"
        (self.path / "data/catalog.psv").write_text(
            CATALOG + "3|other|Other|https://github.com/sample/other|2026-10-01T00:00:00Z|"
            "index-addition|" + "d" * 40 + "|2026-11-18\n")
        with self.assertRaisesRegex(ValueError, "catalog_entries"):
            self.load()
        file.write_text(json.dumps({"schema_version": 1, "corpus": {
            "catalog_entries": 3, "included_assessments": 2}}))
        self.assertEqual([row["id"] for row in self.load()], ["orchestra", "reviewer"])

    def test_invalid_or_unverifiable_counts_do_not_certify_the_population(self):
        file = self.path / "data/metrics.json"
        for value in (None, {}, [], {"schema_version": 2, "corpus": METRICS["corpus"]},
                      {"schema_version": 1, "corpus": None},
                      {"schema_version": 1, "corpus": {"catalog_entries": 2, "included_assessments": 2.0}}):
            file.write_text(json.dumps(value))
            with self.subTest(metrics=value), self.assertRaisesRegex(ValueError, "metrics"):
                self.load()

    def test_equal_substitution_in_both_generated_views_fails_before_live_calls(self):
        client = FakeGitHub()
        (self.path / "data/catalog.psv").write_text(
            CATALOG + "3|other|Other|https://github.com/sample/other|2026-10-01T00:00:00Z|"
            "index-addition|" + "d" * 40 + "|2026-11-18\n")
        (self.path / "data/metrics.json").write_text(json.dumps(
            {"schema_version": 1, "corpus": {"catalog_entries": 3, "included_assessments": 2}}))
        for path, text in (("TLDR.md", TLDR), ("RANKINGS.md", RANKINGS)):
            (self.path / path).write_text(text.replace("or/orchestra", "ot/other")
                                          .replace("orchestra", "other").replace("Orchestra", "Other"))
        with self.assertRaisesRegex(ValueError, "signatures"):
            rank(client, index_dir=self.path, index_sha=self.pin())
        self.assertEqual(client.reads, [])

    def test_missing_repeated_or_unexpected_signature_membership_is_rejected(self):
        for value in ("", SIGNATURES + "3|orchestra|Again.\n", SIGNATURES.replace("orchestra", "other"),
                      SIGNATURES.replace("2|reviewer|Review.", "")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "signatures"):
                (self.path / "data/signatures.psv").write_text(value)
                self.load()

    def test_live_and_local_readers_use_the_same_pinned_index_snapshot(self):
        client = FakeGitHub()
        base = "/repos/opensiro/vsm-harness-index/"
        client.routes[base + "commits/main"] = {"sha": SHA}
        for name in ("RANKINGS.md", "TLDR.md", "data/catalog.psv", "data/github-stars.json",
                     "data/metrics.json", "data/signatures.psv"):
            data = (self.path / name).read_bytes()
            client.routes[base + "contents/" + name + "?ref=" + SHA] = {
                "type": "file", "encoding": "base64", "content": base64.b64encode(data).decode()}
        self.assertEqual(load_index(client), (SHA, self.load()))
        self.assertCountEqual(client.reads, client.routes)

    def test_large_pinned_tables_use_only_the_blob_named_by_contents(self):
        base = "/repos/opensiro/vsm-harness-index/"
        client = FakeGitHub()
        blob = "d" * 40
        data = TLDR.encode()
        client.routes[base + "contents/TLDR.md?ref=" + SHA] = {
            "type": "file", "encoding": "none", "sha": blob, "size": len(data)}
        response = {"sha": blob, "encoding": "base64", "size": len(data),
                    "content": base64.b64encode(data).decode()}
        route = base + "git/blobs/" + blob
        client.routes[route] = response
        self.assertEqual(index_text(client, SHA, "TLDR.md"), TLDR)
        self.assertEqual(client.reads, list(client.routes))
        for bad in ({"sha": SHA}, {"encoding": "none"}, {"truncated": True},
                    {"content": "YQ=="}, {"size": 1}, {"content": None}):
            client.routes[route] = dict(response, **bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "TLDR"):
                index_text(client, SHA, "TLDR.md")

    def test_hypothesis_not_from_missing_grade_alone(self):
        self.assertEqual(hypotheses(["A", "—", "—", "—", "—", "—"]), {"s2": 1})
        self.assertIn("s3", hypotheses(["A", "C", "—", "—", "—", "—"]))
        self.assertNotIn("s3", hypotheses(["A", "C", "C", "—", "—", "—"]))
        self.assertIn("s3star", hypotheses(["A", "C", "C", "—", "—", "—"]))
        self.assertIn("s4", hypotheses(["A", "A", "A", "—", "—", "P"]))

    def test_source_shortlist_covers_s5_and_supports_s1_s2_explicit_focus(self):
        records = self.load()
        picked = shortlist(records, "all", 10)
        self.assertEqual(len(picked), 2)
        self.assertIn("s5", next(x for x in picked if x["id"] == "reviewer")["hypotheses"])
        self.assertTrue(all(x["primary_focus_is_hint_only"] and not x["p0_selected"]
                            for x in picked))
        self.assertTrue(all(x["required_repository_wide_screen"] ==
                            ["S1", "S2", "S3", "S3*", "S4", "S5"] for x in picked))
        self.assertIn("s2", shortlist([dict(picked[0], vector=["A", "—", "—", "—", "—", "—"])], "s2", 10)[0]["hypotheses"])
        self.assertEqual(shortlist(records, "s1", 10)[0]["hypotheses"]["s1"], 1)
        self.assertEqual(len(shortlist(records, "s3", 10)), 1)

    def test_explicit_focus_does_not_make_missing_function_automatic_p0(self):
        records = self.load()
        s1 = shortlist(records, "s1", 5)
        self.assertEqual(len(s1), 2)
        for row in s1:
            self.assertEqual(row["hypotheses"], {"s1": 1})
            self.assertFalse(row["p0_selected"])
        s2 = shortlist(records, "s2", 5)
        self.assertEqual(len(s2), 0)  # historical S2=C/A in fixture; no gap hypothesis
        self.assertEqual(hypotheses(["A", "C", "C", "C", "C", "C"]), {})

    def test_live_issue_title_is_lead_not_closure(self):
        client = FakeGitHub().add_original()
        row = shortlist(self.load(), "s3", 5)[0]
        live = live_screen(client, row, WHEN)
        self.assertEqual(live["license"], "MIT")
        self.assertEqual(live["license_gate"], "PERMISSIVE_REVIEW_FORMALITIES")
        self.assertEqual(live["issue_evidence"][0]["url"], "https://github.com/sample/orchestra/issues/8")
        self.assertEqual(live["owner_control"], "UNKNOWN")
        self.assertIsNone(live["matched_fork"])
        self.assertEqual(live["existing_roadmap_cases"], None)
        self.assertNotIn("C_PROVED", live["disposition"])

    def test_pause_fork_not_promoted(self):
        client = FakeGitHub().add_original()
        client.routes["/repos/" + FORK] = {
            "fork": True, "parent": {"full_name": ORIGINAL}}
        client.routes["/repos/" + FORK + "/git/ref/heads/opensiro/meta"] = {
            "object": {"sha": SHA}}
        state = {"schema_version": 1, "original_repository": ORIGINAL,
                 "working_fork": FORK, "owner_control": "PAUSE",
                 "attention": "DORMANT"}
        client.routes["/repos/" + FORK + "/contents/.opensiro/state.json?ref=" + SHA] = {
            "type": "file", "encoding": "base64",
            "content": base64.b64encode(json.dumps(state).encode()).decode()}
        client.routes["/repos/" + FORK + "/contents/.opensiro/issues?ref=" + SHA] = [
            {"type": "dir", "name": "historic-case"}]
        row = shortlist(self.load(), "s3", 5)[0]
        live = live_screen(client, row, WHEN)
        self.assertEqual(live["disposition"], "OWNER_PAUSED")
        self.assertEqual(live["existing_roadmap_cases"], 1)

    def test_license_and_archival_gates(self):
        row = shortlist(self.load(), "s3", 5)[0]
        for license_id, expected in (
            ("NOASSERTION", "RIGHTS_UNVERIFIED"),
            ("MIT", "ELIGIBLE_FOR_RESEARCH")):
            client = FakeGitHub().add_original(license_id=license_id)
            self.assertEqual(live_screen(client, row, WHEN)["disposition"], expected)
        client = FakeGitHub().add_original()
        client.routes["/repos/" + ORIGINAL]["archived"] = True
        self.assertEqual(live_screen(client, row, WHEN)["disposition"], "EXCLUDE_INACTIVE")

    def test_offline_rank_and_markdown_are_explicitly_unverified(self):
        report = rank(FakeGitHub(), no_live=True, index_dir=self.path,
                      index_sha=self.pin(), observed_at=WHEN)
        self.assertEqual(report["accepted_included_rows"], 2)
        self.assertTrue(all(x["disposition"] == "INDEX_ONLY_NOT_SOURCE_VERIFIED"
                            for x in report["candidates"]))
        self.assertIn("research leads", markdown(report).lower())

    def test_live_network_failure_not_a_candidate(self):
        client = FakeGitHub()
        report = rank(client, no_live=False, focus="s3", probe=1, limit=1,
                      index_dir=self.path, index_sha=self.pin(), observed_at=WHEN)
        self.assertFalse(report["scan_complete"])
        self.assertTrue(report["unknowns"])
        self.assertEqual(report["candidates"], [])


if __name__ == "__main__":
    unittest.main()
