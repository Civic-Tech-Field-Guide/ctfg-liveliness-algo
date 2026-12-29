"""The base and the listings the diagnostic scripts look at come from config,
not from the code, and arrive unchanged."""
import json
import os
import re
import subprocess
import sys

import pytest

import local_config as lc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_base_comes_from_the_environment():
    assert lc.airtable_base_id({"AIRTABLE_BASE_ID": "appAAAAAAAAAAAAAA"}) == "appAAAAAAAAAAAAAA"
    assert lc.airtable_base_id({"AIRTABLE_BASE_ID": "  appAAAAAAAAAAAAAA\n"}) == "appAAAAAAAAAAAAAA"


@pytest.mark.parametrize("env", [{}, {"AIRTABLE_BASE_ID": ""}, {"AIRTABLE_BASE_ID": "  "}])
def test_a_missing_base_stops_the_run(env):
    with pytest.raises(SystemExit) as e:
        lc.airtable_base_id(env)
    assert "AIRTABLE_BASE_ID" in str(e.value)


def test_the_scorer_talks_to_the_configured_base():
    import timeliness_check as t
    assert t.BASE_ID == os.environ["AIRTABLE_BASE_ID"]
    assert t.AT_BASE == "https://api.airtable.com/v0/" + os.environ["AIRTABLE_BASE_ID"]


def test_the_scorer_refuses_to_start_without_a_base():
    env = {k: v for k, v in os.environ.items() if k != "AIRTABLE_BASE_ID"}
    r = subprocess.run([sys.executable, "-c", "import timeliness_check"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode != 0
    assert "AIRTABLE_BASE_ID" in r.stderr


def test_no_script_carries_a_base_id():
    for name in ("timeliness_check.py", "backfill_floored.py", "inspect_records.py",
                 "report_edges.py", "restore_excluded.py", "status_preview.py"):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            src = f.read()
        assert "AIRTABLE_BASE_ID" in src or "airtable_base_id()" in src, name
        assert not any(w.startswith('"app') and len(w.strip('",')) == 17
                       for w in src.split()), name


def test_a_listing_file_is_read_as_written(tmp_path):
    p = tmp_path / "listing.json"
    p.write_text(json.dumps({"record_id": "recAAAAAAAAAAAAAA", "project_name": "Example"}))
    assert lc.load_listing(str(p), "example.json") == {
        "record_id": "recAAAAAAAAAAAAAA", "project_name": "Example"}


def test_a_missing_listing_file_names_the_example(tmp_path):
    with pytest.raises(SystemExit) as e:
        lc.load_listing(str(tmp_path / "absent.json"), "check_record.example.json")
    assert "check_record.example.json" in str(e.value)


def test_check_record_settings_match_the_old_constants():
    cfg = {
        "record_id": "recAAAAAAAAAAAAAA",
        "project_name": "Example School Registration",
        "website_url": "http://web.archive.org/web/20220511151405/https://example.org/",
        "linked_records": [["https://bsky.app/profile/example.org", "Bluesky"]],
    }
    s = lc.record_settings(cfg)
    assert s == {
        "RECORD_ID": "recAAAAAAAAAAAAAA",
        "PROJECT_NAME": "Example School Registration",
        "WEBSITE_URL": "http://web.archive.org/web/20220511151405/https://example.org/",
        "GITHUB_URL": None,
        "BLOG_FEED_1": None,
        "BLOG_FEED_2": None,
        "TWITTER_URL": None,
        "FACEBOOK_URL": None,
        "INSTAGRAM_URL": None,
        "YOUTUBE_URL": None,
        "LINKEDIN_URL": None,
        "LINKED_RECORDS": [("https://bsky.app/profile/example.org", "Bluesky")],
    }


def test_check_listing_settings_keep_every_url_in_order():
    cfg = {
        "record_id": "recAAAAAAAAAAAAAA",
        "project_name": "Example Campaign",
        "website_url": "https://www.example.org/",
        "feed_urls": ["https://www.example.org/blog", "https://www.example.org/feed"],
        "social_urls": [["Twitter/X", "https://twitter.com/example"],
                        ["Facebook", "https://www.facebook.com/example/"]],
    }
    s = lc.listing_settings(cfg)
    assert s == {
        "RECORD_ID": "recAAAAAAAAAAAAAA",
        "PROJECT_NAME": "Example Campaign",
        "WEBSITE_URL": "https://www.example.org/",
        "FEED_URLS": ["https://www.example.org/blog", "https://www.example.org/feed"],
        "SOCIAL_URLS": [("Twitter/X", "https://twitter.com/example"),
                        ("Facebook", "https://www.facebook.com/example/")],
    }


@pytest.mark.parametrize("example, settings", [
    ("check_record.example.json", lc.record_settings),
    ("check_listing.example.json", lc.listing_settings),
])
def test_the_committed_examples_load(example, settings):
    s = settings(lc.load_listing(os.path.join(ROOT, example), example))
    assert s["RECORD_ID"].startswith("rec")


def test_local_listing_files_and_env_stay_out_of_git():
    for name in (".env", "check_record.local.json", "check_listing.local.json"):
        r = subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT)
        assert r.returncode == 0, name


@pytest.mark.parametrize("name", ["check_record.py", "check_listing.py"])
def test_the_diagnostic_scripts_name_no_listing(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        src = f.read()
    assert "load_listing(" in src
    assert not re.search(r"\brec[A-Za-z0-9]{14}\b", src)
    assert 'WEBSITE_URL = "' not in src
    assert not re.search(r'fetch\("https?://', src)


def test_report_edges_still_prints_without_a_base(tmp_path):
    log = tmp_path / "backfill.log"
    log.write_text("  recAAAAAAAAAAAAAA  None  Unknown  Unknown  -\n")
    env = {k: v for k, v in os.environ.items() if k != "AIRTABLE_BASE_ID"}
    env["AIRTABLE_PAT"] = "test"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "report_edges.py"), str(log)],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "recAAAAAAAAAAAAAA" in r.stdout
    assert "AIRTABLE_BASE_ID" in r.stderr
