"""apply_adjudications.py leaves a reading alone once the record has moved on. No network."""

import os
import sys

import pytest

os.environ.setdefault("AIRTABLE_PAT", "test-only")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import apply_adjudications as a  # noqa: E402
import timeliness_check as t  # noqa: E402

ROW = {"id": "recXXXXXXXXXXXXXX", "queued": "2026-11-01T03:00:00Z", "closed_score": 10,
       "closed_activity_status": "Inactive", "closed_status": "Inactive",
       "reasons": [], "raw_score": 5, "evidence": "we have closed"}


def test_a_row_queued_before_the_latest_check_is_stale():
    live = {t.F_LAST_CHECK: "2026-11-08", t.F_ACTIVITY_STATUS: "Active"}
    assert a.stale_reason(ROW, live)


def test_a_row_from_the_latest_check_is_current():
    live = {t.F_LAST_CHECK: "2026-11-01", t.F_ACTIVITY_STATUS: "Unknown"}
    assert a.stale_reason(ROW, live) is None


def test_a_record_now_not_applicable_takes_no_reading():
    live = {t.F_LAST_CHECK: "2026-11-01", t.F_ACTIVITY_STATUS: t.AS_NOT_APPLICABLE}
    assert a.stale_reason(ROW, live)


def test_an_accepted_closure_drops_the_borrowed_tag():
    live = {t.F_INTERNAL_TAGS: ["fetched", t.TAG_PARENT_SCORE]}
    fields = a.fields_for(ROW, "accept", live)
    assert fields[t.F_INTERNAL_TAGS] == ["fetched"]


def test_an_accepted_closure_leaves_other_tags_unwritten():
    fields = a.fields_for(ROW, "accept", {t.F_INTERNAL_TAGS: ["fetched"]})
    assert t.F_INTERNAL_TAGS not in fields


def _files(monkeypatch, tmp_path):
    review = tmp_path / "review.jsonl"
    monkeypatch.setattr(a, "REVIEW_FILE", str(review))
    monkeypatch.setattr(a, "COMMITTED_FILE", str(tmp_path / "committed.jsonl"))
    monkeypatch.setattr(a, "SUPERSEDED_FILE", str(tmp_path / "superseded.jsonl"))
    monkeypatch.setattr(a, "VERDICTS_FILE", str(tmp_path / "verdicts.jsonl"))
    monkeypatch.setattr(a, "REJECTED_FILE", str(tmp_path / "rejected.jsonl"), raising=False)
    # Triage checks each reading against the record; by default nothing has moved.
    monkeypatch.setattr(a, "at_get_all", _all_present({}))
    return review


def _all_present(fields_by_id, calls=None):
    """An at_get_all that returns every record the formula names."""
    import re

    def get_all(table, params=None):
        if calls is not None:
            calls.append(params)
        ids = re.findall(r"RECORD_ID\(\)='(rec\w+)'", params["filterByFormula"])
        return [{"id": i, "fields": fields_by_id.get(i, {})} for i in ids
                if fields_by_id.get(i, {}) is not None], True
    return get_all


def test_commit_drops_a_superseded_reading_and_writes_nothing(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept")])
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, **k: {"fields": {
        t.F_LAST_CHECK: "2026-11-08", t.F_ACTIVITY_STATUS: "Active"}})
    sent = []
    monkeypatch.setattr(a, "at_patch", lambda table, recs: sent.append(recs))
    assert a.commit() == 0
    assert sent == []
    assert a.read_jsonl(str(review)) == []
    [gone] = a.read_jsonl(a.SUPERSEDED_FILE)
    assert gone["id"] == "recXXXXXXXXXXXXXX" and gone["queued"] == ROW["queued"]


def test_triage_does_not_bring_back_a_superseded_reading(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="finished", ruled="2026-11-02T00:00:00Z")])
    a.write_jsonl(a.SUPERSEDED_FILE, [{"id": "recXXXXXXXXXXXXXX", "queued": ROW["queued"]}])
    a.triage()
    assert a.read_jsonl(str(review)) == []


def test_triage_takes_a_fresh_reading_of_a_superseded_record(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    fresh = dict(ROW, verdict="finished", queued="2026-11-09T03:00:00Z",
                 ruled="2026-11-10T00:00:00Z")
    a.write_jsonl(a.VERDICTS_FILE, [fresh])
    a.write_jsonl(a.SUPERSEDED_FILE, [{"id": "recXXXXXXXXXXXXXX", "queued": ROW["queued"]}])
    a.triage()
    assert [r["queued"] for r in a.read_jsonl(str(review))] == [fresh["queued"]]


def test_commit_writes_nothing_when_the_record_cannot_be_read(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept")])
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, **k: None)
    sent = []
    monkeypatch.setattr(a, "at_patch", lambda table, recs: sent.append(recs))
    a.commit()
    assert sent == []
    assert a.read_jsonl(str(review))[0]["decision"] == "accept"


def test_n_a_on_a_borrowed_score_clears_the_score_and_the_tag(monkeypatch):
    monkeypatch.setattr(a, "_na_option", False)
    live = {t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE], t.F_LIVELINESS: 85}
    fields = a.fields_for(ROW, "n_a", live)
    assert fields[t.F_STATUS] == "N/A" and fields[t.F_LIVELINESS] is None
    assert fields[t.F_ACTIVITY_STATUS] is None    # the field has no Not Applicable option
    assert fields[t.F_INTERNAL_TAGS] == []


def test_n_a_on_a_borrowed_score_writes_not_applicable_when_the_option_exists(monkeypatch):
    monkeypatch.setattr(a, "_na_option", True)
    live = {t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE], t.F_LIVELINESS: 85}
    assert a.fields_for(ROW, "n_a", live)[t.F_ACTIVITY_STATUS] == t.AS_NOT_APPLICABLE


def test_the_tag_list_is_none_when_nothing_changes():
    assert a._without_parent_tag({t.F_INTERNAL_TAGS: ["fetched"]}) is None
    assert a._without_parent_tag({t.F_INTERNAL_TAGS: ["fetched", t.TAG_PARENT_SCORE]}) == ["fetched"]
    # Borrowed by its breakdown alone, with no tag: no tag write, but the score still goes.
    live = {t.F_LIVELINESS: 85, t.F_BREAKDOWN: "x, %s, Org, which scores 85" % t.PARENT_SENTENCE}
    assert a._without_parent_tag(live) is None
    fields = a.fields_for(ROW, "accept", live)
    assert t.F_INTERNAL_TAGS not in fields


def test_n_a_on_a_measured_score_writes_status_alone():
    assert a.fields_for(ROW, "n_a", {t.F_LIVELINESS: 40}) == {t.F_STATUS: "N/A"}


def test_n_a_knows_a_borrowed_score_by_its_breakdown_too(monkeypatch):
    monkeypatch.setattr(a, "_na_option", False)
    live = {t.F_LIVELINESS: 85, t.F_BREAKDOWN: "x, %s, Org, which scores 85" % t.PARENT_SENTENCE}
    assert a.fields_for(ROW, "n_a", live)[t.F_LIVELINESS] is None


def test_a_graveyard_decision_needs_the_record():
    import pytest
    with pytest.raises(ValueError):
        a.fields_for(ROW, "graveyard")


def test_commit_logs_an_n_a_that_cleared_a_borrowed_score(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="n_a", verdict="finished")])
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, **k: {"fields": {
        t.F_LAST_CHECK: "2026-11-01", t.F_LIVELINESS: 85,
        t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE]}})
    sent = []
    monkeypatch.setattr(a, "at_patch", lambda table, recs: sent.append(recs))
    assert a.commit() == 0
    assert sent and sent[0][0]["fields"][t.F_LIVELINESS] is None


def test_the_review_shows_a_borrowed_score_being_overridden():
    text = a.describe(dict(ROW, score=85, activity_status="Active", borrowed_from="Org"))
    assert "85" in text and "borrowed from Org" in text


def test_commit_logs_the_borrowed_score_it_replaced(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept", verdict="finished", score=85,
                                     activity_status="Active", borrowed_from="Org")])
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, **k: {"fields": {
        t.F_LAST_CHECK: "2026-11-01", t.F_LIVELINESS: 85}})
    monkeypatch.setattr(a, "at_patch", lambda table, recs: None)
    a.commit()
    [log] = a.read_jsonl(a.COMMITTED_FILE)
    assert log["was"] == {"score": 85, "activity_status": "Active", "status": None,
                          "borrowed_from": "Org"}


def test_an_n_a_decision_survives_a_later_check():
    # N/A says the record is not a timeliness question, which no newer page of
    # the site changes, so a re-check does not drop it.
    live = {t.F_LAST_CHECK: "2026-11-08", t.F_ACTIVITY_STATUS: "Active"}
    assert a.stale_reason(dict(ROW, decision="n_a"), live) is None


def test_the_not_applicable_note_does_not_ask_for_an_edit():
    live = {t.F_LAST_CHECK: "2026-11-01", t.F_ACTIVITY_STATUS: t.AS_NOT_APPLICABLE}
    assert "reject" not in a.stale_reason(ROW, live)


def test_a_curator_correction_takes_no_reading():
    live = {t.F_LAST_CHECK: "2026-11-01", t.F_ACTIVITY_STATUS: "Active",
            t.F_FALSE_INACTIVE: True}
    assert a.stale_reason(ROW, live)
    assert a.stale_reason(dict(ROW, decision="n_a"), live)


def test_a_waiting_flag_takes_no_reading():
    live = {t.F_LAST_CHECK: "2026-11-01", t.F_ACTIVITY_STATUS: "Scored wrong"}
    assert a.stale_reason(ROW, live)


def test_commit_carries_on_when_a_read_or_write_fails(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    rows = [dict(ROW, id=rid, decision="accept", verdict="finished") for rid in ("recAAAAAAAAAAAAAA", "recBBBBBBBBBBBBBB", "recCCCCCCCCCCCCCC", "recDDDDDDDDDDDDDD")]
    a.write_jsonl(str(review), rows)

    def get(table, rid, **k):
        if rid == "recBBBBBBBBBBBBBB":
            raise t.requests.ConnectionError("down")
        if rid == "recDDDDDDDDDDDDDD":
            return {"fields": {t.F_LAST_CHECK: "2026-11-08"}}   # moved on
        return {"fields": {t.F_LAST_CHECK: "2026-11-01"}}
    monkeypatch.setattr(a, "at_get_record", get)
    sent = []

    def patch(table, recs):
        if recs[0]["id"] == "recCCCCCCCCCCCCCC":
            raise t.requests.HTTPError("422")
        sent.append(recs[0]["id"])
    monkeypatch.setattr(a, "at_patch", patch)
    assert a.commit() == 0
    assert sent == ["recAAAAAAAAAAAAAA"]
    # Written and superseded rows leave the review file; the failures stay for next time.
    assert sorted(r["id"] for r in a.read_jsonl(str(review))) == ["recBBBBBBBBBBBBBB", "recCCCCCCCCCCCCCC"]
    assert [r["id"] for r in a.read_jsonl(a.SUPERSEDED_FILE)] == ["recDDDDDDDDDDDDDD"]


def test_commit_does_not_write_a_reading_twice(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept")])
    a.write_jsonl(a.COMMITTED_FILE, [{"id": "recXXXXXXXXXXXXXX", "queued": ROW["queued"]}])
    monkeypatch.setattr(a, "at_get_record",
                        lambda table, rid, **k: {"fields": {t.F_LAST_CHECK: "2026-11-01"}})
    sent = []
    monkeypatch.setattr(a, "at_patch", lambda table, recs: sent.append(recs))
    a.commit()
    assert sent == []
    assert a.read_jsonl(str(review)) == []
    assert len(a.read_jsonl(a.COMMITTED_FILE)) == 1


def test_a_committed_reading_records_its_queue_time(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept", verdict="finished")])
    monkeypatch.setattr(a, "at_get_record",
                        lambda table, rid, **k: {"fields": {t.F_LAST_CHECK: "2026-11-01"}})
    monkeypatch.setattr(a, "at_patch", lambda table, recs: None)
    a.commit()
    assert a.read_jsonl(a.COMMITTED_FILE)[0]["queued"] == ROW["queued"]


def _status_text(tmp_path, ledger, superseded, queue):
    return _ledger_status(tmp_path, ledger, superseded, queue, text=True)


def _ledger_status(tmp_path, ledger, superseded, queue, text=False, committed=(), rejected=()):
    import json
    import subprocess
    d = tmp_path / "adj"
    d.mkdir(parents=True)
    for name, rows in (("verdicts.jsonl", ledger), ("superseded.jsonl", superseded),
                       ("queue.jsonl", queue), ("committed.jsonl", committed),
                       ("rejected.jsonl", rejected)):
        (d / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
    # status never calls the model, so a stub stands in for the curator's module.
    stub = tmp_path / "local-llm.mjs"
    stub.write_text("export const preflight = () => {}, complete = () => {}, "
                    "dealer = () => {}, roughTokens = () => 0;\n")
    out = subprocess.run(
        ["node", os.path.join(os.path.dirname(__file__), "..", "adjudicate.mjs"), "status"],
        env=dict(os.environ, ADJUDICATION_DIR=str(d), CTFG_LOCAL_LLM=str(stub)),
        capture_output=True, text=True, check=True)
    import re
    if text:
        return out.stdout
    return int(re.search(r"leaving (\d+) to read", out.stdout).group(1))


def test_a_dropped_reading_lets_only_the_next_page_be_read(tmp_path):
    q1, q2, q3 = "2026-11-01T00:00:00Z", "2026-11-05T00:00:00Z", "2026-11-09T00:00:00Z"
    dropped = [{"id": "recXXXXXXXXXXXXXX", "queued": q1}]
    # The fresh page after the drop is read.
    assert _ledger_status(tmp_path / "a", [{"id": "recXXXXXXXXXXXXXX", "queued": q1, "verdict": "finished"}],
                          dropped, [{"id": "recXXXXXXXXXXXXXX", "queued": q2}]) == 1
    # Once it has its own ruling, later pages follow the normal rule.
    assert _ledger_status(tmp_path / "b",
                          [{"id": "recXXXXXXXXXXXXXX", "queued": q1, "verdict": "finished"},
                           {"id": "recXXXXXXXXXXXXXX", "queued": q2, "verdict": "running"}],
                          dropped, [{"id": "recXXXXXXXXXXXXXX", "queued": q3}]) == 0


# ── Round 2 ───────────────────────────────────────────────────────────────────

def test_a_crash_keeps_every_decision_it_did_not_reach(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    rows = [dict(ROW, id=rid, decision="accept", verdict="finished") for rid in ("recAAAAAAAAAAAAAA", "recBBBBBBBBBBBBBB", "recCCCCCCCCCCCCCC")]
    a.write_jsonl(str(review), rows + [dict(ROW, id="recRRRRRRRRRRRRRR", decision="reject")])

    def get(table, rid, **k):
        if rid == "recBBBBBBBBBBBBBB":
            raise KeyboardInterrupt
        return {"fields": {t.F_LAST_CHECK: "2026-11-01"}}
    monkeypatch.setattr(a, "at_get_record", get)
    monkeypatch.setattr(a, "at_patch", lambda table, recs: None)
    with pytest.raises(KeyboardInterrupt):
        a.commit()
    left = {r["id"]: r["decision"] for r in a.read_jsonl(str(review))}
    assert left == {"recBBBBBBBBBBBBBB": "accept", "recCCCCCCCCCCCCCC": "accept"}


WRITTEN = {"score": 40, "activity_status": "Possibly Inactive", "breakdown": "Total: 40"}


def _live(**extra):
    f = {t.F_LAST_CHECK: "2026-11-09", t.F_LIVELINESS: 40,
         t.F_ACTIVITY_STATUS: "Possibly Inactive", t.F_BREAKDOWN: "Total: 40"}
    f.update(extra)
    return f


def test_a_stamp_without_a_new_verdict_does_not_supersede():
    # A timed-out record or a busy-parent deferral moves Last check only.
    row = dict(ROW, written=WRITTEN)
    assert a.stale_reason(row, _live()) is None


def test_a_real_re_score_supersedes():
    row = dict(ROW, written=WRITTEN)
    assert a.stale_reason(row, _live(**{t.F_LIVELINESS: 70, t.F_ACTIVITY_STATUS: "Active"}))


def test_a_retired_record_takes_no_other_status():
    # A curator set Inactive; an n_a decision would write N/A over it.
    assert a.stale_reason(dict(ROW, decision="n_a"), {t.F_STATUS: "Inactive"})
    # Status N/A and an accept that would write Inactive.
    assert a.stale_reason(dict(ROW, decision="accept"), {t.F_STATUS: "N/A"})
    # The same status is no conflict.
    assert a.stale_reason(dict(ROW, decision="accept", written=WRITTEN),
                          _live(**{t.F_STATUS: "Inactive"})) is None



# ── Round 3 ───────────────────────────────────────────────────────────────────

def test_a_blanked_breakdown_is_not_a_new_verdict():
    # A timeout blanks the breakdown and leaves score and band.
    row = dict(ROW, written=WRITTEN)
    assert a.stale_reason(row, _live(**{t.F_BREAKDOWN: ""})) is None


def test_an_n_a_decision_survives_the_record_becoming_not_applicable():
    live = {t.F_ACTIVITY_STATUS: t.AS_NOT_APPLICABLE, t.F_STATUS: "N/A"}
    assert a.stale_reason(dict(ROW, decision="n_a"), live) is None
    assert a.stale_reason(dict(ROW, decision="accept"), live)


def test_a_rejected_reading_is_not_asked_again(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    ruling = dict(ROW, verdict="finished", ruled="2026-11-02T00:00:00Z")
    a.write_jsonl(a.VERDICTS_FILE, [ruling])
    a.write_jsonl(str(review), [dict(ruling, decision="reject")])
    a.commit()
    assert a.read_jsonl(a.REJECTED_FILE) == [{"id": "recXXXXXXXXXXXXXX", "queued": ROW["queued"]}]
    a.triage()
    assert a.read_jsonl(str(review)) == []



# ── Round 4 ───────────────────────────────────────────────────────────────────

def test_triage_never_shows_a_reading_the_record_has_moved_on_from(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    moved = dict(ROW, id="recMMMMMMMMMMMMMM", verdict="finished", ruled="2026-11-02T00:00:00Z", written=WRITTEN)
    still = dict(ROW, id="recSSSSSSSSSSSSSS", verdict="finished", ruled="2026-11-02T00:00:00Z", written=WRITTEN)
    a.write_jsonl(a.VERDICTS_FILE, [moved, still])
    monkeypatch.setattr(a, "at_get_all", _all_present({
        "recMMMMMMMMMMMMMM": _live(**{t.F_LIVELINESS: 85, t.F_ACTIVITY_STATUS: "Active"}), "recSSSSSSSSSSSSSS": _live()}))
    a.triage()
    assert [r["id"] for r in a.read_jsonl(str(review))] == ["recSSSSSSSSSSSSSS"]
    assert [r["id"] for r in a.read_jsonl(a.SUPERSEDED_FILE)] == ["recMMMMMMMMMMMMMM"]


def test_status_counts_a_reopened_id_as_left_to_read_not_ruled(tmp_path):
    q1, q2 = "2026-11-01T00:00:00Z", "2026-11-05T00:00:00Z"
    out = _status_text(tmp_path, [{"id": "recXXXXXXXXXXXXXX", "queued": q1, "verdict": "finished"},
                                  {"id": "recY", "queued": q1, "verdict": "running"}],
                       [{"id": "recXXXXXXXXXXXXXX", "queued": q1}],
                       [{"id": "recXXXXXXXXXXXXXX", "queued": q2}, {"id": "recY", "queued": q1}])
    assert "Ruled:   1, leaving 1 to read" in out
    assert "0 finished, 1 running" in out



# ── Round 5 ───────────────────────────────────────────────────────────────────

def test_triage_skips_a_committed_page_but_not_a_newer_one(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    newer = dict(ROW, verdict="finished", queued="2026-11-09T03:00:00Z", ruled="2026-11-10T00:00:00Z")
    a.write_jsonl(a.VERDICTS_FILE, [newer])
    a.write_jsonl(a.COMMITTED_FILE, [{"id": "recXXXXXXXXXXXXXX", "queued": ROW["queued"]}])
    a.triage()
    assert [r["queued"] for r in a.read_jsonl(str(review))] == [newer["queued"]]
    # A committed row from before queue times were logged still holds the id.
    a.write_jsonl(str(review), [])
    a.write_jsonl(a.COMMITTED_FILE, [{"id": "recXXXXXXXXXXXXXX"}])
    a.triage()
    assert a.read_jsonl(str(review)) == []


def test_triage_reads_live_records_in_batches(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    rulings = [dict(ROW, id="rec%014d" % i, verdict="finished", ruled="2026-11-02T00:00:00Z")
               for i in range(60)]
    a.write_jsonl(a.VERDICTS_FILE, rulings)
    calls = []
    monkeypatch.setattr(a, "at_get_all", _all_present({}, calls))
    monkeypatch.setattr(a, "at_get_record", lambda *x, **k: pytest.fail("one GET per row"))
    a.triage()
    assert len(calls) == 2
    assert len(a.read_jsonl(str(review))) == 60


def test_triage_supersedes_a_record_that_no_longer_exists(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="finished", ruled="2026-11-02T00:00:00Z")])
    monkeypatch.setattr(a, "at_get_all", _all_present({"recXXXXXXXXXXXXXX": None}))
    a.triage()
    assert a.read_jsonl(str(review)) == []
    assert a.read_jsonl(a.SUPERSEDED_FILE)[0]["reason"] == "the record no longer exists"


def test_commit_supersedes_a_record_that_no_longer_exists(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept", verdict="finished")])
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, gone=None, **k: gone)
    monkeypatch.setattr(a, "at_get", lambda table, params: {"records": []})
    monkeypatch.setattr(a, "_table_ok", None, raising=False)
    sent = []
    monkeypatch.setattr(a, "at_patch", lambda table, recs: sent.append(recs))
    a.commit()
    assert sent == []
    assert a.read_jsonl(str(review)) == []
    assert a.read_jsonl(a.SUPERSEDED_FILE)[0]["reason"] == "the record no longer exists"



# ── Round 6 ───────────────────────────────────────────────────────────────────

def test_a_404_with_the_table_unreadable_stops_the_commit_and_keeps_every_row(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    rows = [dict(ROW, id=rid, decision="accept", verdict="finished") for rid in ("recAAAAAAAAAAAAAA", "recBBBBBBBBBBBBBB")]
    a.write_jsonl(str(review), rows)
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, gone=None, **k: gone)

    def table_down(table, params):
        raise t.requests.HTTPError("404")
    monkeypatch.setattr(a, "at_get", table_down)
    monkeypatch.setattr(a, "_table_ok", None, raising=False)
    with pytest.raises(SystemExit):
        a.commit()
    assert [r["id"] for r in a.read_jsonl(str(review))] == ["recAAAAAAAAAAAAAA", "recBBBBBBBBBBBBBB"]
    assert a.read_jsonl(a.SUPERSEDED_FILE) == []


def test_a_404_with_the_table_readable_supersedes_only_that_record(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(str(review), [dict(ROW, decision="accept", verdict="finished")])
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, gone=None, **k: gone)
    monkeypatch.setattr(a, "at_get", lambda table, params: {"records": []})
    monkeypatch.setattr(a, "_table_ok", None, raising=False)
    a.commit()
    assert a.read_jsonl(a.SUPERSEDED_FILE)[0]["reason"] == "the record no longer exists"



# ── Round 7 ───────────────────────────────────────────────────────────────────

def test_a_record_that_already_holds_the_decision_is_logged_as_committed(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    row = dict(ROW, decision="accept", verdict="finished")
    a.write_jsonl(str(review), [row])
    already = dict(a.fields_for(row, "accept", {}), **{t.F_LAST_CHECK: "2026-11-09"})
    monkeypatch.setattr(a, "at_get_record", lambda table, rid, **k: {"fields": already})
    sent = []
    monkeypatch.setattr(a, "at_patch", lambda table, recs: sent.append(recs))
    a.commit()
    assert sent == []
    assert [c["id"] for c in a.read_jsonl(a.COMMITTED_FILE)] == ["recXXXXXXXXXXXXXX"]
    assert a.read_jsonl(a.SUPERSEDED_FILE) == []
    assert a.read_jsonl(str(review)) == []


def test_read_live_skips_ids_that_are_not_record_ids(monkeypatch):
    calls = []
    monkeypatch.setattr(a, "at_get_all", _all_present({}, calls))
    out = a.read_live(["recAAAAAAAAAAAAAA", "x') , TRUE(", "recBBBBBBBBBBBBBB"])
    assert "TRUE" not in calls[0]["filterByFormula"]
    assert set(out) == {"recAAAAAAAAAAAAAA", "recBBBBBBBBBBBBBB"}



# ── Round 8 ───────────────────────────────────────────────────────────────────

def test_a_reading_queued_under_no_write_falls_back_to_the_check_date():
    row = dict(ROW, written=None)
    assert a.stale_reason(row, _live(**{t.F_LAST_CHECK: "2026-11-09"}))
    assert a.stale_reason(row, _live(**{t.F_LAST_CHECK: "2026-11-01"})) is None


def test_only_a_legacy_committed_row_covers_the_whole_id(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    newer = dict(ROW, verdict="finished", queued="2026-11-09T03:00:00Z", ruled="2026-11-10T00:00:00Z")
    a.write_jsonl(a.VERDICTS_FILE, [newer])
    # A new-shape row that somehow logged no queue time does not hold the id.
    a.write_jsonl(a.COMMITTED_FILE, [{"id": ROW["id"], "queued": None, "written": {}}])
    a.triage()
    assert [r["queued"] for r in a.read_jsonl(str(review))] == [newer["queued"]]


def test_a_new_commit_never_logs_an_empty_queue_time():
    row = dict(ROW, queued=None, verdict="finished")
    logged = a._committed_row(row, "accept", {}, "2026-11-12T00:00:00Z")
    assert logged["queued"] == "2026-11-12T00:00:00Z"



# ── Round 10 ──────────────────────────────────────────────────────────────────

def test_a_decision_leaves_an_ambiguous_tag_list_alone(monkeypatch):
    monkeypatch.setattr(t, "_ambiguous_tags", {"", "skip-decade"})
    live = {t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE, "skip-decade"]}
    assert t.F_INTERNAL_TAGS not in a.fields_for(ROW, "accept", live)
    assert t.F_INTERNAL_TAGS not in a.fields_for(ROW, "n_a", live)


def test_triage_and_commit_share_the_committed_key(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    # A reading with no queue time: the commit logs its ruling time as the key.
    ruling = dict(ROW, queued=None, verdict="finished", ruled="2026-11-02T00:00:00Z")
    logged = a._committed_row(ruling, "accept", {}, "2026-11-12T00:00:00Z")
    assert (logged["id"], logged["queued"]) == a.reading_key(ruling)
    a.write_jsonl(a.VERDICTS_FILE, [ruling])
    a.write_jsonl(a.COMMITTED_FILE, [logged])
    a.triage()
    assert a.read_jsonl(str(review)) == []



def test_a_shutdown_notice_goes_to_a_person_whatever_the_reading(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    notice = "https://x.org/news/widget-sunset/"
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="running", notice_url=notice,
                                         ruled="2026-11-02T00:00:00Z")])
    a.triage()
    rows = a.read_jsonl(str(review))
    assert [r["notice_url"] for r in rows] == [notice]
    assert "flagged" in a.describe(rows[0]) and notice in a.describe(rows[0])


def test_a_running_reading_without_a_notice_settles(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="running", ruled="2026-11-02T00:00:00Z")])
    a.triage()
    assert a.read_jsonl(str(review)) == []



def test_an_accepted_notice_does_not_quote_a_running_reading():
    row = dict(ROW, verdict="running", evidence="We are continuing this work elsewhere",
               notice_url="https://x.org/news/widget-sunset/", reasons=[],
               raw_score=80, closed_score=10, closed_activity_status="Inactive")
    text = a.rebuild_breakdown(row)
    assert "continuing this work" not in text
    assert "https://x.org/news/widget-sunset/" in text


def test_a_rejected_notice_is_not_asked_again(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    notice = "https://x.org/news/widget-sunset/"
    a.write_jsonl(a.REJECTED_FILE, [{"id": ROW["id"], "queued": "2026-10-01T00:00:00Z",
                                     "notice_url": notice}])
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="running",
                                         notice_url=notice + "?utm_source=redirect",
                                         queued="2026-11-09T03:00:00Z",
                                         ruled="2026-11-10T00:00:00Z")])
    a.triage()
    assert a.read_jsonl(str(review)) == []



def test_a_finished_notice_names_the_notice_and_quotes_the_reading():
    row = dict(ROW, verdict="finished", evidence="Widget has been sunset",
               notice_url="https://x.org/news/widget-sunset/")
    text = a.rebuild_breakdown(row)
    assert "https://x.org/news/widget-sunset/" in text and "Widget has been sunset" in text



def test_a_notice_key_keeps_a_path_parameter_that_names_the_page():
    assert a.notice_key("https://x.org/news;p=101") != a.notice_key("https://x.org/news;p=202")


def test_a_notice_key_keeps_a_query_that_names_the_page():
    assert a.notice_key("https://x.org/?p=101") != a.notice_key("https://x.org/?p=245")
    assert a.notice_key("https://X.org/a/?utm_source=r") == a.notice_key("https://x.org/a")



def test_an_accepted_notice_with_nothing_to_cap_writes_the_cap(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="running", closed_score=None,
                                         closed_status=None, closed_activity_status=None,
                                         notice_url="https://x.org/news/widget-sunset/",
                                         ruled="2026-11-02T00:00:00Z")])
    a.triage()
    row = a.read_jsonl(str(review))[0]
    assert row["closed_score"] == a.CLOSED_CAP and row["closed_status"] == "Inactive"
    assert row["would_write"]["score"] == a.CLOSED_CAP


def test_a_finished_reading_of_a_rejected_notice_still_reaches_a_person(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    notice = "https://www.x.org/news/widget-sunset/"
    a.write_jsonl(a.REJECTED_FILE, [{"id": ROW["id"], "queued": "2026-10-01T00:00:00Z",
                                     "notice_url": notice}])
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="finished",
                                         notice_url="https://x.org/news/widget-sunset/",
                                         queued="2026-11-09T03:00:00Z",
                                         ruled="2026-11-10T00:00:00Z")])
    a.triage()
    assert len(a.read_jsonl(str(review))) == 1
    assert a.notice_key(notice) == a.notice_key("https://x.org/news/widget-sunset/")



def test_a_rejected_homepage_reading_never_silences_a_later_notice(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(a.REJECTED_FILE, [{"id": ROW["id"], "queued": "2026-10-01T00:00:00Z"}])
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="running",
                                         notice_url="https://x.org/news/widget-sunset/",
                                         queued="2026-11-09T03:00:00Z",
                                         ruled="2026-11-10T00:00:00Z")])
    a.triage()
    assert [r["id"] for r in a.read_jsonl(str(review))] == [ROW["id"]]


def test_a_committed_notice_is_not_counted_as_rejected(monkeypatch, tmp_path, capsys):
    _files(monkeypatch, tmp_path)
    ruling = dict(ROW, verdict="running", notice_url="https://x.org/news/widget-sunset/",
                  ruled="2026-11-02T00:00:00Z")
    a.write_jsonl(a.VERDICTS_FILE, [ruling])
    a.append_jsonl(a.COMMITTED_FILE, [{"id": ROW["id"], "queued": ROW["queued"]}])
    a.triage()
    assert "already rejected" not in capsys.readouterr().out


def test_an_accepted_notice_names_its_address_once():
    notice = "https://x.org/news/widget-sunset/"
    reasons = ["The listed address now redirects to %s, which reads as a shutdown notice, "
               "so the scorer counts nothing dated on that page" % notice]
    for verdict in ("finished", "running"):
        row = dict(ROW, verdict=verdict, evidence="Widget has been sunset", notice_url=notice,
                   reasons=reasons, raw_score=80, closed_score=10,
                   closed_activity_status="Inactive")
        assert a.rebuild_breakdown(row).count(notice) == 1, verdict


def test_an_accepted_notice_names_its_address_even_when_a_feed_under_it_is_cited():
    notice = "https://x.org/blog"
    reasons = ["Newest item in https://x.org/blog/feed is from 2026-10-01"]
    for verdict in ("finished", "running"):
        row = dict(ROW, verdict=verdict, evidence="Widget has been sunset", notice_url=notice,
                   reasons=reasons, raw_score=80, closed_score=10,
                   closed_activity_status="Inactive")
        assert "(%s)" % notice in a.rebuild_breakdown(row), verdict


def test_an_accepted_notice_reads_as_a_closure_ruling_not_a_scorer_inactive():
    row = dict(ROW, verdict="running", notice_url="https://x.org/news/widget-sunset/",
               reasons=["Launched recently, but its website no longer answers"],
               raw_score=80, closed_score=10, closed_activity_status="Inactive")
    assert not t._scorer_found_site_down(a.rebuild_breakdown(row))


def test_triage_accounts_for_every_ruling_once(monkeypatch, tmp_path, capsys):
    _files(monkeypatch, tmp_path)
    notice = "https://x.org/news/widget-sunset/"
    done = dict(ROW, id="recDDDDDDDDDDDDDD", verdict="running", notice_url=notice,
                ruled="2026-11-02T00:00:00Z")
    new = dict(ROW, id="recNNNNNNNNNNNNNN", verdict="finished", ruled="2026-11-02T00:00:00Z")
    a.write_jsonl(a.VERDICTS_FILE, [done, new])
    a.append_jsonl(a.COMMITTED_FILE, [{"id": done["id"], "queued": done["queued"]}])
    a.triage()
    out = capsys.readouterr().out
    assert "1 reading(s) already committed, rejected or superseded" in out
    assert out.count("added this run") + out.count("Added this run") == 1


# ── Notices the reading pass cannot settle ────────────────────────────────────

NOTICE = "https://x.org/news/widget-sunset/"


def test_a_listing_ruled_before_its_notice_is_read_again(tmp_path):
    q1, q2 = "2026-11-01T00:00:00Z", "2026-11-05T00:00:00Z"
    rid = "recXXXXXXXXXXXXXX"
    # Ruled with no notice, now queued with one: read again.
    assert _ledger_status(tmp_path / "a", [{"id": rid, "queued": q1, "verdict": "running"}],
                          [], [{"id": rid, "queued": q2, "notice_url": NOTICE}]) == 1
    # Ruled with one notice, now redirecting to another: read again.
    assert _ledger_status(tmp_path / "b",
                          [{"id": rid, "queued": q1, "verdict": "running",
                            "notice_url": "https://x.org/news/gadget-sunset/"}],
                          [], [{"id": rid, "queued": q2, "notice_url": NOTICE}]) == 1
    # The same notice, however its address is written: done.
    assert _ledger_status(tmp_path / "c",
                          [{"id": rid, "queued": q1, "verdict": "running",
                            "notice_url": "https://www.x.org/news/widget-sunset"}],
                          [], [{"id": rid, "queued": q2, "notice_url": NOTICE}]) == 0


def _rule(tmp_path, queue, stub, adj=None):
    import json
    import subprocess
    d = adj or tmp_path / "adj"
    d.mkdir(parents=True, exist_ok=True)
    (d / "queue.jsonl").write_text("".join(json.dumps(r) + "\n" for r in queue))
    llm = tmp_path / "local-llm.mjs"
    llm.write_text(stub)
    out = subprocess.run(
        ["node", os.path.join(os.path.dirname(__file__), "..", "adjudicate.mjs"), "rule"],
        env=dict(os.environ, ADJUDICATION_DIR=str(d), CTFG_LOCAL_LLM=str(llm)),
        capture_output=True, text=True, check=True)
    (tmp_path / "rule.out").write_text(out.stdout)
    path = d / "verdicts.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []


_PREFLIGHT = ("export const preflight = async () => ({model: 'm', context: %d, instances: [1]});\n"
              "export const dealer = () => () => 'm';\n"
              "export const roughTokens = (s) => s.length;\n")


def test_a_notice_too_long_to_read_still_goes_to_a_person(tmp_path):
    queue = [dict(id="recNNNNNNNNNNNNNN", queued="2026-11-09T03:00:00Z", text="x" * 5000,
                  notice_url=NOTICE),
             dict(id="recPPPPPPPPPPPPPP", queued="2026-11-09T03:00:00Z", text="x" * 5000)]
    stub = (_PREFLIGHT % 1000) + "export const complete = async () => { throw new Error('no'); };\n"
    rows = _rule(tmp_path, queue, stub)
    # The notice gets a ruling a person decides; the plain page stays queued.
    assert [r["id"] for r in rows] == ["recNNNNNNNNNNNNNN"]
    assert rows[0]["notice_url"] == NOTICE and rows[0]["unread"] == "too long"
    assert a.needs_a_person(rows[0])


def test_a_notice_whose_reading_fails_still_goes_to_a_person(tmp_path):
    queue = [dict(id="recNNNNNNNNNNNNNN", queued="2026-11-09T03:00:00Z", text="short",
                  notice_url=NOTICE),
             dict(id="recPPPPPPPPPPPPPP", queued="2026-11-09T03:00:00Z", text="short")]
    stub = (_PREFLIGHT % 100000) + "export const complete = async () => { throw new Error('down'); };\n"
    rows = _rule(tmp_path, queue, stub)
    assert [r["id"] for r in rows] == ["recNNNNNNNNNNNNNN"]
    assert rows[0]["unread"] and "down" in rows[0]["reason"]


def test_an_unread_notice_says_nobody_read_it():
    row = dict(ROW, verdict="unclear", unread="too long", notice_url=NOTICE,
               reason="The page was not read: too long for the loaded window")
    text = a.describe(row)
    assert "The reading said" not in text and "no reading" in text


def test_an_unread_notice_is_tried_again_next_run(tmp_path):
    q1, q2 = "2026-11-01T00:00:00Z", "2026-11-05T00:00:00Z"
    rid = "recXXXXXXXXXXXXXX"
    assert _ledger_status(tmp_path / "a", [{"id": rid, "queued": q1, "verdict": "unclear",
                                            "unread": "failed", "notice_url": NOTICE}],
                          [], [{"id": rid, "queued": q2, "notice_url": NOTICE}]) == 1
    # One too long for the window stays too long: it is not sent again.
    assert _ledger_status(tmp_path / "b", [{"id": rid, "queued": q1, "verdict": "unclear",
                                            "unread": "too long", "notice_url": NOTICE}],
                          [], [{"id": rid, "queued": q2, "notice_url": NOTICE}]) == 0


def test_a_second_failure_adds_one_more_unread_row_and_never_buries_a_reading(tmp_path):
    import json
    rid = "recNNNNNNNNNNNNNN"
    q = "2026-11-09T03:00:00Z"
    stub = (_PREFLIGHT % 100000) + "export const complete = async () => { throw new Error('down'); };\n"
    failed = {"id": rid, "queued": q, "verdict": "unclear", "unread": "failed",
              "notice_url": NOTICE}
    read = {"id": rid, "queued": q, "verdict": "finished", "notice_url": NOTICE}
    for name, prior, count in (("once", [failed], 2), ("twice", [failed, failed], 2),
                               ("read", [read], 1)):
        d = tmp_path / name / "adj"
        d.mkdir(parents=True)
        (d / "verdicts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in prior))
        rows = _rule(d.parent, [dict(id=rid, queued=q, text="short", notice_url=NOTICE)], stub,
                     adj=d)
        assert len(rows) == count, name
        assert rows[:len(prior)] == prior, name


def test_a_notice_stops_being_read_after_two_failures_or_a_persons_ruling(tmp_path):
    q1, q2, q3 = "2026-11-01T00:00:00Z", "2026-11-05T00:00:00Z", "2026-11-09T00:00:00Z"
    rid = "recXXXXXXXXXXXXXX"
    failed = lambda q: {"id": rid, "queued": q, "verdict": "unclear", "unread": "failed",
                        "notice_url": NOTICE}
    queue = [{"id": rid, "queued": q3, "notice_url": NOTICE}]
    # One failure: read again.
    assert _ledger_status(tmp_path / "a", [failed(q1)], [], queue) == 1
    # Two failures: the cap.
    assert _ledger_status(tmp_path / "b", [failed(q1), failed(q2)], [], queue) == 0
    # One failure a person has ruled on, either way.
    assert _ledger_status(tmp_path / "c", [failed(q1)], [], queue,
                          rejected=[{"id": rid, "queued": q1, "notice_url": NOTICE}]) == 0
    assert _ledger_status(tmp_path / "d", [failed(q1)], [], queue,
                          committed=[{"id": rid, "queued": q1}]) == 0


def test_an_unread_notice_credits_no_model_and_quotes_nothing(tmp_path):
    queue = [dict(id="recNNNNNNNNNNNNNN", queued="2026-11-09T03:00:00Z", text="short",
                  notice_url=NOTICE)]
    stub = (_PREFLIGHT % 100000) + "export const complete = async () => { throw new Error('down'); };\n"
    row = _rule(tmp_path, queue, stub)[0]
    assert row["model"] is None
    assert "quoted: (nothing quoted)" in a.describe(row)


def test_an_unread_notice_names_why_and_is_counted_apart(tmp_path):
    import subprocess
    queue = [dict(id="recNNNNNNNNNNNNNN", queued="2026-11-09T03:00:00Z", text="short",
                  notice_url=NOTICE)]
    stub = (_PREFLIGHT % 100000) + "export const complete = async () => ({text: 'not json'});\n"
    rows = _rule(tmp_path, queue, stub)
    text = a.describe(rows[0])
    assert "unparseable reply" in text and "could not read" not in text
    out = (tmp_path / "rule.out").read_text()
    assert "0 unclear" in out and "1 shutdown notice(s) not read" in out


def test_a_new_page_of_a_notice_read_before_still_reaches_a_person_unread(tmp_path):
    import json
    rid = "recNNNNNNNNNNNNNN"
    q1, q2 = "2026-11-01T00:00:00Z", "2026-11-09T03:00:00Z"
    d = tmp_path / "adj"
    d.mkdir()
    (d / "verdicts.jsonl").write_text(json.dumps(
        {"id": rid, "queued": q1, "verdict": "running", "notice_url": NOTICE}) + "\n")
    (d / "superseded.jsonl").write_text(json.dumps({"id": rid, "queued": q1}) + "\n")
    stub = (_PREFLIGHT % 100000) + "export const complete = async () => { throw new Error('down'); };\n"
    rows = _rule(tmp_path, [dict(id=rid, queued=q2, text="short", notice_url=NOTICE)], stub, adj=d)
    assert [r["queued"] for r in rows] == [q1, q2] and rows[-1]["unread"] == "failed"


def test_a_capped_notice_is_not_sent_again(tmp_path):
    import json
    rid = "recNNNNNNNNNNNNNN"
    q = "2026-11-09T03:00:00Z"
    d = tmp_path / "adj"
    d.mkdir()
    (d / "verdicts.jsonl").write_text(json.dumps(
        {"id": rid, "queued": q, "verdict": "unclear", "unread": "failed",
         "notice_url": NOTICE}) + "\n")
    stub = (_PREFLIGHT % 100000) + "export const complete = async () => { throw new Error('down'); };\n"
    (d / "verdicts.jsonl").write_text((d / "verdicts.jsonl").read_text() * 2)
    _rule(tmp_path, [dict(id=rid, queued=q, text="short", notice_url=NOTICE)], stub, adj=d)
    out = (tmp_path / "rule.out").read_text()
    # Capped after two failures, so nothing is sent and nothing reported failed.
    assert "Nothing to rule" in out


def test_an_unread_notice_names_its_cause_once():
    row = dict(ROW, verdict="unclear", unread="too long", notice_url=NOTICE,
               reason="The page was not read: too long for the loaded window")
    assert a.describe(row).count("not read") + a.describe(row).count("no reading") == 1


def test_status_counts_unread_notices_apart_from_unclear(tmp_path):
    q = "2026-11-01T00:00:00Z"
    out = _status_text(tmp_path, [{"id": "recXXXXXXXXXXXXXX", "queued": q, "verdict": "unclear",
                                   "unread": "too long", "notice_url": NOTICE}],
                       [], [{"id": "recXXXXXXXXXXXXXX", "queued": q, "notice_url": NOTICE}])
    assert "0 unclear" in out and "1 unread" in out


def test_an_accepted_notice_sentence_reads_whole_when_the_reasons_name_the_address():
    notice = "https://x.org/news/widget-sunset/"
    reasons = ["The listed address now redirects to %s, which reads as a shutdown notice, "
               "so the scorer counts nothing dated on that page" % notice]
    row = dict(ROW, verdict="running", notice_url=notice, reasons=reasons,
               raw_score=80, closed_score=10, closed_activity_status="Inactive")
    assert "redirects to and" not in a.rebuild_breakdown(row)


def test_a_malformed_notice_address_does_not_stop_triage():
    assert a.notice_key("http://[::1/x") == a.notice_key("http://[::1/x")


def test_an_accepted_notice_with_a_score_but_no_status_writes_inactive(monkeypatch, tmp_path):
    review = _files(monkeypatch, tmp_path)
    a.write_jsonl(a.VERDICTS_FILE, [dict(ROW, verdict="running", closed_score=10,
                                         closed_status=None, closed_activity_status="Inactive",
                                         notice_url="https://x.org/news/widget-sunset/",
                                         ruled="2026-11-02T00:00:00Z")])
    a.triage()
    row = a.read_jsonl(str(review))[0]
    assert row["closed_status"] == "Inactive" and row["would_write"]["status"] == "Inactive"
