"""Settings that name a particular base or listing.

The base comes from the AIRTABLE_BASE_ID environment variable. The diagnostic
scripts read the listing they look at from a gitignored JSON file, copied from
the committed example next to it.
"""
import json
import os
import sys


def airtable_base_id(env=os.environ):
    base = (env.get("AIRTABLE_BASE_ID") or "").strip()
    if not base:
        sys.exit("Error: set AIRTABLE_BASE_ID environment variable")
    return base


def load_listing(path, example):
    if not os.path.exists(path):
        sys.exit(f"Error: {path} not found. Copy {example} to it and fill in the listing.")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def record_settings(cfg):
    """The listing check_record.py looks at."""
    return {
        "RECORD_ID": cfg["record_id"],
        "PROJECT_NAME": cfg.get("project_name"),
        "WEBSITE_URL": cfg.get("website_url"),
        "GITHUB_URL": cfg.get("github_url"),
        "BLOG_FEED_1": cfg.get("blog_feed_1"),
        "BLOG_FEED_2": cfg.get("blog_feed_2"),
        "TWITTER_URL": cfg.get("twitter_url"),
        "FACEBOOK_URL": cfg.get("facebook_url"),
        "INSTAGRAM_URL": cfg.get("instagram_url"),
        "YOUTUBE_URL": cfg.get("youtube_url"),
        "LINKEDIN_URL": cfg.get("linkedin_url"),
        "LINKED_RECORDS": [tuple(x) for x in cfg.get("linked_records") or []],
    }


def listing_settings(cfg):
    """The listing check_listing.py looks at."""
    return {
        "RECORD_ID": cfg["record_id"],
        "PROJECT_NAME": cfg.get("project_name"),
        "WEBSITE_URL": cfg["website_url"],
        "FEED_URLS": list(cfg.get("feed_urls") or []),
        "SOCIAL_URLS": [tuple(x) for x in cfg.get("social_urls") or []],
    }

