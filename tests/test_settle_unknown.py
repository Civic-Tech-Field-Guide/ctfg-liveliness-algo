"""What the runner does with a record the scorer reported as Unknown. No network."""

import os
import sys
from datetime import date

import pytest

os.environ.setdefault("AIRTABLE_PAT", "test-only")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import timeliness_check as t  # noqa: E402

TODAY = date(2026, 11, 10)

UNKNOWN = {
    "score": None,
    "activity_status": "Unknown",
    "status": None,
    "last_activity_date": None,
    "breakdown": "No dated activity found in code, feeds, social posts or on the project's own page (0)\n"
                 "Website is responding, but nothing dated and recent was found to go with it (+5)\n"
                 "Nothing dated was found in code, feeds or social posts, so there is no evidence "
                 "either way about whether this project is still running. A reachable website only "
                 "shows the address still resolves. Reported as Unknown rather than scored.",
    "discovered_url": None,
    "adjudication": None,
}


@pytest.fixture(autouse=True)
def no_graveyard(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {"recGrave": "graveyard"})


def rec(types=(), parents=(), rid="recChild0000000001"):
    return {"id": rid, "fields": {t.F_TYPE: list(types), t.F_PARENTS: list(parents)}}


def parent(name, score, status, checked="2026-11-01", **extra):
    fields = {t.F_NAME: name, t.F_LIVELINESS: score, t.F_ACTIVITY_STATUS: status,
              t.F_LAST_CHECK: checked,
              t.F_BREAKDOWN: "Total: %g out of 100 - %s" % (score, status) if score is not None else ""}
    fields.update(extra)
    return {"fields": fields}


def no_lookups(rid):
    raise AssertionError("no parent should be read")


def settle(record, result=UNKNOWN, parents=None, not_applicable=True):
    get = parents.get if parents is not None else no_lookups
    return t.settle_unknown(record, result, get, not_applicable=not_applicable, today=TODAY)


# ── Not Applicable ────────────────────────────────────────────────────────────

def test_a_document_only_listing_is_not_applicable():
    out = settle(rec(["Document"]))
    assert out["activity_status"] == t.AS_NOT_APPLICABLE == "Not Applicable"
    assert out["score"] is None and out["status"] is None
    assert "Reported as Unknown" not in out["breakdown"]
    assert "finished piece of work" in out["breakdown"]


def test_every_type_outside_the_finished_list_counts_as_running(monkeypatch):
    # The finished types are listed; anything else, including an option added
    # to the field later, counts as something that runs. One rule decides.
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    assert t.FINISHED_TYPES == {"document"}
    assert not hasattr(t, "STATIC_TYPES") and not hasattr(t, "only_static_types")
    for kind in ("Event", "Publication", "Database", "Course", "Platform", "Product",
                 "Working groups", "Method", "Person", "Feature", "A type added next year"):
        assert not t.is_na_candidate(rec([kind]))
        assert not t.is_na_candidate(rec(["Document", kind]))
    assert t.is_na_candidate(rec(["Document"]))
    # Resource is not finished work: a resource hub keeps growing.
    assert not t.is_na_candidate(rec(["Resource"]))
    assert not t.is_na_candidate(rec(["Document", "Resource"]))


def test_a_static_type_beside_a_running_one_is_not_settled_as_static(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    assert not t.is_na_candidate(rec(["Document", "Tool or platform"]))
    out = settle(rec(["Document", "Tool or platform"]), parents={})
    assert out["activity_status"] == "Unknown"


def test_a_listing_with_no_type_is_not_static(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    assert not t.is_na_candidate(rec([]))


def test_a_scored_finished_listing_gets_no_score_or_band():
    # Finished work is not scored, even when the package found a date.
    scored = dict(UNKNOWN, score=85, activity_status="Active", status="N/A")
    out = settle(rec(["Document"]), scored)
    assert out["activity_status"] == t.AS_NOT_APPLICABLE
    assert out["score"] is None and out["status"] is None


def test_without_the_select_option_a_finished_listing_is_left_as_it_is():
    out = settle(rec(["Document"]), not_applicable=False)
    assert out["leave_alone"] is True


def test_finished_work_keeps_its_na_and_gets_one_explanation():
    finished = dict(UNKNOWN, status="N/A", breakdown=UNKNOWN["breakdown"] +
                    "\nThis listing is a finished piece of work rather than something that runs")
    out = settle(rec(["Document"], ["recA"]), finished, parents={"recA": parent("A", 85, "Active")})
    assert out["status"] is None              # Status is left alone
    assert out["activity_status"] == t.AS_NOT_APPLICABLE
    assert out["score"] is None
    assert "describes something fixed" not in out["breakdown"]


def test_the_option_check_reads_the_field_choices(monkeypatch):
    class R:
        status_code = 200
        def raise_for_status(self):
            pass
        def __init__(self, names):
            self.names = names
        def json(self):
            return {"tables": [{"fields": [{"id": t.F_ACTIVITY_STATUS, "options": {
                "choices": [{"name": n} for n in self.names]}}]}]}
    monkeypatch.setattr(t, "_at_request", lambda *a, **k: R(["Active", "Unknown"]))
    assert t.check_not_applicable_option() is False
    # The schema is read once per run; each case here stands for a new run.
    monkeypatch.setattr(t, "_schema_cache", None)
    monkeypatch.setattr(t, "_at_request", lambda *a, **k: R(["Active", "Not Applicable"]))
    assert t.check_not_applicable_option() is True
    def boom(*a, **k):
        raise RuntimeError("403")
    monkeypatch.setattr(t, "_schema_cache", None)
    monkeypatch.setattr(t, "_at_request", boom)
    assert t.check_not_applicable_option() is False


# ── Parent organization ───────────────────────────────────────────────────────

def test_an_unknown_listing_takes_its_parents_score():
    out = settle(rec(["Project"], ["recP"]), parents={"recP": parent("Code for Somewhere", 85, "Active")})
    assert out["score"] == 85 and out["activity_status"] == "Active"
    assert out["status"] is None
    assert "Code for Somewhere" in out["breakdown"]
    assert out["breakdown"].endswith("Total: 85 out of 100 - Active")
    assert "Reported as Unknown" not in out["breakdown"]


def test_an_event_with_a_parent_takes_the_parents_score():
    out = settle(rec(["Event"], ["recP"]), parents={"recP": parent("Org", 60, "Likely Active")})
    assert out["activity_status"] == "Likely Active"


@pytest.mark.parametrize("score, band", [(30, "Possibly Inactive"), (10, "Inactive")])
def test_only_a_running_parent_lends_its_score(score, band):
    # A parent that looks stale is no evidence its project is running either,
    # and lending a low score would mark a listing inactive on its parent's say.
    out = settle(rec(["Project"], ["recA"]), parents={"recA": parent("A", score, band)})
    assert out["activity_status"] == "Unknown"


def test_the_best_scored_parent_is_used():
    parents = {"recA": parent("A", 50, "Likely Active"), "recB": parent("B", 80, "Active")}
    out = settle(rec(["Project"], ["recA", "recB"]), parents=parents)
    assert out["score"] == 80 and "B" in out["breakdown"]


@pytest.mark.parametrize("why, p", [
    ("unknown", parent("A", None, "Unknown")),
    ("retired", parent("A", 5, "Inactive", **{t.F_STATUS: "Inactive"})),
    ("n/a", parent("A", 80, "Active", **{t.F_STATUS: "N/A"})),
    ("graveyard", parent("A", 80, "Active", **{t.F_CATEGORIES: ["recGrave"]})),
    ("stale", parent("A", 80, "Active", checked="2026-03-01")),
    ("never checked", parent("A", 80, "Active", checked=None)),
    ("exempt", parent("A", 100, "Active", **{t.F_FALSE_INACTIVE: True})),
    ("borrowed", parent("A", 90, "Active", **{t.F_BREAKDOWN:
        "Nothing on this listing could be dated, %s, G, which scores 90" % t.PARENT_SENTENCE})),
])
def test_a_parent_with_no_score_worth_lending_gives_nothing(why, p):
    out = settle(rec(["Project"], ["recA"]), parents={"recA": p})
    assert out["activity_status"] == "Unknown", why


def test_a_record_listed_as_its_own_parent_is_ignored():
    me = "recChild0000000001"
    assert settle(rec(["Project"], [me], rid=me))["activity_status"] == "Unknown"


def test_a_not_applicable_record_is_not_queued_for_a_reading():
    # A reading of the page would later rewrite its breakdown and score over
    # the Not Applicable. A borrowed score stays queued: see the fourth review.
    queued = dict(UNKNOWN, adjudication={"score": None, "activity_status": "Unknown",
                                         "status": None, "raw_score": 5, "reasons": []})
    assert settle(rec(["Document"]), queued)["adjudication"] is None
    assert queued["adjudication"]["score"] is None      # the scorer's own row is not mutated


def test_each_parent_is_fetched_once_with_only_the_fields_used(monkeypatch):
    calls = []
    class R:
        status_code = 200
        def json(self):
            return {"records": [dict(parent("Org", 85, "Active"), id="recParent00000001")]}
    def get(url, params=None, timeout=None, **k):
        calls.append((url, params))
        assert timeout is not None and timeout <= t.PARENT_TIMEOUT_S
        return R()
    monkeypatch.setattr(t.requests, "get", get)
    monkeypatch.setattr(t, "_parent_cache", {})
    pid = "recParent00000001"
    for _ in range(3):
        assert t.settle_unknown(rec(["Project"], [pid]), UNKNOWN, not_applicable=True,
                                today=TODAY)["score"] == 85
    assert len(calls) == 1
    url, params = calls[0]
    # The single-record endpoint answers fields[] with a 422, so the list
    # endpoint is asked, filtered to the one record.
    assert url.endswith(t.LISTINGS_TABLE)
    assert "RECORD_ID()='%s'" % pid in dict(params)["filterByFormula"]
    assert sorted(v for k, v in params if k == "fields[]") == sorted(t.PARENT_FIELDS)


def test_a_timed_out_record_is_left_alone():
    assert settle(rec(["Document"]), None) is None


def test_a_borrowed_score_reads_as_one_reason_and_a_total():
    out = settle(rec(["Project"], ["recP"]), parents={"recP": parent("Org", 85, "Active")})
    lines = out["breakdown"].split("\n")
    assert len(lines) == 2
    assert "(+" not in out["breakdown"]
    assert "Org" in lines[0] and lines[1] == "Total: 85 out of 100 - Active"


def test_a_borrowed_score_keeps_the_reason_nothing_could_be_checked():
    nothing = dict(UNKNOWN, breakdown="Nothing on this listing could be checked: no working "
                   "website address, no code repository, no feed and no reachable social accounts.")
    out = settle(rec(["Project"], ["recP"]), nothing, parents={"recP": parent("Org", 85, "Active")})
    lines = out["breakdown"].split("\n")
    assert lines[0] == nothing["breakdown"] and len(lines) == 3


def test_finished_work_says_why_even_when_the_scorer_had_nothing_to_check():
    finished = dict(UNKNOWN, status="N/A", breakdown="Nothing on this listing could be checked: "
                    "no working website address, no code repository, no feed and no reachable "
                    "social accounts.")
    out = settle(rec(["Document"]), finished)
    assert out["activity_status"] == t.AS_NOT_APPLICABLE
    assert "finished piece of work" in out["breakdown"]


def test_a_refused_parent_lookup_is_reported_once(monkeypatch, capsys):
    class R:
        status_code = 403
        def json(self):
            return {}
    monkeypatch.setattr(t.requests, "get", lambda *a, **k: R())
    monkeypatch.setattr(t, "_parent_cache", {})
    monkeypatch.setattr(t, "_parent_fetch_warned", set(), raising=False)
    for pid in ("recParent00000001", "recParent00000002"):
        out = t.settle_unknown(rec(["Project"], [pid]), UNKNOWN, not_applicable=True, today=TODAY)
        assert out["activity_status"] == "Unknown"
    err = capsys.readouterr()
    assert (err.out + err.err).count("403") == 1


def test_a_network_failure_on_a_parent_keeps_the_childs_own_result(monkeypatch):
    def down(*a, **k):
        raise t.requests.ConnectionError("down")
    monkeypatch.setattr(t.requests, "get", down)
    monkeypatch.setattr(t, "_parent_cache", {})
    out = t.settle_unknown(rec(["Project"], ["recParent00000001"]), UNKNOWN,
                           not_applicable=True, today=TODAY)
    assert out is UNKNOWN


def test_a_record_rescored_this_run_lends_its_new_verdict(monkeypatch):
    pid = "recParent00000001"
    monkeypatch.setattr(t, "_parent_cache", {pid: parent("Org", 85, "Active", checked="2026-10-01")})
    scored = {"id": pid, "fields": {t.F_NAME: "Org", t.F_LIVELINESS: 85,
                                    t.F_ACTIVITY_STATUS: "Active", t.F_TYPE: ["Organization"]}}
    t.remember_scored(scored, {t.F_LIVELINESS: 10, t.F_ACTIVITY_STATUS: "Inactive",
                               t.F_LAST_CHECK: "2026-11-10"})
    out = t.settle_unknown(rec(["Project"], [pid]), UNKNOWN, not_applicable=True, today=TODAY)
    assert out["activity_status"] == "Unknown"
    # A record that timed out has no new verdict, so it is forgotten instead.
    t.remember_scored(scored, None)
    assert pid not in t._parent_cache


def test_type_names_has_one_definition():
    import inspect
    source = inspect.getsource(t)
    assert source.count('t.get("name") if isinstance(t, dict) else t') == 1



# ── Third review ──────────────────────────────────────────────────────────────

def test_the_record_time_budget_is_not_swallowed_by_a_parent_lookup():
    def out_of_time(rid):
        raise t.RecordTimeout()
    with pytest.raises(t.RecordTimeout):
        t.parent_lookup(rec(["Project"], ["recP"]), out_of_time, TODAY)


def _respond(monkeypatch, status, records=()):
    calls = []
    class R:
        status_code = status
        def json(self):
            return {"records": list(records)}
    def get(url, params=None, timeout=None, **k):
        calls.append(dict(params))
        return R()
    monkeypatch.setattr(t.requests, "get", get)
    monkeypatch.setattr(t, "_parent_cache", {})
    monkeypatch.setattr(t, "_parent_fetch_warned", set())
    monkeypatch.setattr(t, "_parent_failed_hard", set())
    monkeypatch.setattr(t, "_parent_unreadable", set())
    return calls


@pytest.mark.parametrize("status", [429, 503])
def test_a_busy_airtable_is_asked_again_for_the_next_child(monkeypatch, status):
    calls = _respond(monkeypatch, status)
    for _ in range(2):
        t.settle_unknown(rec(["Project"], ["recParent00000001"]), UNKNOWN,
                         not_applicable=True, today=TODAY)
    assert len(calls) == 2


@pytest.mark.parametrize("status", [403, 404, 422])
def test_a_refusal_is_not_asked_again(monkeypatch, status):
    calls = _respond(monkeypatch, status)
    for _ in range(2):
        t.settle_unknown(rec(["Project"], ["recParent00000001"]), UNKNOWN,
                         not_applicable=True, today=TODAY)
    assert len(calls) == 1


def test_a_childs_parents_are_fetched_in_one_request(monkeypatch):
    a, b = "recParent00000001", "recParent00000002"
    calls = _respond(monkeypatch, 200, [dict(parent("A", 60, "Likely Active"), id=a),
                                        dict(parent("B", 80, "Active"), id=b)])
    out = t.settle_unknown(rec(["Project"], [a, b]), UNKNOWN, not_applicable=True, today=TODAY)
    assert len(calls) == 1
    assert a in calls[0]["filterByFormula"] and b in calls[0]["filterByFormula"]
    assert out["score"] == 80


def test_the_child_takes_the_parents_own_band():
    # The stored band is the verdict that passed the lending check; a band
    # recomputed from the number could disagree with it.
    out = settle(rec(["Project"], ["recP"]), parents={"recP": parent("Org", 72, "Likely Active")})
    assert out["activity_status"] == "Likely Active"
    assert out["breakdown"].endswith("Total: 72 out of 100 - Likely Active")


def test_a_rescored_parent_keeps_its_curator_exemption_in_the_cache(monkeypatch):
    pid = "recParent00000001"
    monkeypatch.setattr(t, "_parent_cache", {})
    scored = {"id": pid, "fields": {t.F_NAME: "Org", t.F_FALSE_INACTIVE: True,
                                    t.F_CATEGORIES: ["recOther"]}}
    t.remember_scored(scored, {t.F_LIVELINESS: 85, t.F_ACTIVITY_STATUS: "Active",
                               t.F_LAST_CHECK: "2026-11-10"})
    assert t._parent_cache[pid]["fields"][t.F_FALSE_INACTIVE] is True
    out = t.settle_unknown(rec(["Project"], [pid]), UNKNOWN, not_applicable=True, today=TODAY)
    assert out["activity_status"] == "Unknown"


def test_a_borrowed_score_does_not_say_nothing_dated_twice():
    out = settle(rec(["Project"], ["recP"]), parents={"recP": parent("Org", 85, "Active")})
    assert out["breakdown"].lower().count("nothing") == 1


def test_the_option_check_asks_the_base_the_run_uses(monkeypatch):
    urls = []
    def request(method, url, **k):
        urls.append(url)
        raise RuntimeError("stop")
    monkeypatch.setattr(t, "_at_request", request)
    monkeypatch.setattr(t, "AT_BASE", "https://api.airtable.com/v0/appOther00000000")
    t.check_not_applicable_option()
    assert urls == ["https://api.airtable.com/v0/meta/bases/appOther00000000/tables"]


# ── The Internal Tags marker ──────────────────────────────────────────────────

def test_a_parent_tagged_as_borrowed_lends_nothing():
    p = parent("A", 90, "Active", **{t.F_INTERNAL_TAGS: ["fetched", t.TAG_PARENT_SCORE]})
    assert settle(rec(["Project"], ["recA"]), parents={"recA": p})["activity_status"] == "Unknown"


def test_a_parent_with_other_tags_still_lends():
    p = parent("A", 90, "Active", **{t.F_INTERNAL_TAGS: ["fetched"]})
    assert settle(rec(["Project"], ["recA"]), parents={"recA": p})["score"] == 90


def test_a_borrowed_result_says_so_and_others_do_not():
    out = settle(rec(["Project"], ["recP"]), parents={"recP": parent("Org", 85, "Active")})
    assert out["borrowed"] is True
    assert not settle(rec(["Document"])).get("borrowed")
    assert not settle(rec(["Project"]), parents={}).get("borrowed")


@pytest.mark.parametrize("existing, borrowed, expected", [
    ([], True, [t.TAG_PARENT_SCORE]),
    (None, True, [t.TAG_PARENT_SCORE]),
    (["fetched"], True, ["fetched", t.TAG_PARENT_SCORE]),
    (["fetched", t.TAG_PARENT_SCORE], False, ["fetched"]),
    ([t.TAG_PARENT_SCORE], False, []),
    ([t.TAG_PARENT_SCORE], True, None),
    (["fetched"], False, None),
    (None, False, None),
])
def test_tags_after(existing, borrowed, expected):
    assert t.tags_after(existing, borrowed) == expected


def _one_shot(monkeypatch, status=200):
    sent = []
    class R:
        status_code = status
        def raise_for_status(self):
            if status >= 400:
                raise t.requests.HTTPError(str(status))
        def json(self): return {"fields": {}}
    def req(method, url, **kw):
        sent.append((method, url, kw))
        return R()
    monkeypatch.setattr(t.requests, "request", req)
    monkeypatch.setattr(t.time, "sleep", lambda s: sent.append(("slept", s, {})))
    return sent


def test_the_tag_write_is_typecast_and_carries_only_the_tags(monkeypatch):
    sent = _one_shot(monkeypatch)
    t.write_tags("recX", ["fetched", t.TAG_PARENT_SCORE])
    (method, url, kw), = sent
    assert method == "PATCH" and url.endswith(t.LISTINGS_TABLE)
    assert kw["timeout"] <= t.PARENT_TIMEOUT_S
    assert kw["json"]["typecast"] is True
    assert kw["json"]["records"] == [{"id": "recX", "fields": {
        t.F_INTERNAL_TAGS: ["fetched", t.TAG_PARENT_SCORE]}}]


def test_a_rescored_record_carries_its_new_tags_in_the_cache(monkeypatch):
    monkeypatch.setattr(t, "_parent_cache", {})
    r = {"id": "recP", "fields": {t.F_NAME: "Org", t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE]}}
    t.remember_scored(r, {t.F_LIVELINESS: 80, t.F_ACTIVITY_STATUS: "Active",
                          t.F_LAST_CHECK: "2026-11-09", t.F_INTERNAL_TAGS: []})
    assert t._parent_cache["recP"]["fields"][t.F_INTERNAL_TAGS] == []
    assert t.F_INTERNAL_TAGS in t.PARENT_FIELDS


def test_a_timed_out_legacy_borrowed_record_gets_the_tag_before_its_sentence_goes():
    # A timeout clears the breakdown, which on a record scored before the tag
    # was its only marker. The old score stays, so the marker has to as well.
    old = {"id": "recB", "fields": {t.F_BREAKDOWN: "Nothing could be dated, %s, A, which scores 80"
                                    % t.PARENT_SENTENCE}}
    assert t.tags_for(old, None) == [t.TAG_PARENT_SCORE]
    assert t.tags_for({"id": "recC", "fields": {t.F_BREAKDOWN: "Website (+5)"}}, None) is None


def test_tags_for_follows_the_new_verdict():
    tagged = {"id": "recB", "fields": {t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE]}}
    assert t.tags_for(tagged, dict(UNKNOWN, score=70, activity_status="Active")) == []
    assert t.tags_for(tagged, dict(UNKNOWN, borrowed=True)) is None


# ── Fourth review ─────────────────────────────────────────────────────────────

QUEUED = {"score": None, "activity_status": "Unknown", "status": None,
          "raw_score": 5, "reasons": []}


def test_a_borrowed_score_keeps_the_childs_page_queued_for_a_reading():
    # The child's own page could say it has shut down. A reading of that page
    # still reaches a person, and a closure they accept outranks the parent.
    queued = dict(UNKNOWN, adjudication=dict(QUEUED))
    out = settle(rec(["Project"], ["recP"]), queued, parents={"recP": parent("Org", 85, "Active")})
    assert out["score"] == 85
    assert out["adjudication"] is not None
    assert out["adjudication"]["borrowed_from"] == "Org"
    # The reviewer sees what a closure would override: the borrowed score.
    assert out["adjudication"]["score"] == 85
    assert out["adjudication"]["activity_status"] == "Active"
    assert queued["adjudication"].get("borrowed_from") is None   # not mutated


def test_a_child_whose_own_page_says_it_closed_is_never_settled_by_a_parent():
    closed = dict(UNKNOWN, score=10, activity_status="Inactive", status="Inactive",
                  breakdown="The page says it has finished (\"we have closed\")\nTotal: 10 out of 100 - Inactive")
    out = settle(rec(["Project"], ["recP"]), closed, parents={"recP": parent("Org", 85, "Active")})
    assert out is closed


def test_a_parent_whose_last_check_did_not_finish_lends_nothing():
    # A timed-out check advances Last timeliness check and clears the
    # breakdown, so the date alone would make an old score look current.
    stale = parent("Org", 85, "Active", **{t.F_BREAKDOWN: ""})
    out = settle(rec(["Project"], ["recP"]), parents={"recP": stale})
    assert out["activity_status"] == "Unknown"


@pytest.mark.parametrize("line", [
    "Website is responding, but nothing dated and recent was found to go with it (+5)",
    "1 social account reachable (+10)",
    "Website did not respond (-50, because the score cannot go below 0)",
    "Footer copyright (no change, the score cannot go above 100)",
])
def test_a_lone_points_line_does_not_survive_above_a_borrowed_total(line):
    single = dict(UNKNOWN, breakdown=line + "\n" + UNKNOWN["breakdown"].split("\n")[-1])
    out = settle(rec(["Project"], ["recP"]), single, parents={"recP": parent("Org", 85, "Active")})
    assert line not in out["breakdown"]
    assert len(out["breakdown"].split("\n")) == 2


def test_a_busy_parent_lookup_leaves_a_borrowed_score_in_place():
    def busy(pid):
        raise t.requests.ConnectionError("busy")
    was_borrowed = rec(["Project"], ["recP"])
    was_borrowed["fields"][t.F_INTERNAL_TAGS] = [t.TAG_PARENT_SCORE]
    was_borrowed["fields"][t.F_LAST_CHECK] = "2026-11-08"
    out = t.settle_unknown(was_borrowed, UNKNOWN, busy, not_applicable=True, today=TODAY)
    assert out["retry_parent"] is True
    # A record that never borrowed has nothing to lose, and keeps its own result.
    assert t.settle_unknown(rec(["Project"], ["recP"]), UNKNOWN, busy,
                            not_applicable=True, today=TODAY) is UNKNOWN


def test_a_busy_parent_lookup_on_the_default_path_is_seen_as_busy(monkeypatch):
    _respond(monkeypatch, 429)
    was_borrowed = rec(["Project"], ["recParent00000001"])
    was_borrowed["fields"][t.F_BREAKDOWN] = "x, %s, Org, which scores 80" % t.PARENT_SENTENCE
    was_borrowed["fields"][t.F_LAST_CHECK] = "2026-11-08"
    out = t.settle_unknown(was_borrowed, UNKNOWN, not_applicable=True, today=TODAY)
    assert out["retry_parent"] is True


def test_a_missing_parent_lookup_is_not_busy(monkeypatch):
    # The parent is absent from a 200 answer: it is not there.
    _respond(monkeypatch, 200, [])
    was_borrowed = rec(["Project"], ["recParent00000001"])
    was_borrowed["fields"][t.F_INTERNAL_TAGS] = [t.TAG_PARENT_SCORE]
    out = t.settle_unknown(was_borrowed, UNKNOWN, not_applicable=True, today=TODAY)
    assert not out.get("retry_parent")


def test_not_applicable_leaves_status_alone():
    # Status sync is deferred: Not Applicable writes the band, score and breakdown only.
    out = settle(rec(["Document"]))
    assert out["activity_status"] == t.AS_NOT_APPLICABLE
    assert t.F_STATUS not in t.result_fields(out, "2026-11-10")


def test_a_scored_result_without_a_status_leaves_status_alone():
    scored = dict(UNKNOWN, score=55, activity_status="Likely Active", status=None)
    assert t.F_STATUS not in t.result_fields(scored, "2026-11-10")


def test_finished_work_still_writes_na_status():
    finished = dict(UNKNOWN, status="N/A")
    out = settle(rec(["Method"]), finished)
    assert t.result_fields(out, "2026-11-10")[t.F_STATUS] == "N/A"


def _na_rec(rid, status=None, types=("Document",), activity=None, score=None, **extra):
    f = {t.F_TYPE: list(types)}
    if status:
        f[t.F_STATUS] = status
    if activity:
        f[t.F_ACTIVITY_STATUS] = activity
    if score is not None:
        f[t.F_LIVELINESS] = score
    f.update(extra)
    return {"id": rid, "fields": f}


def test_static_sweep_settles_documents_the_queue_skips(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    records = [
        _na_rec("recA", status="N/A"),                               # books rule already ran
        _na_rec("recB"),                                             # a document past page one
        _na_rec("recC", types=("Organization", "Document")),         # an organization: left alone
        _na_rec("recD", status="N/A", activity="Unknown"),
        _na_rec("recE", status="N/A", score=40),                     # has a score: left alone
        _na_rec("recF", status="N/A", activity="Active"),            # a band: left alone
    ]
    updates = t.static_na_updates(records)
    by = {u["id"]: u["fields"] for u in updates}
    assert set(by) == {"recA", "recB", "recD"}
    assert by["recA"] == {t.F_ACTIVITY_STATUS: t.AS_NOT_APPLICABLE}
    assert by["recB"] == {t.F_ACTIVITY_STATUS: t.AS_NOT_APPLICABLE, t.F_STATUS: "N/A"}


def test_parents_for_a_whole_batch_are_read_in_few_requests(monkeypatch):
    pids = ["recParent%08d" % i for i in range(120)]
    calls = _respond(monkeypatch, 200, [dict(parent("P", 80, "Active"), id=p) for p in pids])
    batch = [rec(["Project"], [p], rid="recChild%010d" % i) for i, p in enumerate(pids)]
    t.prefetch_parents(batch)
    assert len(calls) == 3                       # 50 per request
    for r in batch:
        t.settle_unknown(r, UNKNOWN, not_applicable=True, today=TODAY)
    assert len(calls) == 3                       # every child found its parent cached


# ── Fifth review ──────────────────────────────────────────────────────────────

def test_tags_are_worked_out_again_from_what_the_record_holds_now():
    rec0 = {"id": "recX", "fields": {t.F_INTERNAL_TAGS: ["fetched"]}}
    new = t.tags_after(rec0["fields"][t.F_INTERNAL_TAGS], True)
    now = lambda table, rid: {"fields": {t.F_INTERNAL_TAGS: ["fetched", "needs review"]}}
    assert t.refresh_tags("recX", new, rec0, now) == ["fetched", "needs review", t.TAG_PARENT_SCORE]
    # Already there by now: nothing to write.
    there = lambda table, rid: {"fields": {t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE]}}
    assert t.refresh_tags("recX", new, rec0, there) is None
    # A failed read falls back to the tags read with the batch.
    def down(table, rid):
        raise t.requests.ConnectionError()
    assert t.refresh_tags("recX", new, rec0, down) == new


def test_a_parent_answer_that_is_not_json_costs_only_the_borrowed_score(monkeypatch):
    class R:
        status_code = 200
        def json(self):
            raise ValueError("not json")
    monkeypatch.setattr(t.requests, "get", lambda *a, **k: R())
    monkeypatch.setattr(t, "_parent_cache", {})
    out = t.settle_unknown(rec(["Project"], ["recParent00000001"]), UNKNOWN,
                           not_applicable=True, today=TODAY)
    assert out["activity_status"] == "Unknown"


def test_the_static_sweep_asks_only_for_records_without_a_score():
    import inspect
    assert "BLANK()" in inspect.getsource(t.fetch_static_na_candidates)


def test_a_tag_object_still_marks_a_borrowed_parent():
    p = parent("Org", 85, "Active", **{t.F_INTERNAL_TAGS: [{"id": "sel1", "name": t.TAG_PARENT_SCORE}]})
    out = settle(rec(["Project"], ["recP"]), parents={"recP": p})
    assert out["activity_status"] == "Unknown"


def _borrowed(checked):
    r = rec(["Project"], ["recParent00000001"])
    r["fields"][t.F_INTERNAL_TAGS] = [t.TAG_PARENT_SCORE]
    r["fields"][t.F_LAST_CHECK] = checked
    return r


def test_a_busy_lookup_defers_however_long_ago_the_record_was_checked(monkeypatch):
    # The daily queue brings a record back about every 80 days, so a deferral
    # bounded by the last check date would never fire.
    _respond(monkeypatch, 503)
    out = t.settle_unknown(_borrowed("2026-08-01"), UNKNOWN, not_applicable=True, today=TODAY)
    assert out["retry_parent"] is True
    r = _borrowed("2026-11-08")
    del r["fields"][t.F_LAST_CHECK]
    assert t.settle_unknown(r, UNKNOWN, not_applicable=True, today=TODAY)["retry_parent"] is True


def test_a_deferred_record_only_moves_to_the_back_of_the_queue():
    # Score, breakdown and tag stay as they are; the stamp keeps the record
    # from coming straight back, so it is not deferred run after run.
    assert t.deferred_fields("2026-11-10") == {t.F_LAST_CHECK: "2026-11-10"}


def test_a_401_is_not_busy_and_is_reported_loudly(monkeypatch, capsys):
    _respond(monkeypatch, 401)
    out = t.settle_unknown(_borrowed("2026-11-08"), UNKNOWN, not_applicable=True, today=TODAY)
    assert not out.get("retry_parent")
    assert "::error::" in capsys.readouterr().out


def test_a_refused_prefetch_chunk_leaves_each_parent_to_its_own_lookup(monkeypatch):
    # One bad batched request says nothing about any one parent in it.
    calls = _respond(monkeypatch, 422)
    t.prefetch_parents([rec(["Project"], ["recParent00000001"])])
    assert "recParent00000001" not in t._parent_cache
    t.settle_unknown(rec(["Project"], ["recParent00000001"]), UNKNOWN,
                     not_applicable=True, today=TODAY)
    assert len(calls) == 2


def test_a_busy_tag_write_is_tried_once_and_never_waits(monkeypatch):
    # Tags are written outside the record's time budget, so a Retry-After
    # there could hold the whole run. The breakdown still marks the score.
    sent = _one_shot(monkeypatch, 429)
    with pytest.raises(t.requests.RequestException):
        t.write_tags("recX", [t.TAG_PARENT_SCORE])
    assert len(sent) == 1


def test_the_tag_refresh_read_is_tried_once_and_falls_back(monkeypatch):
    sent = _one_shot(monkeypatch, 429)
    rec0 = {"id": "recX", "fields": {t.F_INTERNAL_TAGS: ["fetched"]}}
    assert t.refresh_tags("recX", ["fetched", t.TAG_PARENT_SCORE], rec0) == \
        ["fetched", t.TAG_PARENT_SCORE]
    assert len(sent) == 1 and sent[0][2]["timeout"] <= t.PARENT_TIMEOUT_S


def test_a_document_that_is_also_an_organization_is_scored(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    both = _na_rec("recC", types=("Organization", "Document"))
    both["fields"][t.F_CATEGORIES] = ["recCat"]
    assert t.exclusion_reason(both) is None
    alone = _na_rec("recB")
    alone["fields"][t.F_CATEGORIES] = ["recCat"]
    assert t.exclusion_reason(alone) == "document"


def test_the_static_sweep_does_not_fetch_documents_with_an_ongoing_type(monkeypatch):
    asked = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (asked.append(params) or ([], True)))
    t.fetch_static_na_candidates()
    formula = asked[0]["filterByFormula"]
    assert '", document,"' in formula
    assert "organization" not in formula      # the finished list decides, not an ongoing one


# ── Round 2 ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", [403, 404, 422])
def test_an_unreadable_parent_defers_a_borrowed_score(monkeypatch, status):
    calls = _respond(monkeypatch, status)
    out = t.settle_unknown(_borrowed("2026-11-08"), UNKNOWN, not_applicable=True, today=TODAY)
    assert out["retry_parent"] is True
    t.settle_unknown(_borrowed("2026-11-08"), UNKNOWN, not_applicable=True, today=TODAY)
    assert len(calls) == 1          # still not asked again


def test_a_missing_parent_is_not_busy(monkeypatch):
    _respond(monkeypatch, 200, [])
    out = t.settle_unknown(_borrowed("2026-11-08"), UNKNOWN, not_applicable=True, today=TODAY)
    assert not out.get("retry_parent")


def test_a_borrowed_result_writes_no_status():
    # Status sync is deferred until scoring is solid; a parent's score never sets it.
    out = settle(rec(["Project"], ["recP"]), parents={"recP": parent("Org", 85, "Active")})
    assert t.F_STATUS not in t.result_fields(out, "2026-11-10")




def test_parent_ids_skips_empty_entries_and_the_record_itself():
    r = rec(["Project"], [None, {"id": "recA"}, "recChild0000000001", "recB", {}, "recC", "recD"])
    assert t.parent_ids(r) == ["recA", "recB", "recC"]


def test_only_unknown_or_borrowed_records_prefetch_parents(monkeypatch):
    calls = _respond(monkeypatch, 200, [])
    scored = rec(["Project"], ["recParent00000001"], rid="recChild0000000001")
    scored["fields"][t.F_ACTIVITY_STATUS] = "Active"
    unknown = rec(["Project"], ["recParent00000002"], rid="recChild0000000002")
    unknown["fields"][t.F_ACTIVITY_STATUS] = "Unknown"
    fresh = rec(["Project"], ["recParent00000003"], rid="recChild0000000003")
    borrowed = rec(["Project"], ["recParent00000004"], rid="recChild0000000004")
    borrowed["fields"][t.F_ACTIVITY_STATUS] = "Likely Active"
    borrowed["fields"][t.F_INTERNAL_TAGS] = [t.TAG_PARENT_SCORE]
    t.prefetch_parents([scored, unknown, fresh, borrowed])
    asked = calls[0]["filterByFormula"]
    assert "recParent00000001" not in asked
    assert all(p in asked for p in ("recParent00000002", "recParent00000003", "recParent00000004"))



# ── Round 3 ───────────────────────────────────────────────────────────────────

def test_the_static_sweep_leaves_curator_corrections_alone(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    corrected = _na_rec("recA", status="N/A")
    corrected["fields"][t.F_FALSE_INACTIVE] = True
    assert t.static_na_updates([corrected]) == []


def test_the_static_sweep_formula_skips_corrections_and_matches_whole_type_names(monkeypatch):
    asked = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (asked.append(params) or ([], True)))
    t.fetch_static_na_candidates()
    formula = asked[0]["filterByFormula"]
    assert "NOT({False inactive})" in formula
    # Whole option names, so "document" does not match inside another name.
    assert '", document,"' in formula and '{Type} & "" != ""' in formula


def test_exclusion_follows_the_finished_work_rule(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "get_format_names", lambda: {"recBooks": "books"})
    calls = []
    real = t.is_na_candidate
    monkeypatch.setattr(t, "is_na_candidate", lambda r: calls.append(r) or real(r))
    book = _na_rec("recB", types=("Project",))
    book["fields"][t.F_FORMATS] = ["recBooks"]
    book["fields"][t.F_CATEGORIES] = ["recCat"]
    assert t.exclusion_reason(book) is None          # Project is ongoing
    book["fields"][t.F_TYPE] = []
    assert t.exclusion_reason(book) == "books"
    assert calls


def test_a_deferred_page_names_its_borrowed_source(monkeypatch, tmp_path):
    monkeypatch.setattr(t, "ADJUDICATION_DIR", str(tmp_path))
    monkeypatch.setattr(t, "ADJUDICATION_QUEUE", str(tmp_path / "queue.jsonl"))
    monkeypatch.setattr(t, "at_patch", lambda table, recs: None)
    r = rec(["Project"], ["recP"])
    r["fields"].update({t.F_LIVELINESS: 80, t.F_ACTIVITY_STATUS: "Active",
                        t.F_BREAKDOWN: "Nothing on this listing could be dated, %s, Code for X, which scores 80\nTotal: 80 out of 100 - Active" % t.PARENT_SENTENCE})
    t.defer_record(r, {"retry_parent": True, "adjudication": {"text": "p"}}, "2026-11-10", False)
    import json
    [row] = [json.loads(l) for l in open(tmp_path / "queue.jsonl")]
    assert row["borrowed_from"] == "Code for X"



# ── Round 4 ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("other", ["Platform", "Product", "Working groups", "Method",
                                   "Something added later"])
def test_a_document_beside_any_other_type_is_not_finished(monkeypatch, other):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    assert not t.is_na_candidate(rec(["Document", other]))
    assert t.is_na_candidate(rec(["Document"]))


def test_the_packages_n_a_gives_way_to_this_base_s_types(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    line = ("This listing is a finished piece of work rather than something that runs, so "
            "it is recorded as not applicable instead of being scored on how recently "
            "anything happened")
    scored = dict(UNKNOWN, score=55, activity_status="Likely Active", status="N/A",
                  breakdown="Strongest signal: x (55)\n" + line + "\nTotal: 55 out of 100 - Likely Active")
    out = t.apply_finished_rule(rec(["Document", "Platform"]), scored)
    assert out["status"] is None and line not in out["breakdown"]
    assert t.apply_finished_rule(rec(["Document"]), scored) is scored


@pytest.mark.parametrize("status", [403, 404, 422])
def test_an_unreadable_parent_fails_the_run(monkeypatch, status, capsys):
    _respond(monkeypatch, status)
    monkeypatch.setattr(t, "PARENT_CONFIG_FAULT", False)
    t.settle_unknown(_borrowed("2026-11-08"), UNKNOWN, not_applicable=True, today=TODAY)
    assert "::error::" in capsys.readouterr().out
    assert t.run_failed(crashed=[], rate_limited=False, failed=[], updates=[1])


def test_a_clean_run_does_not_fail(monkeypatch):
    monkeypatch.setattr(t, "PARENT_CONFIG_FAULT", False)
    assert not t.run_failed(crashed=[], rate_limited=False, failed=[], updates=[1])


def test_an_own_score_is_lendable_even_when_the_tag_removal_failed(monkeypatch):
    monkeypatch.setattr(t, "_parent_cache", {})
    r = {"id": "recP", "fields": {t.F_NAME: "Org", t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE]}}
    fields = {t.F_LIVELINESS: 85, t.F_ACTIVITY_STATUS: "Active",
              t.F_BREAKDOWN: "Total: 85 out of 100 - Active", t.F_LAST_CHECK: "2026-11-10"}
    t.cache_after_write(r, fields, {"borrowed": False}, [], tags_written=False, no_write=False)
    assert not t.borrowed_before(t._parent_cache["recP"])
    # A borrowed result whose tag did not land keeps what Airtable holds.
    t.cache_after_write(r, fields, {"borrowed": True}, [t.TAG_PARENT_SCORE],
                        tags_written=False, no_write=False)
    assert t._parent_cache["recP"]["fields"][t.F_INTERNAL_TAGS] == [t.TAG_PARENT_SCORE]


def test_parents_in_a_batch_are_scored_before_their_children():
    child = rec(["Project"], ["recP"], rid="recC")
    other = rec(["Project"], [], rid="recO")
    parent_rec = rec(["Organization"], [], rid="recP")
    ordered = t.order_parents_first([child, other, parent_rec])
    assert [r["id"] for r in ordered] == ["recP", "recC", "recO"]


def test_the_static_sweep_reads_only_the_fields_it_uses(monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (asked.append(params) or ([], False)))
    t.fetch_static_na_candidates()
    assert set(asked[0]["fields[]"]) == {t.F_LIVELINESS, t.F_ACTIVITY_STATUS, t.F_STATUS,
                                         t.F_FALSE_INACTIVE, t.F_TYPE, t.F_FORMATS}
    assert "::warning::" in capsys.readouterr().out



# ── Round 5 ───────────────────────────────────────────────────────────────────

def test_an_overruled_n_a_takes_the_score_s_status_and_cleans_the_reading(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    line = "This listing is a finished piece of work rather than something that runs"
    scored = dict(UNKNOWN, score=85, activity_status="Active", status="N/A",
                  breakdown="Strongest (85)\n" + line + "\nTotal: 85 out of 100 - Active",
                  adjudication={"status": "N/A", "closed_status": "Inactive",
                                "reasons": ["Strongest (85)", line]})
    out = t.apply_finished_rule(rec(["Document", "Platform"]), scored)
    assert out["status"] == "Active"
    assert out["adjudication"]["status"] == "Active"
    assert out["adjudication"]["reasons"] == ["Strongest (85)"]
    # Inactive needs the package's evidence check, which this cannot redo.
    low = dict(scored, score=10, activity_status="Inactive")
    assert t.apply_finished_rule(rec(["Document", "Platform"]), low)["status"] is None


def test_deferrals_never_fail_the_run(monkeypatch):
    monkeypatch.setattr(t, "PARENT_CONFIG_FAULT", False)
    assert not t.run_failed([], False, failed=[1, 2], updates=[1], deferred=[1, 2])
    assert t.run_failed([], False, failed=[1, 2, 3, 4], updates=[1], deferred=[1, 2])
    assert not t.run_failed([], False, failed=[], updates=[], deferred=[1] * 50)



# ── Round 6 ───────────────────────────────────────────────────────────────────

def test_a_resource_only_listing_is_scored_like_anything_else(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    r = rec(["Resource"])
    r["fields"][t.F_CATEGORIES] = ["recCat"]
    assert t.exclusion_reason(r) is None
    out = settle(rec(["Resource"]), parents={})
    assert out["activity_status"] == "Unknown"


def test_the_static_sweep_formula_lists_only_document(monkeypatch):
    asked = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (asked.append(params) or ([], True)))
    t.fetch_static_na_candidates()
    assert "resource" not in asked[0]["filterByFormula"]


def test_a_refused_prefetch_chunk_is_not_a_configuration_fault(monkeypatch):
    _respond(monkeypatch, 422)
    monkeypatch.setattr(t, "PARENT_CONFIG_FAULT", False)
    t.prefetch_parents([rec(["Project"], ["recParent00000001"])])
    assert t.PARENT_CONFIG_FAULT is False


def test_a_named_run_does_not_write_status_for_not_applicable():
    # The package marks a document N/A in Status; settled here, Status is left alone.
    finished = dict(UNKNOWN, status="N/A", breakdown=UNKNOWN["breakdown"] +
                    "\nThis listing is a finished piece of work rather than something that runs")
    out = settle(rec(["Document"]), finished)
    assert out["activity_status"] == t.AS_NOT_APPLICABLE
    assert t.F_STATUS not in t.result_fields(out, "2026-11-10")



# ── Round 7 ───────────────────────────────────────────────────────────────────

def test_the_static_sweep_also_fetches_typeless_books(monkeypatch):
    asked = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (asked.append(params) or ([], True)))
    t.fetch_static_na_candidates()
    formula = asked[0]["filterByFormula"]
    assert '{Type} & "" = ""' in formula and '", books,"' in formula and "{Formats}" in formula


def test_a_typeless_book_is_settled_by_the_static_sweep(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {"recBooks": "books"})
    book = _na_rec("recB", types=())
    book["fields"][t.F_FORMATS] = ["recBooks"]
    [u] = t.static_na_updates([book])
    assert u["fields"] == {t.F_ACTIVITY_STATUS: t.AS_NOT_APPLICABLE, t.F_STATUS: "N/A"}


def _held_from(name):
    r = rec(["Project"], ["recParentAAAAAAA1", "recParentBBBBBBB2"])
    r["fields"][t.F_INTERNAL_TAGS] = [t.TAG_PARENT_SCORE]
    r["fields"][t.F_BREAKDOWN] = ("Nothing on this listing could be dated, %s, %s, which scores 80"
                                  % (t.PARENT_SENTENCE, name))
    return r


def test_a_lender_that_stopped_lending_settles_even_if_another_parent_failed():
    def get(pid):
        if pid == "recParentAAAAAAA1":
            return parent("Old Lender", 30, "Possibly Inactive")    # read fine, no longer lends
        raise t.requests.ConnectionError("busy")
    out = t.settle_unknown(_held_from("Old Lender"), UNKNOWN, get, not_applicable=True, today=TODAY)
    assert not out.get("retry_parent")


def test_an_unreadable_parent_that_could_be_the_lender_still_defers():
    def get(pid):
        if pid == "recParentAAAAAAA1":
            return parent("Someone Else", 30, "Possibly Inactive")
        raise t.requests.ConnectionError("busy")
    out = t.settle_unknown(_held_from("Old Lender"), UNKNOWN, get, not_applicable=True, today=TODAY)
    assert out["retry_parent"] is True


def test_parents_come_before_children_at_every_level():
    grandchild = rec(["Project"], ["recC"], rid="recG")
    child = rec(["Project"], ["recP"], rid="recC")
    top = rec(["Organization"], [], rid="recP")
    ordered = t.order_parents_first([grandchild, child, top])
    assert [r["id"] for r in ordered] == ["recP", "recC", "recG"]


def test_a_parent_cycle_keeps_the_input_order():
    a = rec(["Project"], ["recB"], rid="recA")
    b = rec(["Project"], ["recA"], rid="recB")
    ordered = t.order_parents_first([a, b])
    assert sorted(r["id"] for r in ordered) == ["recA", "recB"] and len(ordered) == 2



# ── Round 8 ───────────────────────────────────────────────────────────────────

def test_the_static_sweep_leaves_other_n_a_rows_alone(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    curator_call = _na_rec("recA", types=("Organization",), status="N/A")
    finished = _na_rec("recB", types=("Document",), status="N/A")
    by = {u["id"]: u["fields"] for u in t.static_na_updates([curator_call, finished])}
    assert set(by) == {"recB"}


def test_a_page_that_says_it_closed_keeps_inactive(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    from liveliness.core import closure_sentence
    closed_line = closure_sentence(t.CLOSURE_SOURCE_WORDING, "this project has ended")
    low = dict(UNKNOWN, score=10, activity_status="Inactive", status="N/A",
               breakdown=closed_line + "\nThis listing is a finished piece of work rather than something that runs")
    assert t.apply_finished_rule(rec(["Document", "Project"]), low)["status"] == "Inactive"


def test_a_no_write_run_queues_nothing_as_written():
    fields = {t.F_LIVELINESS: 40, t.F_ACTIVITY_STATUS: "Possibly Inactive", t.F_BREAKDOWN: "b"}
    assert t.queued_entry({"text": "p"}, fields, no_write=True)["written"] is None
    assert t.queued_entry({"text": "p"}, fields, no_write=False)["written"]["score"] == 40



# ── Round 10 ──────────────────────────────────────────────────────────────────

AMBIGUOUS = {"", "skip-decade"}


def test_ambiguous_tag_names_come_from_the_field_options(monkeypatch):
    monkeypatch.setattr(t, "_ambiguous_tags", None)
    monkeypatch.setattr(t, "_base_schema", lambda: {"tables": [{"fields": [{
        "id": t.F_INTERNAL_TAGS, "options": {"choices": [
            {"name": "fetched"}, {"name": ""}, {"name": "skip-decade"}, {"name": "skip-decade"}]}}]}]})
    assert t.ambiguous_tag_names() == {"", "skip-decade"}


def test_a_tag_list_with_an_ambiguous_name_is_not_written(monkeypatch, capsys):
    monkeypatch.setattr(t, "_ambiguous_tags", AMBIGUOUS)
    monkeypatch.setattr(t, "_at_once", lambda *a, **k: pytest.fail("wrote an ambiguous tag list"))
    assert t.write_tags("recX", ["skip-decade", t.TAG_PARENT_SCORE]) is False
    assert t.write_tags("recY", ["", t.TAG_PARENT_SCORE]) is False
    out = capsys.readouterr().out
    assert "::warning::" in out and "recX" in out and "recY" in out


def test_an_unreadable_schema_writes_no_tag_lists(monkeypatch):
    monkeypatch.setattr(t, "_ambiguous_tags", None)

    def down():
        raise t.requests.ConnectionError("down")
    monkeypatch.setattr(t, "_base_schema", down)
    assert t.tags_writable(["fetched"], "recX") is False


def test_not_applicable_drops_the_package_s_score_lines():
    scored = dict(UNKNOWN, score=85, activity_status="Active", status="N/A",
                  breakdown="Strongest signal: GitHub push, 8 months ago (70)\n"
                            "Website is responding (+15)\n"
                            "This listing is a finished piece of work rather than something that runs\n"
                            "Total: 85 out of 100 - Active")
    out = settle(rec(["Document"]), scored)
    assert "Total:" not in out["breakdown"] and "(+15)" not in out["breakdown"]
    assert "(70)" not in out["breakdown"]
    assert "finished piece of work" in out["breakdown"]


def test_a_named_run_of_only_waiting_flags_is_not_an_error(monkeypatch):
    flagged = {"id": "recA", "fields": {t.F_ACTIVITY_STATUS: "Scored wrong"}}
    monkeypatch.setattr(t, "fetch_by_ids", lambda ids: [flagged])
    records, all_flagged = t.named_records(["recA"])
    assert records == [] and all_flagged is True
    monkeypatch.setattr(t, "fetch_by_ids", lambda ids: [])
    assert t.named_records(["recB"]) == ([], False)


def test_a_listing_redirected_to_its_shutdown_notice_borrows_nothing():
    notice = dict(UNKNOWN, notice_url="https://x.org/news/widget-sunset/")
    out = settle(rec(["Project"], ["recParent00000001"]), notice)
    assert out is notice
