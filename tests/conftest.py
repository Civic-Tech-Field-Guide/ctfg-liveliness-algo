import os

# timeliness_check exits on import without a token. The tests never reach
# Airtable or the Links API, so any value will do.
os.environ.setdefault("AIRTABLE_PAT", "test")
os.environ.setdefault("LINKS_API_TOKEN", "test")
os.environ.setdefault("AIRTABLE_BASE_ID", "appTEST0000000000")

import pytest


@pytest.fixture(autouse=True)
def _no_option_lookup(monkeypatch):
    """The Not Applicable option check reads the base's schema; tests pin it."""
    import apply_adjudications
    monkeypatch.setattr(apply_adjudications, "_na_option", False)


@pytest.fixture(autouse=True)
def _no_tag_option_lookup(monkeypatch):
    """The ambiguous-tag check reads the base's schema; tests start from a clean field."""
    import timeliness_check
    monkeypatch.setattr(timeliness_check, "_ambiguous_tags", set())
    monkeypatch.setattr(timeliness_check, "_schema_cache", None)
