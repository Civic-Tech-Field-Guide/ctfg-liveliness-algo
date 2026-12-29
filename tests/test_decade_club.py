"""A listing the checker rules dead leaves the Decade-Plus Club network."""
import pytest

import timeliness_check as t

CLUB = t.DECADE_CLUB
OTHER = "recOTHERNETWORK01"


class _Answer:
    def __init__(self, status):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise t.requests.HTTPError(str(self.status_code))


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """The records written, in order, as {id: fields} pairs. Every write is accepted."""
    written = []

    def request(method, url, json=None, **kwargs):
        assert method == "PATCH" and json["typecast"] is True
        written.extend((r["id"], r["fields"]) for r in json["records"])
        return _Answer(200)
    monkeypatch.setattr(t, "_at_request", request)
    monkeypatch.setattr(t, "tags_writable", lambda tags, rid: True)
    return written


def _fields(networks, *tags):
    return {t.F_NETWORKS: networks, t.F_INTERNAL_TAGS: list(tags)}


def _rec(rid, networks, name=None, status="Inactive", activity=None):
    return {"id": rid, "fields": {t.F_NAME: name or rid, t.F_NETWORKS: networks,
                                  t.F_STATUS: status, t.F_ACTIVITY_STATUS: activity}}


def test_a_listing_set_back_to_active_since_the_read_stays_in(monkeypatch, sent):
    recs = [_rec("recA", [CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: _rec(rid, [CLUB], status="Active"))
    assert t.sweep_dead_from_club() == []
    assert sent == []


def test_the_club_goes_and_other_networks_stay():
    updates = t.club_removals([_rec("recA", [OTHER, CLUB])])
    assert updates == [{"id": "recA", "fields": {t.F_NETWORKS: [OTHER]}}]


def test_a_listing_only_in_the_club_ends_with_no_networks():
    updates = t.club_removals([_rec("recA", [CLUB])])
    assert updates == [{"id": "recA", "fields": {t.F_NETWORKS: []}}]


def test_a_listing_outside_the_club_is_not_written():
    assert t.club_removals([_rec("recA", [OTHER]), _rec("recB", None)]) == []


def test_the_read_asks_for_inactive_listings_in_any_network(monkeypatch):
    seen = {}

    def get_all(table, params=None):
        seen.update(table=table, params=params)
        return [], True
    monkeypatch.setattr(t, "at_get_all", get_all)
    t.fetch_dead_club_members()
    assert seen["table"] == t.LISTINGS_TABLE
    formula = seen["params"]["filterByFormula"]
    assert '{Status} = "Inactive"' in formula
    assert "{Networks}" in formula
    assert t.F_NETWORKS in seen["params"]["fields[]"]


def test_the_sweep_writes_the_removals_and_names_them(monkeypatch, capsys, sent):
    recs = [_rec("recA", [CLUB], "Old Project"), _rec("recB", [OTHER], "Elsewhere"),
            _rec("recC", [OTHER, CLUB], "Older Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    by_id = {r["id"]: r for r in recs}
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: by_id[rid])
    assert t.sweep_dead_from_club() == ["Old Project", "Older Project"]
    assert sent == [("recA", _fields([], t.TAG_LEFT_CLUB)),
                    ("recC", _fields([OTHER], t.TAG_LEFT_CLUB))]
    out = capsys.readouterr().out
    assert "Old Project" in out and "Older Project" in out


def test_a_refused_write_is_not_reported_as_removed(monkeypatch):
    recs = [_rec("recA", [CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: recs[0])

    monkeypatch.setattr(t, "_at_request", lambda *a, **k: _Answer(422))
    assert t.sweep_dead_from_club() == []


def test_a_failed_read_does_not_stop_the_run(monkeypatch, capsys):
    def down(*a, **k):
        raise t.requests.ConnectionError("down")
    monkeypatch.setattr(t, "at_get_all", down)
    assert t.sweep_dead_from_club() == []
    assert "::warning::" in capsys.readouterr().out


def test_networks_is_addressed_by_name_in_formulas():
    assert t._field_name(t.F_NETWORKS) == "Networks"
    assert t._field_name(t.F_INTERNAL_TAGS) == "Internal Tags"


@pytest.mark.parametrize("argv, swept", [
    ([], True),
    (["--no-write"], False),
    (["--records", "recA"], False),
])
def test_the_run_sweeps_the_club_after_scoring(monkeypatch, argv, swept):
    order = []
    monkeypatch.setattr(t.sys, "argv", ["timeliness_check.py", *argv])
    monkeypatch.setattr(t, "check_links_api", lambda: None)
    monkeypatch.setattr(t, "check_not_applicable_option", lambda: False)
    monkeypatch.setattr(t, "restore_scored_wrong", lambda: [])
    monkeypatch.setattr(t, "sweep_books_na", lambda: None)
    monkeypatch.setattr(t, "sweep_static_na", lambda: None)
    rec = _rec("recA", [CLUB])
    monkeypatch.setattr(t, "fetch_batch", lambda: [rec])
    monkeypatch.setattr(t, "named_records", lambda ids: ([rec], False))
    monkeypatch.setattr(t, "prefetch_parents", lambda records: None)

    def score(r, started=None):
        order.append("score")
        raise t.requests.ConnectionError("down")
    monkeypatch.setattr(t, "compute_liveliness", score)
    monkeypatch.setattr(t, "sweep_dead_from_club", lambda: order.append("sweep"))
    monkeypatch.setattr(t, "return_live_to_club", lambda: order.append("return"))
    monkeypatch.setattr(t, "run_failed", lambda *a: False)
    t.main()
    assert order == (["score", "sweep", "return"] if swept else ["score"])


def test_the_write_starts_from_the_networks_the_listing_holds_now(monkeypatch, sent):
    # A curator linked a new network after the sweep's read; the write keeps it.
    NEW = "recNEWNETWORK0001"
    recs = [_rec("recA", [CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: _rec(rid, [CLUB, NEW]))
    assert t.sweep_dead_from_club() == ["Old Project"]
    assert sent == [("recA", _fields([NEW], t.TAG_LEFT_CLUB))]


def test_a_listing_someone_already_took_out_is_not_written(monkeypatch, sent):
    recs = [_rec("recA", [CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: _rec(rid, [OTHER]))
    assert t.sweep_dead_from_club() == []
    assert sent == []


@pytest.mark.parametrize("second_read", ["raises", "refused"])
def test_a_failed_second_read_leaves_the_listing_for_the_next_run(monkeypatch, capsys, second_read, sent):
    recs = [_rec("recA", [OTHER, CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))

    def read(table, rid):
        if second_read == "raises":
            raise t.requests.ConnectionError("down")
        return None  # at_get_record's answer once its retries run out
    monkeypatch.setattr(t, "at_get_record", read)
    assert t.sweep_dead_from_club() == []
    assert sent == []
    out = capsys.readouterr().out
    assert "::warning::" in out and "Old Project" in out


def test_a_listing_a_curator_flagged_scored_wrong_stays_in(monkeypatch, sent):
    recs = [_rec("recA", [CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    monkeypatch.setattr(t, "at_get_record",
                        lambda table, rid: _rec(rid, [CLUB], activity="Scored wrong"))
    assert t.sweep_dead_from_club() == []
    assert sent == []


def test_each_listing_is_written_before_the_next_is_read(monkeypatch):
    recs = [_rec("recA", [CLUB]), _rec("recB", [CLUB])]
    order = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))

    def read(table, rid):
        order.append(("read", rid))
        return _rec(rid, [CLUB])
    monkeypatch.setattr(t, "at_get_record", read)
    monkeypatch.setattr(t, "_at_request", lambda *a, json=None, **k: (
        order.extend(("write", u["id"]) for u in json["records"]), _Answer(200))[1])
    t.sweep_dead_from_club()
    assert order == [("read", "recA"), ("write", "recA"), ("read", "recB"), ("write", "recB")]


def test_a_listing_is_tagged_in_the_write_that_takes_it_out(monkeypatch, sent):
    rec = _rec("recA", [CLUB])
    rec["fields"][t.F_INTERNAL_TAGS] = ["fetched"]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: ([rec], True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: rec)
    assert t.sweep_dead_from_club() == ["recA"]
    assert sent == [("recA", _fields([], "fetched", t.TAG_LEFT_CLUB))]


def test_a_listing_that_cannot_be_tagged_stays_in(monkeypatch, capsys, sent):
    recs = [_rec("recA", [CLUB], "Old Project")]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: recs[0])
    monkeypatch.setattr(t, "tags_writable", lambda tags, rid: False)
    assert t.sweep_dead_from_club() == []
    assert "Old Project" in capsys.readouterr().out
    assert sent == []


def _left(rid, networks, status="Active", name=None, tags=("fetched",)):
    rec = _rec(rid, networks, name, status)
    rec["fields"][t.F_INTERNAL_TAGS] = [*tags, t.TAG_LEFT_CLUB]
    return rec


@pytest.mark.parametrize("status", ["Active", None])
def test_a_listing_no_longer_inactive_returns_to_the_club(monkeypatch, capsys, status, sent):
    rec = _left("recA", [OTHER], status, name="Old Project")
    asked = {}

    def get_all(table, params=None):
        asked.update(params)
        return [rec], True
    monkeypatch.setattr(t, "at_get_all", get_all)
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: rec)
    assert t.return_live_to_club() == ["Old Project"]
    assert sent == [("recA", _fields([OTHER, CLUB], "fetched"))]
    assert t.TAG_LEFT_CLUB in asked["filterByFormula"]
    assert '!= "Inactive"' in asked["filterByFormula"]
    assert "Old Project" in capsys.readouterr().out


def test_a_curator_who_put_it_back_already_gets_no_second_link(monkeypatch, sent):
    rec = _left("recA", [CLUB])
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: ([rec], True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: rec)
    t.return_live_to_club()
    assert sent[0][1][t.F_NETWORKS] == [CLUB]


@pytest.mark.parametrize("now", ["Inactive", "N/A"])
def test_a_listing_inactive_again_or_na_stays_out(monkeypatch, sent, now):
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: ([_left("recA", [])], True))
    monkeypatch.setattr(t, "at_get_record", lambda table, rid: _left(rid, [], now))
    assert t.return_live_to_club() == []
    assert sent == []


def test_a_failed_read_of_the_returns_does_not_stop_the_run(monkeypatch, capsys):
    def down(*a, **k):
        raise t.requests.ConnectionError("down")
    monkeypatch.setattr(t, "at_get_all", down)
    assert t.return_live_to_club() == []
    assert "::warning::" in capsys.readouterr().out
