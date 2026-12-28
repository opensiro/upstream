"""Whole original-project revisions, as accepted by the Index.

Index commits, assessment blobs and OpenSiro fork pins have separate contracts.
Keep comparisons exact, including when a 40-digit ID prefixes a 64-digit one.
"""
import re

SOURCE_REVISION = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")
REVISION_TOKEN = re.compile(r"\b" + SOURCE_REVISION.pattern + r"\b")


def is_source_revision(value):
    return isinstance(value, str) and SOURCE_REVISION.fullmatch(value) is not None


def mentions_revision(text, revision):
    return revision in REVISION_TOKEN.findall(text)
