"""Fail-closed provider destination/channel route regression tests."""
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from preflight_publication_destination import route_errors, feature_form_requirements, feature_form_payload_errors, expected_source_head_errors, markdown_feature_template_requirements, markdown_feature_payload_errors

import preflight_publication_destination as destination

AG2 = "ag2ai/ag2"
FORK = "opensiro-contributions/ag2"
CLINE = "cline/cline"


def repo(name, **changes):
    data = {"full_name": name, "private": False, "archived": False, "disabled": False,
            "fork": False, "has_issues": True, "has_discussions": True,
            "default_branch": "main"}
    data.update(changes)
    return data


def valid_form(name="Feature / change request"):
    return (f"name: {name}\ndescription: Propose a change\nbody:\n"
            "  - type: textarea\n    id: problem\n    attributes:\n"
            "      label: Problem\n    validations:\n      required: true\n")


class PublicationDestinationTests(unittest.TestCase):
    def test_long_original_head_still_requires_exact_equality(self):
        head = "b" * 40 + "a" * 24
        self.assertEqual(expected_source_head_errors(head, head), [])
        self.assertEqual(expected_source_head_errors(head, head[:40]), ["ORIGINAL_SOURCE_HEAD_DRIFTED"])
        self.assertEqual(expected_source_head_errors(head, head[:-1]), ["ORIGINAL_SOURCE_HEAD_NOT_VERIFIED"])
        with patch.object(destination, "gh_api", return_value={"commit": {"sha": head}}):
            self.assertEqual(destination.pinned_head(CLINE, "main"), head)

    def test_feature_change_request_alias_requires_schema_and_native_fields(self):
        entries = [{"name": "feature_request.yml", "type": "file"},
                   {"name": "other.yml", "type": "file"}]
        with patch.object(destination, "get_optional_file", return_value=valid_form()):
            classified, contents = destination.classify_issue_templates(entries, AG2, "a"*40)
        self.assertTrue(classified[0]["feature_request"])
        self.assertFalse(classified[1]["feature_request"])
        spec = feature_form_requirements(contents["feature_request.yml"])
        self.assertEqual(spec["required_fields"], ["Problem"])
        self.assertEqual(feature_form_payload_errors(spec, "Proposal", "### Problem\nObserved problem"), [])
        self.assertIn("NATIVE_FEATURE_REQUIRED_FIELD_MISSING: Problem",
                      feature_form_payload_errors(spec, "Proposal", "No heading"))

    def test_malformed_yaml_form_not_treated_as_blank_or_feature(self):
        entries = [{"name": "feature_request.yml", "type": "file"}]
        for name in ("Feature Request", "Feature / change request", "Idea"):
            form = valid_form(name).replace("description:", "about:")
            with patch.object(destination, "get_optional_file", return_value=form):
                classified, _ = destination.classify_issue_templates(entries, AG2, "a"*40)
            item = classified[0]
            self.assertTrue(item["feature_candidate"])
            self.assertFalse(item["feature_request"])
            self.assertIn("YAML_FORM_REQUIRED_KEY_MISSING: description", item["form_diagnostics"])
            self.assertIn("YAML_FORM_UNSUPPORTED_TOP_LEVEL_KEY: about", item["form_diagnostics"])
            self.assertIn("FEATURE_REQUEST_TEMPLATE_OR_CHANNEL_UNVERIFIED",
                          route_errors(AG2, AG2, "original_issue", "feature_request",
                                       repo(AG2), classified, None))
            with patch.object(destination.subprocess, "run") as api:
                self.assertFalse(destination.verify_blank_issue_route(
                    AG2, "a"*40, entries, None, AG2, "a"*40))
                api.assert_not_called()

    def test_cli_malformed_form_reports_blocker_not_approval(self):
        import contextlib
        import io
        import json
        entries = [{"name": "feature_request.yml", "type": "file"}]
        pin = "a"*40
        form = valid_form().replace("description:", "about:")
        out = io.StringIO()
        with patch.object(sys, "argv", ["preflight", "--target", AG2,
                                        "--original", AG2, "--kind", "original_issue"]), \
             patch.object(destination, "gh_api", return_value=repo(AG2)), \
             patch.object(destination, "pinned_head", return_value=pin), \
             patch.object(destination, "resolve_issue_templates",
                          return_value=(entries, None, AG2, pin)), \
             patch.object(destination, "get_optional_file", return_value=form), \
             contextlib.redirect_stdout(out):
            self.assertEqual(destination.main(), 2)
        result = json.loads(out.getvalue())
        self.assertEqual(result["status"], "PUBLICATION_BLOCKED_DESTINATION")
        self.assertEqual(result["blank_issue_route"]["status"], "NOT_VERIFIED")
        self.assertIn("NATIVE_FEATURE_FORM_SCHEMA_UNVERIFIED", result["errors"])
        self.assertIn("YAML_FORM_REQUIRED_KEY_MISSING: description",
                      result["native_form_diagnostics"][0]["errors"])
        self.assertNotIn("native_blank_issue", result)
        self.assertNotIn("native_feature_form", result)
        self.assertEqual(result["approval"], "REQUIRES_EXACT_CURRENT_CONVERSATION_OWNER_CONSENT")

    def test_malformed_blank_requires_positive_viewer_permission_and_current_pin(self):
        import json
        from types import SimpleNamespace
        pin = "a"*40
        entries = [{"name": "feature_request.yml", "type": "file"},
                   {"name": "bug_report.yml", "type": "file"}]
        forms = [valid_form().replace("description:", "about:"),
                 valid_form("Bug Report").replace("description:", "about:")]
        with patch.object(destination, "get_optional_file", side_effect=forms):
            classified, contents = destination.classify_issue_templates(entries, AG2, pin)
        good = {"nameWithOwner": AG2, "hasIssuesEnabled": True,
                "viewerCanCreateIssues": True, "isBlankIssuesEnabled": True,
                "issueCreationPolicy": "ALL", "issueTemplates": [],
                "defaultBranchRef": {"target": {"oid": pin}}}
        with patch.object(destination, "get_optional_file", return_value=None), patch.object(destination, "gh_api", side_effect=RuntimeError("404 Not Found")), patch.object(destination.subprocess, "run") as api:
            for changes, expected in (({}, True),
                                      ({"viewerCanCreateIssues": False}, False),
                                      ({"isBlankIssuesEnabled": False}, False),
                                      ({"isBlankIssuesEnabled": None}, False),
                                      ({"hasIssuesEnabled": False}, False),
                                      ({"issueCreationPolicy": "COLLABORATORS_ONLY"}, False),
                                      ({"issueCreationPolicy": None}, False),
                                      ({"issueTemplates": [{"name": "Feature Request"}]}, False),
                                      ({"defaultBranchRef": {"target": {"oid": "b"*40}}}, False)):
                api.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(
                    {"data": {"viewer": {"login": "contributor"},
                              "repository": {**good, **changes}}}))
                result = destination.verify_malformed_form_blank_route(
                    AG2, pin, entries, classified, contents, None, AG2, pin)
                self.assertEqual(bool(result), expected, changes)
                if expected:
                    self.assertEqual(result["publisher"], "contributor")
                    self.assertEqual(result["source_form_requirements"]["required_fields"], ["Problem"])
                    self.assertTrue(result["source_form_not_valid_provider_form"])
                    self.assertEqual(route_errors(AG2, AG2, "original_issue", "feature_request",
                                                  repo(AG2), classified, None,
                                                  malformed_blank=result), [])
                    self.assertIn("ISSUES_DISABLED", route_errors(
                        AG2, AG2, "original_issue", "feature_request",
                        repo(AG2, has_issues=False), classified, None, malformed_blank=result))
            api.return_value = SimpleNamespace(returncode=1, stdout="")
            with self.assertRaisesRegex(RuntimeError, "VIEWER_BLANK_ISSUE_PERMISSION_READ_FAILED"):
                destination.verify_malformed_form_blank_route(
                    AG2, pin, entries, classified, contents, None, AG2, pin)
            for data in ({"repository": good},
                         {"viewer": {"login": "contributor"}, "repository": {**good, "nameWithOwner": "other/repo"}}):
                api.return_value = SimpleNamespace(returncode=0, stdout=json.dumps({"data": data}))
                with self.assertRaisesRegex(RuntimeError, "VIEWER_BLANK_ISSUE_PERMISSION_UNVERIFIED"):
                    destination.verify_malformed_form_blank_route(
                        AG2, pin, entries, classified, contents, None, AG2, pin)

    def test_malformed_blank_rejects_configuration_inheritance_and_unknown_forms(self):
        pin = "a"*40
        entries = [{"name": "feature_request.yml", "type": "file"}]
        malformed = valid_form().replace("description:", "about:")
        with patch.object(destination, "get_optional_file", return_value=malformed):
            classified, contents = destination.classify_issue_templates(entries, AG2, pin)
        with patch.object(destination.subprocess, "run") as api:
            for config, source, ref in (("blank_issues_enabled: false", AG2, pin),
                                        ("contact_links: []", AG2, pin),
                                        (None, "ag2ai/.github", pin),
                                        (None, AG2, "b"*40)):
                self.assertIsNone(destination.verify_malformed_form_blank_route(
                    AG2, pin, entries, classified, contents, config, source, ref))
            with patch.object(destination, "get_optional_file", return_value="legacy/config"):
                self.assertIsNone(destination.verify_malformed_form_blank_route(
                    AG2, pin, entries, classified, contents, None, AG2, pin))
            with patch.object(destination, "get_optional_file", return_value=None), patch.object(destination, "gh_api", return_value=repo("ag2ai/.github")):
                self.assertIsNone(destination.verify_malformed_form_blank_route(
                    AG2, pin, entries, classified, contents, None, AG2, pin))
            self.assertIsNone(destination.verify_malformed_form_blank_route(
                AG2, pin, entries + [{"name": "other", "type": "dir"}],
                classified, contents, None, AG2, pin))
            self.assertIsNone(destination.verify_malformed_form_blank_route(
                AG2, pin, entries, classified,
                {"feature_request.yml": malformed.replace("textarea", "unknown")}, None, AG2, pin))
            api.assert_not_called()

    def test_cli_malformed_blank_preserves_required_fields_and_attestation(self):
        import contextlib
        import io
        import json
        import tempfile
        from types import SimpleNamespace
        pin = "a"*40
        entries = [{"name": "feature_request.yml", "type": "file"}]
        form = (valid_form().replace("description:", "about:") +
                "  - type: checkboxes\n    attributes:\n      label: Authorship\n"
                "      options:\n        - label: A human reviewed this issue.\n          required: true\n")
        good = {"nameWithOwner": AG2, "hasIssuesEnabled": True, "viewerCanCreateIssues": True,
                "isBlankIssuesEnabled": True, "issueCreationPolicy": "ALL", "issueTemplates": [],
                "defaultBranchRef": {"target": {"oid": pin}}}
        def read_file(repo_name, path, ref):
            return form if path.endswith("feature_request.yml") else None
        def rest(path):
            if path == "repos/ag2ai/.github":
                raise RuntimeError("404 Not Found")
            if "/branches/" in path:
                return {"commit": {"sha": pin}}
            return repo(AG2)
        with tempfile.TemporaryDirectory() as tmp:
            title, body = Path(tmp)/"title", Path(tmp)/"body"
            title.write_text("Proposal")
            for text, expected in (("No required fields", 2),
                                   ("### Problem\nObserved problem\n", 2),
                                   ("### Problem\nObserved problem\n- [x] A human reviewed this issue.\n", 0)):
                body.write_text(text)
                out = io.StringIO()
                with patch.object(sys, "argv", ["preflight", "--target", AG2, "--original", AG2,
                                                "--kind", "original_issue", "--source-head", pin,
                                                "--title-file", str(title), "--body-file", str(body)]), patch.object(destination, "gh_api", side_effect=rest), patch.object(destination, "resolve_issue_templates", return_value=(entries, None, AG2, pin)), patch.object(destination, "get_optional_file", side_effect=read_file), patch.object(destination.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"data": {"viewer": {"login": "contributor"}, "repository": good}}))), contextlib.redirect_stdout(out):
                    self.assertEqual(destination.main(), expected)
                result = json.loads(out.getvalue())
                self.assertTrue(result["human_signoff_requires_real_review"])
                self.assertEqual(result["blank_issue_route"]["publisher"], "contributor")
                self.assertEqual(result["approval"], "REQUIRES_EXACT_CURRENT_CONVERSATION_OWNER_CONSENT")
                if expected:
                    self.assertTrue(any("REQUIRED_CHECKBOX" in e for e in result["errors"]))
                else:
                    self.assertEqual(result["status"], "ROUTE_PREFLIGHT_PASS_NOT_PUBLICATION_APPROVAL")

    def test_valid_yaml_omitted_by_graphql_does_not_enable_blank_route(self):
        entries = [{"name": "feature_request.yml", "type": "file"}]
        with patch.object(destination.subprocess, "run") as api:
            self.assertFalse(destination.verify_blank_issue_route(
                AG2, "a"*40, entries, None, AG2, "a"*40))
            api.assert_not_called()

    def test_unsupported_native_form_does_not_qualify(self):
        entries = [{"name": "feature_request.yml", "type": "file"}]
        cases = (
            (valid_form().replace("textarea", "unknown"), "UNRECOGNIZED_FEATURE_FORM_FIELD"),
            (valid_form().replace("description:", "unknown:"), "YAML_FORM_UNSUPPORTED_TOP_LEVEL_KEY"),
            (valid_form().replace("description: Propose a change", "description: ''"), "YAML_FORM_REQUIRED_VALUE_UNVERIFIED"),
            (valid_form() + "name: Feature Request\n", "YAML_FORM_DUPLICATE_TOP_LEVEL_KEY"),
        )
        for form, error in cases:
            with patch.object(destination, "get_optional_file", return_value=form):
                classified, _ = destination.classify_issue_templates(entries, AG2, "a"*40)
            self.assertFalse(classified[0]["feature_request"])
            self.assertTrue(any(x.startswith(error) for x in classified[0]["form_diagnostics"]))


    def test_inherited_feature_form_pins_owner_defaults(self):
        target, defaults = "agent-sh/keel", "agent-sh/.github"
        head, default_head = "a"*40, "b"*40
        entries = [{"name": "feature.yml", "type": "file"}]
        form = ("name: Feature Request\ndescription: Request a feature\nbody:\n  - type: textarea\n"
                "    attributes:\n      label: Problem\n"
                "    validations:\n      required: true\n")
        def optional_file(repo_name, path, ref):
            if repo_name == defaults:
                self.assertEqual(ref, default_head)
                return form if path.endswith("feature.yml") else "blank_issues_enabled: true"
            self.assertEqual(ref, head)
            return None
        with patch.object(destination, "get_optional_templates",
                          side_effect=lambda r, h: entries if r == defaults else None), \
             patch.object(destination, "get_optional_file", side_effect=optional_file), \
             patch.object(destination, "gh_api", return_value=repo(defaults)), \
             patch.object(destination, "pinned_head", return_value=default_head):
            templates, config, source, ref = destination.resolve_issue_templates(target, head)
            self.assertEqual((source, ref), (defaults, default_head))
            templates, contents = destination.classify_issue_templates(templates, source, ref)
            self.assertEqual(route_errors(target,target,"original_issue","feature_request",
                                          repo(target),templates,config), [])
            self.assertEqual(feature_form_requirements(contents["feature.yml"])["required_fields"], ["Problem"])

    def test_local_config_or_directory_prevents_inheritance(self):
        for templates, config in (([], None), (None, "blank_issues_enabled: false")):
            with patch.object(destination, "get_optional_templates", return_value=templates), \
                 patch.object(destination, "get_optional_file", return_value=config), \
                 patch.object(destination, "gh_api") as api:
                self.assertEqual(destination.resolve_issue_templates(AG2,"a"*40),
                                 (templates,config,AG2,"a"*40))
                api.assert_not_called()

    def test_private_owner_defaults_fail_closed(self):
        with patch.object(destination,"get_optional_templates",return_value=None), \
             patch.object(destination,"get_optional_file",return_value=None), \
             patch.object(destination,"gh_api",return_value=repo("ag2ai/.github",private=True)):
            with self.assertRaisesRegex(RuntimeError,"PUBLIC_DEFAULT_COMMUNITY_REPOSITORY_UNVERIFIED"):
                destination.resolve_issue_templates(AG2,"a"*40)

    def test_legacy_local_template_blocks_inheritance(self):
        with patch.object(destination,"get_optional_templates",return_value=None), \
             patch.object(destination,"get_optional_file",side_effect=[None,"legacy text"]), \
             patch.object(destination,"gh_api") as api:
            with self.assertRaisesRegex(RuntimeError,"LOCAL_LEGACY_ISSUE_TEMPLATE_REQUIRES_REVIEW"):
                destination.resolve_issue_templates(AG2,"a"*40)
            api.assert_not_called()

    def test_declared_name_not_filename_and_ambiguous_forms(self):
        entries = [{"name": "feature_request.yml", "type":"file"},
                   {"name": "01-feature.yml", "type":"file"},
                   {"name": "02-feature.yml", "type":"file"}]
        with patch.object(destination,"get_optional_file",
                          side_effect=[valid_form("Bug Report"), valid_form("Feature Request"), valid_form("Feature request")]):
            classified, _ = destination.classify_issue_templates(entries,AG2,"a"*40)
        self.assertEqual([e["name"] for e in classified if destination.is_feature_template(e)],
                         ["01-feature.yml","02-feature.yml"])

    def test_filament_native_idea_form_and_required_fields(self):
        target = "invertibleMatrix/filament"
        entries = [{"name": "feature_request.yml", "type": "file"},
                   {"name": "bug_report.yml", "type": "file"},
                   {"name": "other.yml", "type": "file"}]
        form = ("name: Idea\n"
                "description: Something Filament could do, or do better.\n"
                'labels: ["idea"]\n'
                "body:\n  - type: textarea\n    id: need\n"
                "    attributes:\n      label: What you need\n"
                "    validations:\n      required: true\n"
                "  - type: textarea\n    id: how\n"
                "    attributes:\n      label: How it could work\n")
        with patch.object(destination, "get_optional_file",
                          side_effect=[form, "name: Bug Report", form]):
            templates, contents = destination.classify_issue_templates(entries, target, "a"*40)
        self.assertEqual([x["name"] for x in templates if destination.is_feature_template(x)],
                         ["feature_request.yml"])
        self.assertEqual(route_errors(target, target, "original_issue", "feature_request",
                                      repo(target), templates, "blank_issues_enabled: false"), [])
        spec = feature_form_requirements(contents["feature_request.yml"])
        self.assertEqual(spec["required_fields"], ["What you need"])
        self.assertEqual(feature_form_payload_errors(spec, "Proposal", "### What you need\nA bounded improvement"), [])
        self.assertIn("NATIVE_FEATURE_REQUIRED_FIELD_MISSING: What you need",
                      feature_form_payload_errors(spec, "Proposal", "### How it could work\nAn approach"))
        self.assertIn("FEATURE_REQUEST_CHANNEL_AMBIGUOUS",
                      route_errors(target, target, "original_issue", "feature_request", repo(target),
                                   templates, "url: https://github.com/invertibleMatrix/filament/discussions/categories/feature-requests"))

    def test_template_fetch_error_not_treated_as_absence(self):
        with patch.object(destination,"get_optional_templates",side_effect=RuntimeError("403 Forbidden")), \
             patch.object(destination,"gh_api") as api:
            with self.assertRaisesRegex(RuntimeError,"403"):
                destination.resolve_issue_templates(AG2,"a"*40)
            api.assert_not_called()

    def test_original_form_requires_native_headings_and_human_review(self):
        form = ("name: Feature request\n"
                'title: "feat: "\n'
                "body:\n  - type: textarea\n    attributes:\n      label: Motivation\n"
                "    validations:\n      required: true\n"
                "  - type: checkboxes\n    attributes:\n      label: Authorship\n"
                "      options:\n        - label: A human has read this issue and stands behind it.\n"
                "          required: true\n")
        spec = feature_form_requirements(form)
        self.assertEqual(spec["title_prefix"], "feat:")
        self.assertIn("Motivation", spec["required_fields"])
        self.assertEqual(len(spec["required_checkboxes"]), 1)
        errors = feature_form_payload_errors(
            spec, "Proposal: unsupported", "## OpenSiro VSM roadmap\nSome prose\n")
        self.assertNotIn("NATIVE_FEATURE_TITLE_PREFIX_MISMATCH", errors)
        self.assertTrue(any("Motivation" in e for e in errors))
        self.assertTrue(any("human has read" in e for e in errors))
        complete = ("### Motivation\nObserved user problem\n"
                    "- [x] A human has read this issue and stands behind it.\n")
        self.assertEqual(feature_form_payload_errors(spec,"feat: proposal",complete), [])
        self.assertEqual(feature_form_payload_errors(spec,"Proposal: external architecture",complete), [])
        self.assertIn("NATIVE_FEATURE_TITLE_MISSING",feature_form_payload_errors(spec,"",complete))

    def test_original_head_drift_is_fatal_even_when_form_fits(self):
        old = "f4627bc5a305450b2cb93967ae631324c9a9ce22"
        new = "a47ce14d1d187fc17fa8f56d12e5d5e59874f655"
        self.assertEqual(expected_source_head_errors(old, new), ["ORIGINAL_SOURCE_HEAD_DRIFTED"])
        self.assertEqual(expected_source_head_errors(new, new), [])

    def test_missing_original_pin_fails_closed(self):
        self.assertIn("ORIGINAL_SOURCE_HEAD_NOT_PINNED",
                      expected_source_head_errors("", "a"*40))

    def test_legacy_markdown_feature_template_without_config_is_supported(self):
        self.assertEqual(route_errors(
            "gastownhall/gastown","gastownhall/gastown","original_issue",
            "feature_request", repo("gastownhall/gastown"),
            [{"name":"feature_request.md"}], None), [])
        template = ("---\nname: Feature Request\nabout: Suggest a feature\n---\n"
                    "## Problem Statement\n<!-- Describe problem -->\n"
                    "## Proposed Solution\n<!-- Describe solution -->\n")
        spec = markdown_feature_template_requirements(template)
        self.assertEqual(len(spec["required_sections"]),2)
        errors = markdown_feature_payload_errors(spec,"## Opensiro methodology\nIdeas\n")
        self.assertEqual(len(errors),2)
        body = "## Problem Statement\nReal issue\n## Proposed Solution\nConcrete alternative\n"
        self.assertEqual(markdown_feature_payload_errors(spec,body), [])
        empty = "## Problem Statement\n<!-- TODO -->\n## Proposed Solution\nConcrete alternative\n"
        self.assertTrue(any("UNFILLED" in x for x in markdown_feature_payload_errors(spec,empty)))

    def test_unknown_markdown_feature_template_fails_closed(self):
        with self.assertRaises(ValueError):
            markdown_feature_template_requirements("## Not native form")

    def test_unknown_issue_form_stops_preflight(self):
        for text in ("", "body:\n  - type: new_nonstandard_type\n", "name: No form"):
            with self.assertRaises(ValueError):
                feature_form_requirements(text)

    def test_disabled_fork_issue_blocks_before_text_draft(self):
        errors = route_errors(FORK, AG2, "fork_issue", "feature_request",
                              repo(FORK, fork=True, parent={"full_name": AG2},
                                   has_issues=False))
        self.assertIn("ISSUES_DISABLED", errors)

    def test_original_ag2_feature_template_is_supported(self):
        self.assertEqual(route_errors(
            AG2, AG2, "original_issue", "feature_request", repo(AG2),
            [{"name": "feature_request.yml"}, {"name": "config.yml"}],
            "blank_issues_enabled: true"), [])

    def test_cline_original_issue_must_not_bypass_discussions_channel(self):
        errors = route_errors(CLINE, CLINE, "original_issue", "feature_request",
                              repo(CLINE),
                              [{"name": "bug_report.yml"}, {"name": "config.yml"}],
                              "blank_issues_enabled: false\n"
                              "url: https://github.com/cline/cline/discussions/categories/feature-requests")
        self.assertIn("FEATURE_REQUEST_ROUTED_TO_DISCUSSIONS", errors)

    def test_cline_discussion_category_supported(self):
        self.assertEqual(route_errors(
            CLINE, CLINE, "original_discussion", "feature_request", repo(CLINE),
            categories=[{"slug": "feature-requests", "name": "Feature Requests",
                         "id": "DIC_1"}]), [])

    def test_cannot_publish_fork_issue_to_original(self):
        self.assertIn("NOT_A_WORKING_FORK",
                      route_errors(AG2, AG2, "fork_issue", "feature_request", repo(AG2)))

    def test_cannot_publish_original_issue_to_fork(self):
        errs = route_errors(FORK, AG2, "original_issue", "feature_request",
                            repo(FORK, fork=True, parent={"full_name": AG2}),
                            [{"name": "feature_request.yml"}], "blank_issues_enabled: true")
        self.assertIn("ORIGINAL_REPOSITORY_MISMATCH", errs)

    def test_fork_parent_must_match_exact_original(self):
        errs = route_errors(FORK, AG2, "fork_issue", "feature_request",
                            repo(FORK, fork=True, parent={"full_name": CLINE}))
        self.assertIn("FORK_PARENT_MISMATCH", errs)

    def test_private_and_archived_repos_fail_closed(self):
        errs = route_errors(AG2, AG2, "original_issue", "feature_request",
                            repo(AG2, private=True, archived=True),
                            [{"name": "feature_request.yml"}], "blank_issues_enabled: true")
        self.assertIn("PUBLIC_REPOSITORY_NOT_VERIFIED", errs)
        self.assertIn("REPOSITORY_NOT_ACTIVE", errs)

    def test_missing_config_and_template_blocks(self):
        errs = route_errors(AG2, AG2, "original_issue", "feature_request",
                            repo(AG2), templates=None, config=None)
        self.assertIn("ISSUE_CHANNEL_EVIDENCE_UNVERIFIED", errs)

    def test_verified_blank_route_requires_effective_absence(self):
        self.assertEqual(route_errors(AG2, AG2, "original_issue", "feature_request",
                                      repo(AG2), verified_blank_issue=True), [])
        self.assertIn("ISSUES_DISABLED", route_errors(
            AG2, AG2, "original_issue", "feature_request", repo(AG2, has_issues=False),
            verified_blank_issue=True))
        self.assertIn("FEATURE_REQUEST_ROUTED_TO_DISCUSSIONS", route_errors(
            CLINE, CLINE, "original_issue", "feature_request", repo(CLINE), [],
            "blank_issues_enabled: false\nurl: https://github.com/cline/cline/discussions/categories/feature-requests",
            verified_blank_issue=True))

    def test_blank_verification_provider_and_pin(self):
        from types import SimpleNamespace
        import json
        pin = "a"*40
        good = {"nameWithOwner": AG2, "hasIssuesEnabled": True,
                "issueTemplates": [], "defaultBranchRef": {"target": {"oid": pin}}}
        with patch.object(destination, "get_optional_file", return_value=None), \
             patch.object(destination.subprocess, "run") as run:
            for changes, expected in (({}, True), ({"issueTemplates": None}, False),
                                      ({"issueTemplates": [{"name": "Bug"}]}, False),
                                      ({"hasIssuesEnabled": False}, False),
                                      ({"defaultBranchRef": {"target": {"oid": "b"*40}}}, False)):
                run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(
                    {"data": {"repository": {**good, **changes}}}))
                self.assertEqual(destination.verify_blank_issue_route(
                    AG2, pin, None, None, AG2, pin), expected)
            run.return_value = SimpleNamespace(returncode=1, stdout="")
            with self.assertRaisesRegex(RuntimeError, "EFFECTIVE_ISSUE_TEMPLATES_READ_FAILED"):
                destination.verify_blank_issue_route(AG2, pin, None, None, AG2, pin)

    def test_blank_verification_blocks_any_config_or_legacy_template(self):
        pin = "a"*40
        self.assertFalse(destination.verify_blank_issue_route(
            AG2, pin, None, "blank_issues_enabled: false", AG2, pin))
        with patch.object(destination, "get_optional_file", return_value="legacy"):
            self.assertFalse(destination.verify_blank_issue_route(
                AG2, pin, None, None, AG2, pin))

    def test_both_feature_issue_and_discussion_route_is_ambiguous(self):
        errs = route_errors(AG2, AG2, "original_issue", "feature_request",
                            repo(AG2), [{"name": "feature_request.yml"}],
                            "url: https://github.com/ag2ai/ag2/discussions/categories/feature-requests")
        self.assertIn("FEATURE_REQUEST_CHANNEL_AMBIGUOUS", errs)

    def test_disabled_discussion_or_missing_category_blocks(self):
        errs = route_errors(CLINE, CLINE, "original_discussion", "feature_request",
                            repo(CLINE, has_discussions=False), categories=[])
        self.assertIn("DISCUSSIONS_DISABLED", errs)
        self.assertIn("FEATURE_REQUEST_DISCUSSION_CATEGORY_MISSING", errs)

    def test_missing_category_evidence_blocks(self):
        self.assertIn("DISCUSSION_CATEGORY_UNVERIFIED",
                      route_errors(CLINE, CLINE, "original_discussion", "feature_request",
                                   repo(CLINE), categories=None))

    def test_unsupported_user_purpose_or_bad_repo_blocks(self):
        self.assertEqual(route_errors("fake repo", AG2, "fork_issue", "feature_request",
                                      repo(AG2)), ["INVALID_REPOSITORY_IDENTITY"])
        self.assertEqual(route_errors(AG2, AG2, "new_pr", "feature_request",
                                      repo(AG2)), ["UNSUPPORTED_ACTION_OR_PURPOSE"])


if __name__ == "__main__":
    unittest.main()
