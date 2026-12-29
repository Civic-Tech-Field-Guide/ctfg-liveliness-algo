"""The listing's links come from the site's Links API, not the Airtable Links table."""
import pytest
import requests

import timeliness_check as t


class R:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}
        self.headers = {}
        self.text = str(self._body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


def test_links_are_read_by_listing_with_the_token(monkeypatch):
    calls = []

    def fake(method, url, **kw):
        calls.append((method, url, kw))
        return R(200, {"links": [
            {"link": "https://bsky.app/profile/x.bsky.social", "type": "Bluesky"},
            {"link": "https://example.org/report", "type": None},
            {"link": None, "type": "X"},
        ]})

    monkeypatch.setattr(t.requests, "request", fake)
    links = t.fetch_links_for_record("recABCDEFGHIJKLMN")
    assert links == [
        {"url": "https://bsky.app/profile/x.bsky.social", "type": "Bluesky"},
        {"url": "https://example.org/report", "type": ""},
    ]
    method, url, kw = calls[0]
    assert method == "GET"
    assert url == t.LINKS_API
    # typed=1: a share-link submission no curator has approved has no Type and is not scored.
    assert kw["params"] == {"listing": "recABCDEFGHIJKLMN", "typed": "1", "limit": t.LINKS_FETCH}
    assert kw["headers"]["Authorization"] == f"Bearer {t.LINKS_API_TOKEN}"


def test_a_failed_read_raises_so_the_record_stays_in_the_queue(monkeypatch):
    monkeypatch.setattr(t.requests, "request", lambda *a, **k: R(401))
    with pytest.raises(requests.RequestException):
        t.fetch_links_for_record("recABCDEFGHIJKLMN")


def test_project_from_record_asks_for_the_records_own_links(monkeypatch):
    seen = []
    monkeypatch.setattr(t, "fetch_links_for_record", lambda rid: seen.append(rid) or [])
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    monkeypatch.setattr(t, "type_names", lambda rec: [])
    t.project_from_record({"id": "recABCDEFGHIJKLMN", "fields": {}})
    assert seen == ["recABCDEFGHIJKLMN"]


def test_the_startup_check_stops_the_run_when_the_api_refuses(monkeypatch):
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    monkeypatch.setattr(t.requests, "request", lambda *a, **k: R(503, {"error": "Links API not configured"}))
    with pytest.raises(SystemExit) as e:
        t.check_links_api()
    assert "503" in str(e.value)


def test_the_startup_check_passes_when_the_api_answers(monkeypatch):
    monkeypatch.setattr(t.requests, "request", lambda *a, **k: R(200, {"links": [], "total": 0}))
    t.check_links_api()


def test_the_startup_check_rides_out_a_passing_error(monkeypatch):
    answers = iter([R(502), R(200, {"links": [], "total": 0})])
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    monkeypatch.setattr(t.requests, "request", lambda *a, **k: next(answers))
    t.check_links_api()


def test_social_accounts_come_first_when_a_listing_has_more_links_than_the_cap(monkeypatch):
    rows = [{"link": f"https://example.org/r{i}", "type": "Project Resource"} for i in range(10)]
    rows.append({"link": "https://bsky.app/profile/x.bsky.social", "type": "Bluesky"})
    monkeypatch.setattr(t.requests, "request", lambda *a, **k: R(200, {"links": rows}))
    links = t.fetch_links_for_record("recABCDEFGHIJKLMN")
    assert len(links) == t.LINKS_CAP
    assert links[0] == {"url": "https://bsky.app/profile/x.bsky.social", "type": "Bluesky"}


def test_a_long_retry_after_is_capped_on_the_links_call(monkeypatch):
    waits = []
    answers = iter([R(429), R(200, {"links": []})])
    def fake(*a, **k):
        r = next(answers)
        if r.status_code == 429:
            r.headers = {"Retry-After": "60"}
        return r
    monkeypatch.setattr(t.time, "sleep", lambda s: waits.append(s))
    monkeypatch.setattr(t.requests, "request", fake)
    t.fetch_links_for_record("recABCDEFGHIJKLMN")
    assert waits and max(waits) <= t.LINKS_MAX_WAIT_S


def test_a_failed_read_is_a_links_api_fault_so_the_run_can_stop(monkeypatch):
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    monkeypatch.setattr(t.requests, "request", lambda *a, **k: R(502))
    with pytest.raises(t.LinksApiDown):
        t.fetch_links_for_record("recABCDEFGHIJKLMN")
