"""The runner's handling of what liveliness 9d3e447 added: a time budget for the
last resorts and the Status the package holds back. No network."""

import os
import sys
import time

import pytest

os.environ.setdefault("AIRTABLE_PAT", "test-only")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import apply_adjudications as a  # noqa: E402
import timeliness_check as t  # noqa: E402
from liveliness.core import SITEMAP_LABEL, SITEMAP_BUILD_LABEL, WAYBACK_LABEL  # noqa: E402

from test_apply_stale import ROW, _files  # noqa: E402
from test_settle_unknown import UNKNOWN, rec, settle  # noqa: E402

NOTICE = "https://example.org/news/widget-sunset/"


# ── 1. The last resorts get what is left of the record's 120 seconds ──────────

def test_the_scorer_gets_the_time_left_in_the_record_budget(monkeypatch):
    seen = {}
    monkeypatch.setattr(t, "project_from_record", lambda r: "project")
    monkeypatch.setattr(t, "score_project", lambda p, **kw: seen.update(kw) or dict(UNKNOWN))
    monkeypatch.setattr(t, "apply_finished_rule", lambda r, res: res)
    monkeypatch.setattr(t, "settle_unknown", lambda r, res: res)
    t.compute_liveliness(rec(["Project"]), started=time.monotonic() - 75)
    want = t.RECORD_TIME_BUDGET_S - t.PARENT_MARGIN_S - 75
    assert want - 2 <= seen["budget_s"] <= want


def test_a_fresh_record_gives_the_scorer_its_whole_remaining_budget(monkeypatch):
    # The scorer caps its own last resorts at 40 seconds, so a large budget is
    # safe, and a cap here would also cut into the site and repository reads.
    seen = {}
    monkeypatch.setattr(t, "project_from_record", lambda r: "project")
    monkeypatch.setattr(t, "score_project", lambda p, **kw: seen.update(kw) or dict(UNKNOWN))
    monkeypatch.setattr(t, "apply_finished_rule", lambda r, res: res)
    monkeypatch.setattr(t, "settle_unknown", lambda r, res: res)
    t.compute_liveliness(rec(["Project"]), started=time.monotonic())
    want = t.RECORD_TIME_BUDGET_S - t.PARENT_MARGIN_S
    assert want - 2 <= seen["budget_s"] <= want


def test_a_record_with_no_time_left_never_gets_more_than_the_alarm_allows(monkeypatch):
    seen = {}
    monkeypatch.setattr(t, "project_from_record", lambda r: "project")
    monkeypatch.setattr(t, "score_project", lambda p, **kw: seen.update(kw) or dict(UNKNOWN))
    monkeypatch.setattr(t, "apply_finished_rule", lambda r, res: res)
    monkeypatch.setattr(t, "settle_unknown", lambda r, res: res)
    t.compute_liveliness(rec(["Project"]), started=time.monotonic() - 105)
    # 120 - 16 - 105 leaves nothing; the scorer gets the 1-second floor.
    assert seen["budget_s"] <= 1
    t.compute_liveliness(rec(["Project"]), started=time.monotonic() - 500)
    assert seen["budget_s"] == t.MIN_SCORER_BUDGET_S <= 1


# ── 2. An overruled N/A keeps the Status the package held back ───────────────

FINISHED_LINE = ("This listing is a finished piece of work rather than something that runs, so "
                 "it is recorded as not applicable")


def _na(score, strongest, **extra):
    return dict(UNKNOWN, score=score, activity_status="Active", status="N/A",
                breakdown="Strongest signal: %s, 4 days ago (70)\n%s\nTotal: %g out of 100 - Active"
                          % (strongest, FINISHED_LINE, score), **extra)


@pytest.mark.parametrize("label", [SITEMAP_LABEL, SITEMAP_BUILD_LABEL, WAYBACK_LABEL])
def test_a_score_resting_on_a_last_resort_sets_no_status(monkeypatch, label):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    out = t.apply_finished_rule(rec(["Document", "Platform"]), _na(85, label))
    assert out["status"] is None


def test_a_score_resting_on_the_project_s_own_signal_still_sets_active(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    out = t.apply_finished_rule(rec(["Document", "Platform"]), _na(85, "Last push to the code"))
    assert out["status"] == "Active"


def test_a_shutdown_notice_sets_no_status(monkeypatch):
    monkeypatch.setattr(t, "get_format_names", lambda: {})
    out = t.apply_finished_rule(rec(["Document", "Platform"]),
                                _na(85, "Last push to the code", notice_url=NOTICE))
    assert out["status"] is None


def test_the_pinned_scorer_caps_its_last_resorts_when_given_a_budget():
    # compute_liveliness passes the record's whole remaining time. That is safe
    # only with a scorer that still stops the sitemap and Wayback Machine checks
    # at its own 40 seconds when a budget is given (liveliness PR #8).
    import inspect
    from liveliness import core
    assert "min(deadline, stage)" in inspect.getsource(core.score_project)


def test_the_scorer_leaves_time_for_the_parent_lookup():
    assert t.PARENT_MARGIN_S == t.PARENT_TIMEOUT_S * 2
    assert t.RECORD_TIME_BUDGET_S - t.PARENT_MARGIN_S >= t.MIN_SCORER_BUDGET_S


