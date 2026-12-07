import os

# server.build_app() validates the token at import time; use a test-only secret.
os.environ.setdefault("MCP_API_TOKEN", "test-only-secret-value-at-least-32-chars")
os.environ.setdefault("MCP_PUBLIC_HOST", "localhost")

import pytest

from server import normalize_doi, normalize_pmcid, PMID_RE


def test_normalize_doi():
    assert normalize_doi("https://doi.org/10.1000/ABC") == "10.1000/ABC"
    assert normalize_doi("doi:10.1000/ABC") == "10.1000/ABC"


def test_reject_bad_doi():
    with pytest.raises(ValueError):
        normalize_doi("not-a-doi")


def test_normalize_pmcid():
    assert normalize_pmcid("pmc12345") == "PMC12345"


def test_reject_bad_pmcid():
    with pytest.raises(ValueError):
        normalize_pmcid("12345")


def test_pmid_shape():
    assert PMID_RE.fullmatch("123456")
    assert not PMID_RE.fullmatch("PMID123")
