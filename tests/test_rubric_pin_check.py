"""The weekly question about moving the scan to the latest scoring rubric. No network."""

import importlib.util
import os
from datetime import datetime, timezone

import pytest

HERE = os.path.dirname(__file__)
spec = importlib.util.spec_from_file_location(
    "rubric_pin_check", os.path.join(HERE, "..", "scripts", "rubric_pin_check.py"))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


def commit(sha, message, parents, day):
    return {"sha": sha, "parents": [{"sha": p} for p in parents],
            "commit": {"message": message, "committer": {"date": "2026-%sT10:00:00Z" % day}}}


# pin ← a (squash) ← b (direct) ← m (merge of branch x), the shape GitHub's
# compare endpoint returns: oldest first, branch commits included.
COMPARE = {"ahead_by": 4, "html_url": "https://github.com/x/compare/pin...main", "commits": [
    commit("a", "Date undated sites from their sitemap (#4)", ["pin"], "11-13"),
    commit("b", "Use American spelling for license", ["a"], "11-20"),
    commit("x", "Score a page date at 50", ["b"], "11-30"),
    commit("m", "Merge pull request #7 from org/page-date-bracket\n\nScore a page date between a year and 18 months old at 50",
           ["b", "x"], "12-01"),
]}


def test_the_pin_comes_from_requirements():
    text = open(os.path.join(HERE, "..", "requirements.txt")).read()
    assert len(r.pinned_commit(text)) == 40
    with pytest.raises(ValueError):
        r.pinned_commit("requests==2.0\n")


def test_changes_list_each_merge_once_and_skip_branch_commits():
    assert r.changes_on_main(COMPARE, "m") == ([
        ("2026-12-01", "Score a page date between a year and 18 months old at 50"),
        ("2026-11-20", "Use American spelling for license"),
        ("2026-11-13", "Date undated sites from their sitemap"),
    ], True)


def test_a_pin_past_the_compare_limit_says_the_list_is_incomplete():
    partial = dict(COMPARE, total_commits=300)
    changes, complete = r.changes_on_main(partial, "m")
    assert not complete
    text = r.email_text("2025-01-01", changes, "m" * 40, COMPARE["html_url"], complete)
    assert "over 3 times" in text


def test_the_email_asks_whether_to_update_and_lists_the_changes():
    changes, _ = r.changes_on_main(COMPARE, "m")
    text = r.email_text("2026-11-10", changes, "9d3e44738ff3", COMPARE["html_url"])
    assert "Do we want to update the scan to the latest rubric?" in text
    assert "rubric from 2026-11-10" in text and "changed the rubric 3 times" in text
    assert "- 2026-11-13: Date undated sites from their sitemap" in text
    assert "9d3e447" in text and COMPARE["html_url"] in text


def test_it_emails_on_mondays_and_on_runs_started_by_hand(monkeypatch):
    monkeypatch.delenv("SEND_NOW", raising=False)
    assert r.should_send(datetime(2026, 12, 14, tzinfo=timezone.utc))      # Monday
    assert not r.should_send(datetime(2026, 12, 15, tzinfo=timezone.utc))  # Tuesday
    monkeypatch.setenv("SEND_NOW", "1")
    assert r.should_send(datetime(2026, 12, 15, tzinfo=timezone.utc))


def test_an_up_to_date_pin_sends_nothing(monkeypatch):
    monkeypatch.setattr(r, "get", lambda path: {"sha": "m", "ahead_by": 0, "total_commits": 0, "commits": []})
    monkeypatch.setattr(r, "send", lambda *a: pytest.fail("nothing should be sent"))
    assert r.main() == 0


def test_a_stale_pin_sends_the_question(monkeypatch):
    sent = []
    monkeypatch.setenv("SEND_NOW", "1")
    monkeypatch.setattr(r, "get", lambda path: (COMPARE if "page=1" in path else dict(COMPARE, commits=[])) if "/compare/" in path
                        else {"sha": "m"} if path.endswith("/commits/main")
                        else {"commit": {"committer": {"date": "2026-11-10T00:00:00Z"}}})
    monkeypatch.setattr(r, "send", lambda subject, text: sent.append((subject, text)))
    assert r.main() == 0
    [(subject, text)] = sent
    assert subject == "Should the liveliness scan use the latest scoring rubric?"
    assert "Do we want to update" in text


def test_paging_reaches_main_s_newest_commits(monkeypatch):
    # GitHub returns the oldest commits first: page 1 holds a and b, page 2 x and m.
    pages = {1: COMPARE["commits"][:2], 2: COMPARE["commits"][2:], 3: []}
    def get(path):
        page = int(path.rsplit("page=", 1)[1])
        return dict(COMPARE, total_commits=4, commits=pages[page])
    monkeypatch.setattr(r, "get", get)
    compare = r.get_compare("pin", "m")
    changes, complete = r.changes_on_main(compare, "m")
    assert complete and len(changes) == 3


def test_a_list_that_misses_main_s_head_still_asks_the_question():
    old_only = dict(COMPARE, total_commits=5000, commits=COMPARE["commits"][:2])
    changes, complete = r.changes_on_main(old_only, "m")
    assert changes == [] and not complete
    text = r.email_text("2024-01-01", changes, "m" * 40, COMPARE["html_url"], complete)
    assert "many times" in text and "over 0" not in text
    assert "Do we want to update the scan to the latest rubric?" in text


def test_the_comparison_ends_at_the_head_it_walks_from(monkeypatch):
    # A merge landing between two calls must not split the snapshot: the
    # compare asks for pin...<head sha>, never pin...main.
    paths = []
    def get(path):
        paths.append(path)
        if path.endswith("/commits/main"):
            return {"sha": "m"}
        if "/compare/" in path:
            return COMPARE if "page=1" in path else dict(COMPARE, commits=[])
        return {"commit": {"committer": {"date": "2026-11-10T00:00:00Z"}}}
    monkeypatch.setattr(r, "get", get)
    monkeypatch.setattr(r, "should_send", lambda now=None: False)
    assert r.main() == 0
    assert all("...m?" in p for p in paths if "/compare/" in p)


def test_a_squash_merged_pin_with_main_s_tree_is_up_to_date(monkeypatch):
    def get(path):
        if path.endswith("/commits/main"):
            return {"sha": "m"}
        if "/compare/" in path:
            return {"status": "diverged", "ahead_by": 1, "total_commits": 1,
                    "commits": [], "html_url": "u"}
        return {"commit": {"tree": {"sha": "same"}, "committer": {"date": "2026-11-10T00:00:00Z"}}}
    monkeypatch.setattr(r, "get", get)
    monkeypatch.setattr(r, "send", lambda *a: pytest.fail("nothing should be sent"))
    monkeypatch.setenv("SEND_NOW", "1")
    assert r.main() == 0
