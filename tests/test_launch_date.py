"""The scorer dates a launch by the listing's Launch date column."""
import timeliness_check as t


def _project(monkeypatch, rec):
    monkeypatch.setattr(t, "fetch_links_for_record", lambda rid: [])
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    monkeypatch.setattr(t, "type_names", lambda rec: [])
    return t.project_from_record(rec)


def test_the_launch_date_column_dates_the_launch(monkeypatch):
    p = _project(monkeypatch, {"id": "recABCDEFGHIJKLMN", "createdTime": "2026-06-20T10:00:00.000Z",
                               "fields": {t.F_NEW_LAUNCH: "x", t.F_LAUNCHED: "2026-04-28T00:00:00.000Z"}})
    assert p.added == "2026-04-28T00:00:00.000Z"


def test_without_the_column_the_submission_date_dates_the_launch(monkeypatch):
    p = _project(monkeypatch, {"id": "recABCDEFGHIJKLMN", "createdTime": "2026-06-20T10:00:00.000Z",
                               "fields": {t.F_NEW_LAUNCH: "x"}})
    assert p.added == "2026-06-20T10:00:00.000Z"


def test_a_launch_date_that_is_not_a_date_falls_back_to_the_submission_date(monkeypatch):
    for bad in ({"error": "#ERROR!"}, "Dec 1, 2026", ""):
        p = _project(monkeypatch, {"id": "recABCDEFGHIJKLMN", "createdTime": "2026-06-20T10:00:00.000Z",
                                   "fields": {t.F_NEW_LAUNCH: "x", t.F_LAUNCHED: bad}})
        assert p.added == "2026-06-20T10:00:00.000Z", bad


def test_a_launch_with_a_requested_date_this_year_is_scored(monkeypatch):
    from datetime import date
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "is_na_candidate", lambda rec: False)
    rec = {"id": "recABCDEFGHIJKLMN", "createdTime": "2026-06-20T10:00:00.000Z",
           "fields": {t.F_NEW_LAUNCH: "x", "fldOymIEO9nuUItWv": "%d-01-15" % date.today().year,
                      t.F_CATEGORIES: ["recCAT"]}}
    assert t.exclusion_reason(rec) is None


def _rec(rid, **fields):
    return {"id": rid, "createdTime": "2026-06-20T10:00:00.000Z",
            "fields": {t.F_CATEGORIES: ["recCAT"], **fields}}


def test_launches_are_fetched_before_the_rest_of_the_queue(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "is_na_candidate", lambda rec: False)
    monkeypatch.setattr(t, "_FIELD_NAME_MAP", {})
    launch = _rec("recLAUNCH0000000", **{t.F_NEW_LAUNCH: "x"})
    older  = _rec("recOLDER00000000")
    def at_get(table, params):
        if "IS_AFTER" in params["filterByFormula"]:
            return {"records": [launch]}
        if "sort[0][field]" in params:
            return {"records": []}
        return {"records": [older, launch]}
    monkeypatch.setattr(t, "at_get", at_get)
    batch = t.fetch_batch()
    assert [r["id"] for r in batch] == ["recLAUNCH0000000", "recOLDER00000000"]


def test_a_launch_still_to_come_is_skipped(monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "is_na_candidate", lambda rec: False)
    ahead = (datetime.now(timezone.utc) + timedelta(days=12)).isoformat()
    assert t.exclusion_reason(_rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_LAUNCHED: ahead})) == "launch still to come"
    assert t.exclusion_reason(_rec("recB", **{t.F_LAUNCHED: ahead})) is None


def _result(score, status, breakdown):
    return {"score": score, "status": status, "activity_status": "x",
            "breakdown": breakdown, "last_activity_date": None}


def test_a_launch_whose_site_is_down_is_written_inactive():
    from datetime import datetime, timezone
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_LAUNCHED: datetime.now(timezone.utc).isoformat()})
    down = "Marked as a launch, but its website no longer answers, which is the better evidence"
    assert t.result_fields(_result(10, "Inactive", down), "2026-12-19", rec)[t.F_STATUS] == "Inactive"


def test_an_active_set_by_the_launch_score_ends_with_it():
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Active",
                          t.F_BREAKDOWN: "Launched in the last 90 days (+95)"})
    assert t.result_fields(_result(60, None, "Added to the directory in the last nine months"),
                           "2026-12-18", rec)[t.F_STATUS] is None
    curator = _rec("recB", **{t.F_STATUS: "Active", t.F_BREAKDOWN: "Blog post (85)"})
    assert t.F_STATUS not in t.result_fields(_result(60, None, "x"), "2026-12-18", curator)


def test_a_borrowed_or_na_result_leaves_a_launch_active_alone():
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Active",
                          t.F_BREAKDOWN: "Launched in the last 90 days (+95)"})
    borrowed = {**_result(60, None, "x"), "borrowed": True}
    assert t.F_STATUS not in t.result_fields(borrowed, "2026-12-18", rec)
    na = {**_result(None, None, "x"), "activity_status": t.AS_NOT_APPLICABLE}
    assert t.F_STATUS not in t.result_fields(na, "2026-12-18", rec)


def test_a_launch_active_ends_even_after_a_blanked_breakdown():
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Active", t.F_BREAKDOWN: "",
                          t.F_LIVELINESS: 100, t.F_LAUNCHED: _days_ago(120)})
    assert t.result_fields(_result(60, None, "x"), "2026-12-18", rec)[t.F_STATUS] is None
    old = _rec("recB", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Active", t.F_BREAKDOWN: "Commit (85)",
                          t.F_LIVELINESS: 100, t.F_LAUNCHED: _days_ago(120)})
    assert t.F_STATUS not in t.result_fields(_result(100, None, "x"), "2026-12-18", old)
    ancient = _rec("recC", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Active", t.F_BREAKDOWN: "",
                              t.F_LIVELINESS: 100, t.F_LAUNCHED: _days_ago(700)})
    assert t.F_STATUS not in t.result_fields(_result(100, None, "x"), "2026-12-18", ancient)


def _days_ago(n):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat()



def test_an_inactive_launch_in_its_window_comes_back_for_rescoring(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "is_na_candidate", lambda rec: False)
    down = "Marked as a launch, but its website no longer answers, which is the better evidence"
    fresh = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Inactive", t.F_LAUNCHED: _days_ago(10),
                            t.F_BREAKDOWN: down})
    assert t.exclusion_reason(fresh) is None
    ruled = _rec("recD", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Inactive", t.F_LAUNCHED: _days_ago(10),
                            t.F_BREAKDOWN: "A reading of the page found it has closed"})
    assert t.exclusion_reason(ruled) == "status"
    expired = _rec("recB", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Inactive", t.F_LAUNCHED: _days_ago(120)})
    assert t.exclusion_reason(expired) == "status"
    plain = _rec("recC", **{t.F_STATUS: "Inactive"})
    assert t.exclusion_reason(plain) == "status"



def test_a_closure_ruling_that_kept_the_site_down_line_stays_inactive(monkeypatch):
    monkeypatch.setattr(t, "get_category_slugs", lambda: {})
    monkeypatch.setattr(t, "is_na_candidate", lambda rec: False)
    b = ("Marked as a launch, but its website no longer answers. A reading of an archived page "
         "found it has finished (\"we wound down\"), so it is not scored")
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Inactive", t.F_LAUNCHED: _days_ago(10),
                          t.F_BREAKDOWN: b})
    assert t.exclusion_reason(rec) == "status"


def test_a_launch_back_from_inactive_below_active_drops_the_inactive():
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Inactive", t.F_LAUNCHED: _days_ago(10)})
    assert t.result_fields(_result(60, None, "x"), "2026-12-19", rec)[t.F_STATUS] is None
    assert t.F_STATUS not in t.result_fields(_result(15, None, "x"), "2026-12-19", rec)



def test_a_borrowed_score_does_not_lift_a_launch_out_of_inactive():
    rec = _rec("recA", **{t.F_NEW_LAUNCH: "x", t.F_STATUS: "Inactive", t.F_LAUNCHED: _days_ago(10)})
    borrowed = {**_result(60, None, "x"), "borrowed": True}
    assert t.F_STATUS not in t.result_fields(borrowed, "2026-12-19", rec)


def test_the_breakdown_markers_match_the_scorers_wording():
    import inspect
    from liveliness import core
    assert t.SITE_DOWN_LAUNCH in inspect.getsource(core.score_project)
    assert "it has finished" in core.closure_sentence(core.CLOSURE_SOURCE_READING, "x")
    assert all("curator reviewed" in v for v in t.CURATOR_BREAKDOWN.values())
