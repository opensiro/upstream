"""Live mechanical Roadmap assessment freshness; never certifies semantic source relevance."""
import base64
import csv
from datetime import date, datetime, timezone
import io
import re

from aggregate import api
from source_revision import is_source_revision, mentions_revision
from validate_capability_roadmap import value, parse_vector, FUNCTIONS

INDEX = "opensiro/vsm-harness-index"
SHA = re.compile(r"[0-9a-f]{40}")
REVIEW_OUTCOMES = {"no-upstream-change", "no-material-change", "reassessed-unchanged",
                   "reassessed-changed", "same-ref-correction"}


def fail(reason):
    raise ValueError("ASSESSMENT_RE_REVIEW_REQUIRED / BLOCKED: " + reason)


def file_at(client, path, ref):
    data = client.get(api(INDEX, "contents/" + path) + "?ref=" + ref)
    if data.get("type") != "file" or data.get("encoding") != "base64" or not SHA.fullmatch(data.get("sha", "")):
        fail("unverified Index file: " + path)
    return base64.b64decode(data["content"]).decode("utf-8"), data["sha"]


def frontmatter(text):
    parts = text.split("---", 2)
    if len(parts) != 3 or parts[0].strip():
        fail("invalid canonical assessment frontmatter")
    fields = {}
    for line in parts[1].splitlines():
        if not line.strip():
            continue
        k, sep, v = line.partition(":")
        if not sep or k in fields:
            fail("ambiguous canonical assessment metadata")
        fields[k] = v.strip()
    return fields


def review_date(raw):
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw or ""):
            raise ValueError
        return date.fromisoformat(raw)
    except ValueError:
        fail("unverified review date")


def receipt_field(receipt, key):
    matches = re.findall(r"(?m)^- " + re.escape(key) + r": ([^\r\n]+)$", receipt)
    if len(matches) != 1 or not matches[0].strip():
        fail("missing/ambiguous receipt field: " + key)
    return matches[0].strip()


def verify_assessment_freshness(client, receipt, original, source_head, *, today=None):
    """Read current Index main and bind relevant accepted evidence to the proposal.

    A source-linked NO_MATERIAL_DRIFT assertion is mandatory; it is a reviewer
    judgment, not a result of this mechanical verification.
    """
    today = today or datetime.now(timezone.utc).date()
    link = value(receipt, "Accepted Index assessment") or ""
    m = re.fullmatch(r"https://github\.com/opensiro/vsm-harness-index/blob/([0-9a-f]{40})/(assessments/[A-Za-z0-9_./-]+\.md)", link)
    if not m or ".." in m[2].split("/"):
        fail("unverified accepted Index assessment path")
    head = (client.get(api(INDEX, "git/ref/heads/main")).get("object") or {}).get("sha", "")
    if not SHA.fullmatch(head):
        fail("current Index main unverified")
    current, blob = file_at(client, m[2], head)
    accepted, accepted_blob = file_at(client, m[2], m[1])
    if blob != accepted_blob or blob != value(receipt, "Accepted assessment blob SHA") or current != accepted:
        fail("accepted assessment changed; reconcile current Index baseline")
    a = frontmatter(current)
    review_ref = a.get("review_ref", "")
    if (a.get("status") != "included" or a.get("repository", "").casefold() != ("https://github.com/" + original).casefold()
            or not is_source_revision(review_ref) or review_ref != value(receipt, "Accepted review ref")
            or a.get("reviewed_at") != value(receipt, "Accepted reviewed at")):
        fail("canonical included assessment identity/ref/date mismatch")
    catalog, _ = file_at(client, "data/catalog.psv", head)
    rows = [r for r in csv.DictReader(io.StringIO(catalog), delimiter="|")
            if r.get("repository", "").casefold() == a["repository"].casefold()]
    if len(rows) != 1 or rows[0].get("harness_id") != a.get("harness_id") or rows[0].get("review_ref") != review_ref:
        fail("canonical catalog mismatch")
    vector = parse_vector(value(receipt, "Accepted VSM vector") or "")
    keys = ("autonomy_s1", "autonomy_s2", "autonomy_s3", "autonomy_s3_star", "autonomy_s4", "autonomy_s5")
    if not vector or any(vector[f] != a.get(k) for f, k in zip(FUNCTIONS, keys)):
        fail("canonical vector mismatch")
    latest, checked_ref = review_date(a.get("reviewed_at")), review_ref
    # A later round check can extend freshness only with a matching successful
    # ledger witness under the current accepted review contract.
    if a.get("last_checked_at"):
        round_date = review_date(a["last_checked_at"])
        if round_date > latest:
            history, _ = file_at(client, "data/reassessment-history.psv", head)
            round_id = a.get("last_reassessment_round", "")
            round_ref = a.get("last_checked_ref", "")
            matches = [r for r in csv.DictReader(io.StringIO(history), delimiter="|")
                       if r.get("harness_id") == a.get("harness_id") and r.get("round_id") == round_id]
            if (not re.fullmatch(r"R[1-9][0-9]*", round_id) or not is_source_revision(round_ref)
                    or len(matches) != 1):
                fail("later round freshness lacks a unique ledger witness")
            event = matches[0]
            if (event.get("outcome") not in REVIEW_OUTCOMES
                    or event.get("checked_ref") != round_ref
                    or event.get("accepted_review_ref") != review_ref
                    or event.get("checked_at") != a["last_checked_at"]
                    or event.get("profile_version") != a.get("profile_version")
                    or event.get("assessment_procedure_version") != a.get("assessment_procedure_version")):
                fail("later round freshness ledger mismatch")
            latest, checked_ref = round_date, round_ref
    age = (today - latest).days
    if age < 0 or age > 30:
        fail("latest verified Index review age is " + str(age) + " days (allowed 0..30)")
    if not is_source_revision(source_head) or receipt_field(receipt, "Assessment freshness source HEAD") != source_head:
        fail("source relevance check is missing or pinned to a different HEAD")
    evidence = receipt_field(receipt, "Assessment source evidence")
    if (receipt_field(receipt, "Assessment source relevance") != "NO_MATERIAL_DRIFT"
            or not mentions_revision(evidence, source_head) or not mentions_revision(evidence, checked_ref)
            or ("https://github.com/" + original + "/").casefold() not in evidence.casefold()):
        fail("source relevance unresolved or missing exact review/HEAD evidence")
    # Do not fingerprint unrelated Index main movement or wall-clock age;
    # repeat the live check every time and bind the actual relevant evidence.
    return {"assessment_blob_sha": blob, "review_ref": review_ref,
            "latest_verified_review_date": latest.isoformat(), "latest_verified_review_ref": checked_ref,
            "source_head": source_head, "source_relevance": "NO_MATERIAL_DRIFT",
            "source_evidence": evidence}


def main():
    import argparse
    import json
    import os
    from pathlib import Path
    from aggregate import GitHub, APIError
    from gh_readonly_transport import GhReadOnlyTransport
    from roadmap_proposal_gate import original_head
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--transport", choices=("gh", "http"), default="gh")
    args = parser.parse_args()
    client = GhReadOnlyTransport() if args.transport == "gh" else GitHub(
        os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN"))
    try:
        receipt = args.receipt.read_text(encoding="utf-8")
        original = receipt_field(receipt, "Original repository")
        head = original_head(client, original)
        proof = verify_assessment_freshness(client, receipt, original, head)
        if original_head(client, original) != head:
            fail("original HEAD moved during freshness check")
        print(json.dumps({"status": "MECHANICAL_FRESHNESS_PASS", **proof}, ensure_ascii=False))
        return 0
    except (APIError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print("ASSESSMENT_RE_REVIEW_REQUIRED / BLOCKED: " + str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
