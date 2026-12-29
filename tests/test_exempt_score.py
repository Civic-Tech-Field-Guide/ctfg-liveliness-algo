import os
import pytest
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import timeliness_check as t  # noqa: E402


def _run(monkeypatch, score, status=None):
    rec = {"id": "rec1", "fields": {t.F_NAME: "X", t.F_STATUS: status, t.F_LIVELINESS: score}}
    sent = []
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: ([rec], True))
    monkeypatch.setattr(t, "at_patch", lambda table, recs: sent.extend(recs))
    restored = t.restore_scored_wrong()
    return sent[0]["fields"], restored[0]


def test_a_flag_marks_the_project_alive_whatever_score_or_status_say(monkeypatch):
    # The scorer writes Status = Inactive below 20 itself, so Status is not
    # the curator's verdict and must not be copied back.
    for score in (12, 55, 85, None):
        for status in ("Inactive", "Active", "N/A", None):
            fields, row = _run(monkeypatch, score, status=status)
            assert fields[t.F_ACTIVITY_STATUS] == fields[t.F_STATUS] == "Active"
            assert fields[t.F_LIVELINESS] == 100
            assert fields[t.F_FALSE_INACTIVE] is True
            assert row == ("X", score)


def test_a_waiting_flag_is_not_scored_over():
    for v in ("Scored wrong", "Model scored wrong"):
        rec = {"id": "r", "fields": {t.F_ACTIVITY_STATUS: v}}
        assert t.exclusion_reason(rec) == "flagged scored wrong"
    assert "NOT(%s)" % t.scored_wrong_formula() in t._eligibility_clauses()


def test_the_na_sweep_leaves_curator_rulings_alone(monkeypatch):
    asked = []
    monkeypatch.setattr(t, "at_get", lambda table, params=None: asked.append(params) or {"records": []})
    t.fetch_na_candidates()
    assert "False inactive" in asked[0]["filterByFormula"]


def test_both_names_of_the_flag_are_read(monkeypatch):
    asked = []
    monkeypatch.setattr(t, "at_get_all",
                        lambda table, params=None: asked.append(params) or ([], True))
    t.restore_scored_wrong()
    formula = asked[0]["filterByFormula"]
    assert formula == t.scored_wrong_formula()
    # The formula's RIGHT() length has to be the suffix's, or nothing matches.
    assert 'RIGHT(LOWER(TRIM({Activity status} & "")), 12) = "scored wrong"' in formula


def test_the_flag_rule_takes_both_option_names():
    assert t.is_scored_wrong("Scored wrong")
    assert t.is_scored_wrong("Model scored wrong")
    assert not t.is_scored_wrong("Active")
    assert not t.is_scored_wrong(None)


def test_one_refused_batch_does_not_stop_the_restore(monkeypatch):
    recs = [{"id": "rec%02d" % i, "fields": {t.F_NAME: "N%d" % i}} for i in range(25)]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    bad = {"rec%02d" % i for i in range(10, 20)}

    def patch(table, batch):
        if any(u["id"] in bad for u in batch):
            raise _refusal(422)
    monkeypatch.setattr(t, "at_patch", patch)
    restored = t.restore_scored_wrong()
    assert [r[0] for r in restored] == ["N%d" % i for i in list(range(10)) + list(range(20, 25))]


def test_a_refused_batch_is_retried_one_record_at_a_time(monkeypatch):
    recs = [{"id": "rec%02d" % i, "fields": {t.F_NAME: "N%d" % i}} for i in range(10)]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))

    def patch(table, batch):
        if any(u["id"] == "rec03" for u in batch):
            raise _refusal(422)
    monkeypatch.setattr(t, "at_patch", patch)
    restored = t.restore_scored_wrong()
    assert [r[0] for r in restored] == ["N%d" % i for i in range(10) if i != 3]


def test_a_named_run_does_not_score_over_a_waiting_flag():
    flagged = {"id": "recA", "fields": {t.F_ACTIVITY_STATUS: "Scored wrong"}}
    plain = {"id": "recB", "fields": {t.F_ACTIVITY_STATUS: "Unknown"}}
    assert t.drop_waiting_flags([flagged, plain]) == [plain]


def _refusal(code):
    r = t.requests.Response()
    r.status_code = code
    return t.requests.HTTPError(str(code), response=r)


def test_a_busy_airtable_does_not_get_ten_single_retries(monkeypatch):
    recs = [{"id": "rec%02d" % i, "fields": {t.F_NAME: "N%d" % i}} for i in range(10)]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    calls = []

    def patch(table, batch):
        calls.append(batch)
        raise _refusal(429)
    monkeypatch.setattr(t, "at_patch", patch)
    assert t.restore_scored_wrong() == []
    assert len(calls) == 1


def test_a_dropped_connection_does_not_get_single_retries(monkeypatch):
    recs = [{"id": "rec%02d" % i, "fields": {t.F_NAME: "N%d" % i}} for i in range(10)]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    calls = []

    def patch(table, batch):
        calls.append(batch)
        raise t.requests.ConnectionError("gone")
    monkeypatch.setattr(t, "at_patch", patch)
    assert t.restore_scored_wrong() == []
    assert len(calls) == 1


def test_the_record_alarm_is_not_an_ordinary_exception():
    # The scoring package catches Exception in places; the per-record alarm
    # has to pass through those to reach main().
    assert not issubclass(t.RecordTimeout, Exception)


def test_a_failed_sweep_does_not_stop_the_run(monkeypatch, capsys):
    def down(*a, **k):
        raise t.requests.ConnectionError("down")
    monkeypatch.setattr(t, "at_get_all", down)
    monkeypatch.setattr(t, "at_get", down)
    t.sweep_static_na()
    t.sweep_books_na()
    assert capsys.readouterr().out.count("::warning::") == 2


def test_a_refused_sweep_batch_does_not_stop_the_rest(monkeypatch):
    recs = [{"id": "rec%02d" % i, "fields": {t.F_STATUS: "N/A", t.F_TYPE: ["Document"]}} for i in range(15)]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    sent = []

    def patch(table, batch):
        if batch[0]["id"] == "rec00":
            raise _refusal(422)
        sent.extend(u["id"] for u in batch)
    monkeypatch.setattr(t, "at_patch", patch)
    t.sweep_static_na()
    # The refused batch is retried singly; only the record it was about stays out.
    assert sent == ["rec%02d" % i for i in range(1, 15)]


# ── Round 2 ───────────────────────────────────────────────────────────────────

def test_a_sweep_batch_refused_for_one_record_writes_the_other_nine(monkeypatch):
    recs = [{"id": "rec%02d" % i, "fields": {t.F_STATUS: "N/A", t.F_TYPE: ["Document"]}} for i in range(10)]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    sent = []

    def patch(table, batch):
        if any(u["id"] == "rec04" for u in batch):
            raise _refusal(422)
        sent.extend(u["id"] for u in batch)
    monkeypatch.setattr(t, "at_patch", patch)
    t.sweep_static_na()
    assert sent == ["rec%02d" % i for i in range(10) if i != 4]


@pytest.mark.parametrize("code", [401, 403, 429, 503])
def test_no_single_retries_when_the_refusal_is_not_about_one_record(monkeypatch, code):
    calls = []

    def patch(table, batch):
        calls.append(batch)
        raise _refusal(code)
    monkeypatch.setattr(t, "at_patch", patch)
    failed = t._patch_in_batches([{"id": "rec%02d" % i, "fields": {}} for i in range(10)], "test")
    assert len(calls) == 1 and len(failed) == 10


def test_a_refused_score_write_costs_only_that_record(monkeypatch, capsys):
    def patch(table, batch):
        raise _refusal(422)
    monkeypatch.setattr(t, "at_patch", patch)
    assert t.write_scored("recX", {t.F_LIVELINESS: 40}) is False
    assert "recX" in capsys.readouterr().out


def test_a_deferred_record_still_queues_its_own_page(monkeypatch, tmp_path):
    monkeypatch.setattr(t, "ADJUDICATION_DIR", str(tmp_path))
    monkeypatch.setattr(t, "ADJUDICATION_QUEUE", str(tmp_path / "queue.jsonl"))
    sent = []
    monkeypatch.setattr(t, "at_patch", lambda table, recs: sent.extend(recs))
    rec = {"id": "recX", "fields": {t.F_LIVELINESS: 80, t.F_ACTIVITY_STATUS: "Active",
                                    t.F_BREAKDOWN: "borrowed"}}
    result = {"retry_parent": True, "adjudication": {"text": "page"}}
    assert t.defer_record(rec, result, "2026-11-10", no_write=False) == (True, True)
    assert sent == [{"id": "recX", "fields": {t.F_LAST_CHECK: "2026-11-10"}}]
    import json
    [row] = [json.loads(l) for l in open(tmp_path / "queue.jsonl")]
    assert row["text"] == "page" and row["score"] == 80 and row["activity_status"] == "Active"
    assert row["written"] == {"score": 80, "activity_status": "Active", "breakdown": "borrowed"}


def test_a_queued_page_records_what_its_run_wrote():
    fields = {t.F_LIVELINESS: 40, t.F_ACTIVITY_STATUS: "Possibly Inactive", t.F_BREAKDOWN: "b"}
    assert t.written_values(fields) == {"score": 40, "activity_status": "Possibly Inactive",
                                        "breakdown": "b"}



def test_the_restore_removes_the_borrowed_score_tag(monkeypatch):
    recs = [{"id": "recA", "fields": {t.F_NAME: "A",
                                      t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE, "fetched"]}},
            {"id": "recB", "fields": {t.F_NAME: "B"}}]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    batches = []
    monkeypatch.setattr(t, "at_patch", lambda table, batch: batches.append(batch))
    monkeypatch.setattr(t, "write_tags", lambda rid, tags: pytest.fail("a PATCH per record"))
    t.restore_scored_wrong()
    # The tag goes in the same batched update as the restore itself.
    [batch] = batches
    by = {u["id"]: u["fields"] for u in batch}
    assert by["recA"][t.F_INTERNAL_TAGS] == ["fetched"]
    assert t.F_INTERNAL_TAGS not in by["recB"]



# ── Round 9 ───────────────────────────────────────────────────────────────────

def test_a_failed_stamp_is_a_failure_not_a_deferral(monkeypatch, tmp_path):
    monkeypatch.setattr(t, "ADJUDICATION_DIR", str(tmp_path))
    monkeypatch.setattr(t, "ADJUDICATION_QUEUE", str(tmp_path / "queue.jsonl"))

    def refuse(table, recs):
        raise _refusal(422)
    monkeypatch.setattr(t, "at_patch", refuse)
    rec = {"id": "recX", "fields": {}}
    stamped, _ = t.defer_record(rec, {"retry_parent": True}, "2026-11-10", no_write=False)
    assert stamped is False


@pytest.mark.parametrize("code", [404])
def test_a_404_batch_is_not_retried_record_by_record(monkeypatch, code):
    calls = []

    def patch(table, batch):
        calls.append(batch)
        raise _refusal(code)
    monkeypatch.setattr(t, "at_patch", patch)
    failed = t._patch_in_batches([{"id": "rec%02d" % i, "fields": {}} for i in range(10)], "test")
    assert len(calls) == 1 and len(failed) == 10


def test_closure_sentence_is_not_imported_unused():
    import inspect
    assert "closure_sentence" not in inspect.getsource(t)



def test_the_restore_leaves_an_ambiguous_tag_list_alone(monkeypatch):
    monkeypatch.setattr(t, "_ambiguous_tags", {"", "skip-decade"})
    recs = [{"id": "recA", "fields": {t.F_NAME: "A",
                                      t.F_INTERNAL_TAGS: [t.TAG_PARENT_SCORE, "skip-decade"]}}]
    monkeypatch.setattr(t, "at_get_all", lambda table, params=None: (recs, True))
    batches = []
    monkeypatch.setattr(t, "at_patch", lambda table, batch: batches.append(batch))
    t.restore_scored_wrong()
    assert t.F_INTERNAL_TAGS not in batches[0][0]["fields"]
    assert batches[0][0]["fields"][t.F_ACTIVITY_STATUS] == "Active"
