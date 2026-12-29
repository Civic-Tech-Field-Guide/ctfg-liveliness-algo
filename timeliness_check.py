#!/usr/bin/env python3
"""
Timeliness checker for CTFG civic tech project listings.
Processes BATCH_SIZE projects per run, cycling through all 16k+ records over time.

Usage:
    export AIRTABLE_PAT=your_personal_access_token
    export GITHUB_TOKEN=your_github_token      # optional but strongly recommended
    export YOUTUBE_API_KEY=your_yt_api_key     # optional, enables YouTube last-video date
    python timeliness_check.py

Dependencies:
    pip install requests feedparser

Airtable fields written:
    - Liveliness score    (0–100 numeric)
    - Activity status     (Active / Likely Active / Possibly Inactive / Inactive / Unknown /
                           Not Applicable)
    - Last activity date  (most recent signal found)
    - Last timeliness check (today's date, used to advance the rolling queue)

Social recency is checked (most recent post date) for:
    YouTube (needs YOUTUBE_API_KEY), Bluesky, Medium, Reddit, Substack,
    Mastodon / fediverse (any /@username URL on a non-major-platform domain).
    Twitter/X, LinkedIn, Facebook, Instagram: URL-alive only (no post date).

Social links are read from the site's Links API (civictech.guide/api/v1/links)
and also auto-discovered by scraping the project's homepage for known social
media domains.
"""

import os
import sys
import re
import signal
import socket
import time
import traceback
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, parse_qs

import requests

from local_config import airtable_base_id

# Hard requirement, not an optional extra. Without feedparser every blog check
# returns None, so a project that posts weekly is scored as if it has no blog at
# all and that verdict is written to Airtable. A missing checker is a fact about
# the run, never a fact about the project, so refuse to run rather than warn and
# score anyway. Pinned in requirements.txt.
try:
    import feedparser
except ImportError:
    sys.exit(
        "Error: feedparser is not installed, so blog feed checks would silently\n"
        "return nothing and every feed-only project would be scored as inactive.\n"
        "Install it with: pip install -r requirements.txt\n"
        "On a PEP 668 system Python, use a venv:\n"
        "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt\n"
        "  .venv/bin/python timeliness_check.py"
    )


# ── Config ────────────────────────────────────────────────────────────────────

AIRTABLE_PAT = os.environ.get("AIRTABLE_PAT") or os.environ.get("AIRTABLE_API_KEY")
if not AIRTABLE_PAT:
    sys.exit("Error: set AIRTABLE_PAT environment variable")

GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "")
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
BASE_ID       = airtable_base_id()
LISTINGS_TABLE = "tblELFP9tGX07UZDo"
BATCH_SIZE     = 200

# ── Airtable field IDs — Listings ─────────────────────────────────────────────

F_NAME        = "fldc8kUYwodsQJvIy"  # Project name
F_WEBSITE     = "fldiaFhY8seaUpS6j"  # Website URL
F_GITHUB      = "fldp5H4hR4wDAc43i"  # Github URL
F_BLOG_1      = "fldd2Z5guupRDy19d"  # Blog feed URL
F_BLOG_2      = "fldsO2OQvw1mxqc6l"  # Blog feed (second field)
F_NEW_LAUNCH  = "fldDItqXavISnFFTy"  # New launch? (multilineText, "x" = new this year)
F_LAUNCHED    = "fldp4bmIdKGmjRiUm"  # Launch date (formula: Requested launch date, else Created)
F_TYPE        = "fld85Qsj7sU56liv9"  # Type (multipleSelects)
F_FORMATS     = "fldSJjJ4rbDBS8849"  # Formats (multipleRecordLinks → Format table)
F_CATEGORIES  = "fldXGB674po9h9xtB"  # Categories (multipleRecordLinks)

FORMAT_TABLE      = "tblDRByL15hmKr0sJ"
FORMAT_F_NAME     = "fldSJg1rpaHBme1FE"

CATEGORIES_TABLE  = "tblxtu4Bm8QCcuuek"
CATEGORY_F_SLUG   = "fldhK3tIIHmy0gq5B"  # Slug (singleLineText)

# Output fields
F_STATUS          = "fldw9vTztFwBOrcue"  # Status — existing field (Active / Inactive / N/A)
F_ACTIVITY_STATUS = "fld8cGHyyU0CffP2s"  # Activity status — full scale (created 2026-04-01)
F_LIVELINESS      = "fldbzhgtmZEjH7yaK"  # Liveliness score (created 2026-04-01)
F_LAST_ACTIVITY   = "fldeRTiBRsmhQJhxx"  # Last activity date (created 2026-04-01)
F_LAST_CHECK      = "fld8pjefvIqtFYxxO"  # Last timeliness check (created 2026-04-01)
F_BREAKDOWN       = "fldf1lqGIoBc7qMWF"  # Score breakdown (created 2026-09-08)
F_PARENTS         = "fldmYUVGIwdeD1EUc"  # Parent organization(s) (link to this same table)
F_INTERNAL_TAGS   = "fldDDURDAjFSe9qTr"  # Internal Tags (multiple select)
F_NETWORKS        = "fldmTOkWbge4TvzvU"  # Networks (multipleRecordLinks → Networks table)

# The Decade-Plus Club network: listings founded ten or more years ago that are
# still running. A listing whose Status turns Inactive no longer qualifies, so
# sweep_dead_from_club() takes it out. Its record id is public: the network's
# page on the old directory carries it in the URL.
DECADE_CLUB = "recmpm9ovgNbh60qE"

# Human correction of a wrong verdict. Curator sets Activity status to
# "Scored wrong" (see is_scored_wrong); the next run marks it Active at 100 (see
# restore_scored_wrong) and ticks F_FALSE_INACTIVE, which exempts the record
# from all future scoring.
F_FALSE_INACTIVE  = "fldaMAxokw1rgdwO5"  # False inactive (checkbox)
F_POSTMORTEM      = "fldTdsLCxLtFaRgdL"  # Postmortem (url) - the page saying why it ended
# One rule for spotting the flag, shared by this file, inspect_records.py and
# the embed snippet: the value ends in "scored wrong", in any case. It covers
# the option under its current name and its earlier one, so the order of the
# Airtable rename and a deploy does not matter.
SCORED_WRONG_SUFFIX = "scored wrong"


def is_scored_wrong(value):
    return str(value or "").strip().lower().endswith(SCORED_WRONG_SUFFIX)


def scored_wrong_formula():
    """The same test as is_scored_wrong(), as an Airtable formula."""
    n = len(SCORED_WRONG_SUFFIX)
    return (f'RIGHT(LOWER(TRIM({{{_field_name(F_ACTIVITY_STATUS)}}} & "")), {n})'
            f' = "{SCORED_WRONG_SUFFIX}"')
EXEMPT_SCORE      = 100  # score written to a record a curator flagged Scored wrong


# What the public breakdown says once a curator has overruled the algorithm.
# It replaces the reasoning from the run that got it wrong, which would
# otherwise sit in Airtable forever: the False inactive checkbox stops the
# record ever being scored again, so nothing would come along to correct it.
CURATOR_BREAKDOWN = {
    "Active":   "A Field Guide curator reviewed this listing and confirmed the "
                "project is still going, so it is no longer scored automatically.",
    "Inactive": "A Field Guide curator reviewed this listing and recorded the "
                "project as inactive, so it is no longer scored automatically.",
}

# ── Links ─────────────────────────────────────────────────────────────────────
#
# A listing's social and resource links live in the website's CMS, not Airtable
# (ctfg-website docs/LINKS_AND_FORMS_PRD.md, step 6). They are read from the
# site's /api/v1/links route, which needs the LINKS_API_TOKEN bearer token.

LINKS_API = os.environ.get("CTFG_DIRECTORY_API", "https://civictech.guide").rstrip("/") + "/api/v1/links"
LINKS_API_TOKEN = os.environ.get("LINKS_API_TOKEN", "")  # checked in main(): other scripts import this file
LINKS_CAP = 8  # links checked per listing, to stay inside the per-record time budget
LINKS_FETCH = 50  # links read per listing, so social accounts can be picked before the cap
LINKS_MAX_WAIT_S = 5  # the longest the Links call waits between tries, inside that budget
# Types whose URL the scorer can date from recent posts; these fill the cap first.
SOCIAL_LINK_TYPES = {
    "Bluesky", "Mastodon", "X", "YouTube", "Facebook", "Instagram", "LinkedIn", "TikTok",
    "Github", "Reddit", "Telegram", "Discord", "Slack", "WhatsApp", "Blog", "Line", "WeChat",
}

# ── Airtable REST helpers ─────────────────────────────────────────────────────

AT_BASE    = f"https://api.airtable.com/v0/{BASE_ID}"
AT_HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_PAT}",
    "Content-Type":  "application/json",
}


# Airtable answers slowly often enough that a run long enough to matter will
# meet it. A single read that took more than ten seconds killed a 1,028-record
# run after three records: nothing retried it, and nothing in the record loop
# caught it either, so a blip lasting seconds discarded a pass that had two and
# a half hours of work left in it.
#
# So every call to Airtable is retried. Only on the failures that are worth
# retrying: a connection that dropped, a read that timed out, a 429, and the
# 5xx family. A 401, a 404 or a malformed request are answers, not blips, and
# repeating them only wastes the budget.
AT_RETRY_ON_STATUS = {429, 500, 502, 503, 504}
AT_ATTEMPTS        = 4
AT_BACKOFF_S       = 2          # doubles each attempt: 2, 4, 8


def _at_request(method, url, headers=None, label="airtable", max_wait=None, **kwargs):
    """One Airtable call, retried through the failures that pass on their own.

    The Links API call goes through here too, with its own headers and label.
    """
    kwargs.setdefault("timeout", 20)
    last = None
    for attempt in range(1, AT_ATTEMPTS + 1):
        try:
            r = requests.request(method, url, headers=headers or AT_HEADERS, **kwargs)
            if r.status_code in AT_RETRY_ON_STATUS and attempt < AT_ATTEMPTS:
                # Airtable asks for a 30s cooldown on a 429 and says so in the
                # header when it sets one; believe it rather than the backoff.
                wait = float(r.headers.get("Retry-After") or 0) or AT_BACKOFF_S * 2 ** (attempt - 1)
                if max_wait is not None:
                    wait = min(wait, max_wait)
                print(f"    {label} → {r.status_code}, retrying in {wait:g}s "
                      f"(attempt {attempt} of {AT_ATTEMPTS})")
                time.sleep(wait)
                continue
            return r
        except requests.RequestException as e:
            last = e
            if attempt == AT_ATTEMPTS:
                break
            wait = AT_BACKOFF_S * 2 ** (attempt - 1)
            if max_wait is not None:
                wait = min(wait, max_wait)
            print(f"    {label} → {type(e).__name__}, retrying in {wait:g}s "
                  f"(attempt {attempt} of {AT_ATTEMPTS})")
            time.sleep(wait)
    raise last if last else requests.RequestException(f"{label}: retries exhausted")


def at_get(table, params):
    params = {**params, "returnFieldsByFieldId": "true"}
    r = _at_request("GET", f"{AT_BASE}/{table}", params=params)
    r.raise_for_status()
    return r.json()


AT_MAX_PAGES = 100  # 10,000 rows at Airtable's 100-row page cap


def at_get_all(table, params=None):
    """
    Every row in a table, paged. Returns (records, complete).

    Airtable caps a page at 100 rows and says nothing when it truncates: a table
    of 510 read with one call comes back as 100 rows that look like the whole
    table. A lookup map built from that silently answers "not found" for four
    fifths of the base, and the callers below turn "not found" into "this record
    is not in the graveyard", which puts a retired listing back in the sweep.
    So the count matters, and so does knowing it is the real count, which is
    what the second return value is for.
    """
    records, offset = [], None
    for _ in range(AT_MAX_PAGES):
        page_params = {**(params or {}), "pageSize": 100}
        if offset:
            page_params["offset"] = offset
        data = at_get(table, page_params)
        records.extend(data.get("records", []))
        offset = data.get("offset")
        if not offset:
            return records, True
    print(f"  Warning: {table} has more than {AT_MAX_PAGES} pages, so this read stopped "
          f"short at {len(records)} rows.", file=sys.stderr)
    return records, False


def at_get_record(table, record_id, gone=None):
    """The record, or gone when Airtable answers 404, or None on any other failure."""
    r = _at_request("GET", f"{AT_BASE}/{table}/{record_id}",
                    params={"returnFieldsByFieldId": "true"})
    if r.status_code == 200:
        return r.json()
    if r.status_code == 404:
        return gone
    return None


def at_patch(table, records):
    r = _at_request("PATCH", f"{AT_BASE}/{table}", json={"records": records})
    r.raise_for_status()
    return r.json()


# ── Fetch batch ───────────────────────────────────────────────────────────────

# fetch_batch() reads every field of each record. The scorer, the parent
# fallback and the tag logic all rely on that.

_format_name_cache = None  # {record_id: name}


def get_format_names():
    """Fetch Format table once per run and return a {record_id: name} map."""
    global _format_name_cache
    if _format_name_cache is not None:
        return _format_name_cache
    try:
        records, complete = at_get_all(FORMAT_TABLE)
        _format_name_cache = {
            rec["id"]: (rec.get("fields", {}).get(FORMAT_F_NAME) or "").strip().lower()
            for rec in records
        }
        if not complete:
            print("  Warning: the Format map is short, so the books rule will miss some "
                  "records and they will be scored instead of skipped.", file=sys.stderr)
    except Exception as e:
        # An empty map is not a neutral fallback: every format id then reads as
        # "not books" and the rule stops excluding anything. Said plainly here
        # because the run carries on and the sweep's output will not show it.
        print(f"  Warning: could not fetch Format table: {e}\n"
              f"  The books exclusion will not fire on this run.", file=sys.stderr)
        _format_name_cache = {}
    return _format_name_cache


_category_slug_cache = None  # {record_id: slug}


def get_category_slugs():
    """Fetch Categories table once per run and return a {record_id: slug} map."""
    global _category_slug_cache
    if _category_slug_cache is not None:
        return _category_slug_cache
    try:
        records, complete = at_get_all(CATEGORIES_TABLE)
        _category_slug_cache = {
            rec["id"]: (rec.get("fields", {}).get(CATEGORY_F_SLUG) or "").strip().lower()
            for rec in records
        }
        if not complete:
            print("  Warning: the Categories map is short, so the graveyard rule will miss "
                  "some records and they will be re-scored.", file=sys.stderr)
    except Exception as e:
        # See the note in get_format_names(): an empty map reads as "nothing is
        # in the graveyard", which is the opposite of the safe default.
        print(f"  Warning: could not fetch Categories table: {e}\n"
              f"  The graveyard exclusion will not fire on this run.", file=sys.stderr)
        _category_slug_cache = {}
    return _category_slug_cache


def type_names(rec):
    """The record's Type values, lowercased, whether Airtable sent names or objects."""
    return [str(t.get("name") if isinstance(t, dict) else t).strip().lower()
            for t in (rec.get("fields", {}).get(F_TYPE) or [])]


def exclusion_reason(rec):
    """
    Why this record should be skipped, as a short label, or None to score it.

    A label rather than a bare True because the skips are counted per cause in
    fetch_batch(). Most of them are permanent. A record marked Inactive is
    never scored again, so it is never stamped, so it sits in the never-checked
    pool being re-read and re-rejected on every run for good. Knowing which
    cause dominates is what says whether it is worth resolving a field name to
    move that rule into the query.
    """
    f = rec.get("fields", {})

    # Already marked Inactive or N/A. A launch in its first 90 days that the
    # scorer marked Inactive because its site didn't answer comes back: the
    # site may have come up since. An Inactive a curator or an accepted
    # ruling wrote stays.
    if f.get(F_STATUS) == "N/A":
        return "status"
    if f.get(F_STATUS) == "Inactive" and not (
            _in_launch_window(rec) and _scorer_found_site_down(f.get(F_BREAKDOWN))):
        return "status"

    # A curator overruled the algorithm on this record. Leave it alone —
    # re-scoring it would just overwrite the correction again.
    if f.get(F_FALSE_INACTIVE):
        return "false inactive"

    # Flagged Scored wrong and waiting for the next run's restore.
    if is_scored_wrong(f.get(F_ACTIVITY_STATUS)):
        return "flagged scored wrong"

    # A launch still to come: its site may not be up yet, and a score now could
    # write Inactive, which no later run revisits.
    if str(f.get(F_NEW_LAUNCH) or "").strip():
        launched = launch_date_of(rec)
        try:
            when = datetime.fromisoformat(str(launched).replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if when > datetime.now(timezone.utc) + timedelta(hours=1):
                return "launch still to come"
        except ValueError:
            pass

    # Category is graveyard
    category_ids = f.get(F_CATEGORIES) or []
    category_slugs = get_category_slugs()
    if any(category_slugs.get(cid, "") == "graveyard" for cid in category_ids):
        return "graveyard"

    # A finished piece of work, by the same rule the N/A sweeps use: a
    # document or a book with nothing ongoing beside it. A record typed
    # Organization + Document is an organization that published something,
    # and the run scores it like any organization.
    if is_na_candidate(rec):
        names = type_names(rec)
        return "document" if names else "books"

    # No categories assigned
    if not f.get(F_CATEGORIES):
        return "no categories"

    return None


def is_excluded(rec):
    return exclusion_reason(rec) is not None


# Pages of 100 to scan per pass before giving up.
#
# These were sized when roughly 40% of a page survived eligibility, which made
# 12 pages ample for a batch of 200. That rate falls on its own: a skipped
# record is never scored, so it is never stamped, so it stays in the pool and
# is read again tomorrow, while the records that do get scored leave. By
# 2026-09-19 pass 1 kept 52 of 1,200 and pass 2 kept 4 of 600, and the batch
# came back at 56 of 200, with both pools still holding plenty, sitting behind
# the rejects. Asking Airtable to apply the eligibility it can (see
# _queue_formula) restores the density; the caps are headroom again rather
# than the thing deciding the batch size.
NEVER_CHECKED_MAX_PAGES = 12
CHECKED_MAX_PAGES       = 6


# The part of exclusion_reason() Airtable can apply itself. Anything this drops
# would be dropped in Python moments later, so it changes what a page contains
# and nothing about which records get scored.
#
# An uncategorised record is the bulk of it: 757 of 1,000 scanned on 2026-09-21.
# Those have always been passed over, and being passed over is why they are
# still here. Nothing scores them, so nothing stamps them, so they sit in the
# never-checked pool and are read again every run, ahead of the records that do
# need scoring.
#
# The graveyard, books and document rules stay in Python. Together they were 35
# of the same 793 skips, and each turns on a linked record's name rather than on
# the field itself, so a formula for them would have to match text like "books"
# against a name that can change without this file hearing about it.
#
# filterByFormula takes field names, not the field IDs the rest of this file
# addresses Airtable by, so every name used here has to be in _FIELD_NAME_MAP
# with a note on where it was read from.
def _eligibility_clauses(inactive_ok=False):
    return ([] if inactive_ok else [f'{{{_field_name(F_STATUS)}}} != "Inactive"']) + [
        f'{{{_field_name(F_STATUS)}}} != "N/A"',
        f'NOT({{{_field_name(F_FALSE_INACTIVE)}}})',
        # A flag waiting for the next run's restore is left for it.
        f'NOT({scored_wrong_formula()})',
        # A linked-record field is not compared to "" directly: an empty one is
        # absent rather than blank. ARRAYJOIN is how the curator asks the same
        # question of the same field.
        f'ARRAYJOIN({{{_field_name(F_CATEGORIES)}}},"") != ""',
    ]


def _queue_formula(checked):
    """The filter for one pass: checked=False is the never-checked pool."""
    stamped = f'{{{_field_name(F_LAST_CHECK)}}} {"!=" if checked else "="} ""'
    return "AND(" + ", ".join([stamped] + _eligibility_clauses()) + ")"


# A launch scores 100 only in its first FRESH_LAUNCH_DAYS, so launches go
# first: ones in that window that were never scored or not checked for a week,
# then ones last checked inside a window that has since ended, so nothing the
# window decided outlives it.
FRESH_LAUNCH_DAYS  = 90
RECENT_LAUNCH_DAYS = 274
LAUNCH_PASS_SHARE  = BATCH_SIZE // 2
LAUNCH_RECHECK_DAYS = 7


def _site_down_or_not_inactive():
    """Not Inactive, or Inactive because the scorer found the launch's site down."""
    status = "{" + _field_name(F_STATUS) + "}"
    breakdown = "{" + _field_name(F_BREAKDOWN) + "}"
    not_ruled = ", ".join(f'NOT(FIND("{m}", {breakdown}))' for m in NOT_SCORER_INACTIVE)
    return (f'OR({status} != "Inactive", '
            f'AND(FIND("{SITE_DOWN_LAUNCH}", {breakdown}), {not_ruled}))')


def _launch_formula():
    launched = f'{{{_field_name(F_LAUNCHED)}}}'
    checked  = f'{{{_field_name(F_LAST_CHECK)}}}'
    in_window = (f"AND(IS_AFTER({launched}, DATEADD(TODAY(), -{FRESH_LAUNCH_DAYS + 1}, 'days')), "
                 f"IS_BEFORE({launched}, DATEADD(TODAY(), 1, 'days')), "
                 f'OR({checked} = "", '
                 f"IS_BEFORE({checked}, DATEADD(TODAY(), -{LAUNCH_RECHECK_DAYS}, 'days'))))")
    # Every launch whose window has ended since its last check, so the
    # verdict the window held back (an Active, or an Inactive for a site that
    # never came up) lands when the window ends.
    expired   = (f"AND(IS_BEFORE({launched}, DATEADD(TODAY(), -{FRESH_LAUNCH_DAYS}, 'days')), "
                 f"IS_AFTER({launched}, DATEADD(TODAY(), -{RECENT_LAUNCH_DAYS}, 'days')), "
                 f"IS_BEFORE({checked}, DATEADD({launched}, {FRESH_LAUNCH_DAYS + 1}, 'days')))")
    return "AND(" + ", ".join([
        f'{{{_field_name(F_NEW_LAUNCH)}}} != ""',
        f"OR(AND({in_window}, " + ", ".join(_eligibility_clauses(inactive_ok=True)) + ", "
        + _site_down_or_not_inactive() + "), "
        f"AND({expired}, " + ", ".join(_eligibility_clauses()) + "))",
    ]) + ")"


def _skip_summary(skipped):
    """The causes a pass rejected, commonest first, for the run log."""
    if not skipped:
        return ""
    return ", skipped " + ", ".join(f"{n} {why}" for why, n in skipped.most_common())


def fetch_batch():
    """
    Return the next BATCH_SIZE records to check.
    Priority: never-checked first (empty Last timeliness check), oldest-created first
              within that pool; then oldest-checked first.

    Eligibility is applied per page, before deciding whether more records are
    needed. Filtering only at the end deadlocks the queue: one full page of
    ineligible records counts as a full batch, so the top-up pass never runs
    and the batch ends up empty. The same page comes back the next day, so the
    stall is permanent once the head of the pool is ineligible.

    Airtable applies the part of that it can (_queue_formula) so a page is
    mostly records worth scoring; exclusion_reason() remains the authority and
    rejects whatever the query could not express.
    """
    eligible = []
    offset   = None
    scanned  = 0
    drained  = False
    skipped  = Counter()

    # Pass 0: launches in their first FRESH_LAUNCH_DAYS, never-checked first.
    launch_params = {
        "filterByFormula": _launch_formula(),
        "sort[0][field]": F_LAST_CHECK,
        "sort[0][direction]": "asc",
        "pageSize": 100,
    }
    launch_skipped = Counter()
    launch_scanned = 0
    while len(eligible) < LAUNCH_PASS_SHARE:
        data = at_get(LISTINGS_TABLE, launch_params)
        page = data.get("records", [])
        launch_scanned += len(page)
        for r in page:
            why = exclusion_reason(r)
            if why:
                launch_skipped[why] += 1
            elif len(eligible) < LAUNCH_PASS_SHARE:
                eligible.append(r)
        if not data.get("offset"):
            break
        launch_params["offset"] = data["offset"]
    print(f"  launches: kept {len(eligible)} of {launch_scanned} scanned"
          f"{_skip_summary(launch_skipped)}")
    taken = {r["id"] for r in eligible}

    # Pass 1: never checked — page through, oldest-created first within a page
    # (newer additions are more likely already active and less urgent to check)
    for _ in range(NEVER_CHECKED_MAX_PAGES):
        params = {
            "filterByFormula": _queue_formula(checked=False),
            "pageSize": 100,
        }
        if offset:
            params["offset"] = offset
        data = at_get(LISTINGS_TABLE, params)
        page = sorted(data.get("records", []), key=lambda r: r.get("createdTime", ""))
        scanned += len(page)
        for r in page:
            if r["id"] in taken:
                continue
            why = exclusion_reason(r)
            if why:
                skipped[why] += 1
            else:
                eligible.append(r)
        offset = data.get("offset")
        if len(eligible) >= BATCH_SIZE or not offset:
            drained = not offset
            break

    # A short batch is a fact about the queue rather than about the checker, and
    # the two passes come up short for different reasons that call for different
    # fixes. What each pass scanned, kept, and rejected is the difference between
    # a pool that has run out and a pool clogged with records rejected on every
    # run, and it says which rule is doing the clogging.
    print(f"  never-checked: kept {len(eligible) - len(taken)} of {scanned} scanned"
          f"{', pool exhausted' if drained else ''}{_skip_summary(skipped)}")
    kept_never_checked = len(eligible)

    # Pass 2: oldest checked (only if the never-checked pool came up short)
    if len(eligible) < BATCH_SIZE:
        # Airtable caps pageSize at 100 and rejects anything larger, so page
        # through rather than asking for a batch's worth in one call.
        offset2  = None
        scanned2 = 0
        drained2 = False
        skipped2 = Counter()
        for _ in range(CHECKED_MAX_PAGES):
            params2 = {
                "filterByFormula": _queue_formula(checked=True),
                "sort[0][field]": F_LAST_CHECK,
                "sort[0][direction]": "asc",
                "pageSize": 100,
            }
            if offset2:
                params2["offset"] = offset2
            data2 = at_get(LISTINGS_TABLE, params2)
            page2 = data2.get("records", [])
            scanned2 += len(page2)
            for r in page2:
                if r["id"] in taken:
                    continue
                why = exclusion_reason(r)
                if why:
                    skipped2[why] += 1
                else:
                    eligible.append(r)
            offset2 = data2.get("offset")
            if len(eligible) >= BATCH_SIZE or not offset2:
                drained2 = not offset2
                break
        print(f"  oldest-checked: kept {len(eligible) - kept_never_checked} "
              f"of {scanned2} scanned{', table exhausted' if drained2 else ''}"
              f"{_skip_summary(skipped2)}")

    return eligible[:BATCH_SIZE]


# Type options (fld85Qsj7sU56liv9) that name a finished or fixed piece of work.
# Every other option counts as something that runs, so an option added to the
# field later can never retire a listing. Read off the live field on 2026-11-12:
# Project, Organization, Resource, Tool or platform, Method, Campaign, Media,
# Event, Network, Program, Space, Publication, Database, Person, Document,
# Feature, Legislation, Course, Game, Working groups, Product, Platform. Books
# is a Format, not a Type, and is_na_candidate() reads it there. Resource is not
# finished: a resource hub keeps growing, and many Resource listings are live
# tools, so they are scored like anything else.
FINISHED_TYPES = {"document"}


def is_na_candidate(rec):
    """
    True when the record is a finished piece of work: it has at least one Type
    and every Type is in FINISHED_TYPES, or it has no Type and is in the Books
    format. A record typed Organization + Document is an organization that
    published something, and the organization is still there. The curator's
    lib/project-status.mjs applies the same rule.
    """
    f = rec.get("fields", {})
    names = [n for n in type_names(rec) if n]
    if names:
        return all(n in FINISHED_TYPES for n in names)
    format_ids = f.get(F_FORMATS) or []
    format_names = get_format_names()
    if any(format_names.get(fid, "") == "books" for fid in format_ids):
        return True
    return False


def _one_record_refused(e):
    """
    True when Airtable refused a batch for its content, so one record in it may
    be the cause: a 4xx other than 401 and 403 (the token), 404 (the table or
    base) and 429 (busy).
    """
    code = getattr(getattr(e, "response", None), "status_code", None)
    return isinstance(e, requests.HTTPError) and code is not None \
        and 400 <= code < 500 and code not in (401, 403, 404, 429)


def _patch_in_batches(updates, what):
    """
    PATCH in batches of 10 and return the ids not written. A batch refused for
    its content is tried again one record at a time, so one bad record does not
    hold back the nine beside it. A batch refused for any other reason (busy,
    unreachable, the token) waits for the next run. Either way the warning is
    logged and the rest go ahead: no write here is worth the day's scoring.
    """
    failed = set()
    for i in range(0, len(updates), 10):
        batch = updates[i : i + 10]
        try:
            at_patch(LISTINGS_TABLE, batch)
            continue
        except requests.RequestException as e:
            if not _one_record_refused(e):
                failed.update(u["id"] for u in batch)
                print(f"::warning::Could not write {len(batch)} {what} record(s) "
                      f"({type(e).__name__}); the next run tries again.")
                continue
        for u in batch:
            try:
                at_patch(LISTINGS_TABLE, [u])
            except requests.RequestException as e:
                failed.add(u["id"])
                print(f"::warning::Could not write {what} record {u['id']} "
                      f"({type(e).__name__}); the next run tries again.")
    return failed


def sweep_books_na():
    """Mark books and document listings N/A. A failure does not stop the run."""
    try:
        na_records = fetch_na_candidates()
    except requests.RequestException as e:
        print(f"::warning::Could not read the books and document listings "
              f"({type(e).__name__}); the next run tries again.")
        return
    if na_records:
        print(f"Marking {len(na_records)} books/document record(s) as N/A...")
        _patch_in_batches([{"id": r["id"], "fields": {F_STATUS: "N/A"}} for r in na_records],
                          "books/document")
        print(f"  Done.\n")


def sweep_static_na():
    """Settle the finished and static listings. A failure does not stop the run."""
    try:
        static_updates = static_na_updates(fetch_static_na_candidates())
    except requests.RequestException as e:
        print(f"::warning::Could not read the finished and static listings "
              f"({type(e).__name__}); the next run tries again.")
        return
    if static_updates:
        print(f"Recording {len(static_updates)} finished or static record(s) as "
              f"{AS_NOT_APPLICABLE}...")
        _patch_in_batches(static_updates, "finished or static")
        print(f"  Done.\n")


def fetch_dead_club_members():
    """
    Inactive listings that sit in any network, read across the whole table.

    A formula sees a linked field as the linked records' names, so it can't
    pick out the club by its record id. Reading every Inactive listing with a
    network (a few hundred) and matching the id in club_removals() keeps
    working if the network is renamed.
    """
    records, complete = at_get_all(LISTINGS_TABLE, {
        "fields[]": [F_NAME, F_NETWORKS],
        "filterByFormula": (
            f'AND({{{_field_name(F_STATUS)}}} = "Inactive",'
            f' ARRAYJOIN({{{_field_name(F_NETWORKS)}}}) != "")'
        ),
    })
    if not complete:
        print("::warning::The list of Inactive listings in a network was cut short; "
              "the rest leave the Decade-Plus Club on a later run.")
    return records


def club_removals(records):
    """The writes that take each record out of the Decade-Plus Club, keeping its other networks."""
    updates = []
    for r in records:
        networks = r.get("fields", {}).get(F_NETWORKS) or []
        if DECADE_CLUB in networks:
            updates.append({"id": r["id"],
                            "fields": {F_NETWORKS: [n for n in networks if n != DECADE_CLUB]}})
    return updates


def _write_club(record_id, name, networks, tags):
    """
    Write a listing's Networks and Internal Tags in one request, typecast so
    Airtable adds the TAG_LEFT_CLUB option the first time. True when written.
    """
    if not tags_writable(tags, record_id):
        print(f"::warning::{name}'s place in the Decade-Plus Club is unchanged, because "
              "its tags cannot be rewritten.")
        return False
    try:
        r = _at_request("PATCH", f"{AT_BASE}/{LISTINGS_TABLE}", json={
            "records": [{"id": record_id,
                         "fields": {F_NETWORKS: networks, F_INTERNAL_TAGS: tags}}],
            "typecast": True,
        })
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"::warning::Could not change {name}'s place in the Decade-Plus Club "
              f"({type(e).__name__}); the next run tries again.")
        return False
    return True


def sweep_dead_from_club():
    """
    Take every listing whose Status is Inactive out of the Decade-Plus Club.

    It covers every way a listing becomes Inactive: this run's scoring, a
    closure committed by apply_adjudications.py, a graveyard ruling and a
    curator's hand. The write path alone would miss all but the first.

    The write replaces the listing's whole Networks list, so each listing in
    the club is read again just before its own write, which starts from the
    networks it holds then. If that read fails, the listing waits for the next
    run, and so does one a curator flagged Scored wrong. Returns the names
    taken out; a failure does not stop the run.
    """
    try:
        records = fetch_dead_club_members()
    except requests.RequestException as e:
        print(f"::warning::Could not read the Inactive listings in a network "
              f"({type(e).__name__}); the next run tries again.")
        return []
    removed = []
    for r in records:
        if DECADE_CLUB not in (r.get("fields", {}).get(F_NETWORKS) or []):
            continue
        name = r["fields"].get(F_NAME) or r["id"]
        try:
            live = at_get_record(LISTINGS_TABLE, r["id"])
        except (requests.RequestException, ValueError):
            live = None
        if not live:
            print(f"::warning::Could not read {name} again; it stays in the "
                  "Decade-Plus Club until the next run.")
            continue
        now = live.get("fields", {})
        # Set back since the first read, or flagged as wrongly scored: the
        # listing stays as it is, and the next run looks at it again.
        if (_select_name(now.get(F_STATUS)) != "Inactive"
                or is_scored_wrong(_select_name(now.get(F_ACTIVITY_STATUS)))):
            continue
        updates = club_removals([live])
        if not updates:
            continue
        # The tag goes in the same write: without it nothing would bring the
        # listing back.
        tags = [_select_name(x) for x in (now.get(F_INTERNAL_TAGS) or [])]
        if TAG_LEFT_CLUB not in tags:
            tags.append(TAG_LEFT_CLUB)
        if _write_club(r["id"], name, updates[0]["fields"][F_NETWORKS], tags):
            removed.append(name)
    if removed:
        print(f"Took {len(removed)} Inactive listing(s) out of the Decade-Plus Club:")
        for name in removed:
            print(f"  {name}")
        print()
    return removed


def return_live_to_club():
    """
    Put a listing back in the Decade-Plus Club once its Status is neither
    Inactive nor N/A, whether a curator flagged it Scored wrong or changed Status
    by hand. It touches only listings sweep_dead_from_club() tagged on their way
    out. Returns the names put back; a failure does not stop the run.
    """
    try:
        records, complete = at_get_all(LISTINGS_TABLE, {
            "fields[]": [F_NAME],
            "filterByFormula": (
                f'AND({{{_field_name(F_STATUS)}}} != "Inactive",'
                f' {{{_field_name(F_STATUS)}}} != "N/A",'
                f' FIND("{TAG_LEFT_CLUB}", {{{_field_name(F_INTERNAL_TAGS)}}} & ""))'
            ),
        })
    except requests.RequestException as e:
        print(f"::warning::Could not read the listings that left the Decade-Plus Club "
              f"({type(e).__name__}); the next run tries again.")
        return []
    if not complete:
        print("::warning::The list of listings that left the Decade-Plus Club was cut "
              "short; the rest are looked at on a later run.")
    returned = []
    for r in records:
        name = r.get("fields", {}).get(F_NAME) or r["id"]
        try:
            live = at_get_record(LISTINGS_TABLE, r["id"])
        except (requests.RequestException, ValueError):
            live = None
        if not live:
            print(f"::warning::Could not read {name} again; the next run puts it back "
                  "in the Decade-Plus Club.")
            continue
        now = live.get("fields", {})
        tags = [_select_name(x) for x in (now.get(F_INTERNAL_TAGS) or [])]
        if _select_name(now.get(F_STATUS)) in ("Inactive", "N/A") or TAG_LEFT_CLUB not in tags:
            continue
        tags.remove(TAG_LEFT_CLUB)
        networks = now.get(F_NETWORKS) or []
        if DECADE_CLUB not in networks:
            networks = networks + [DECADE_CLUB]
        if _write_club(r["id"], name, networks, tags):
            returned.append(name)
    if returned:
        print(f"Put {len(returned)} listing(s) back in the Decade-Plus Club:")
        for name in returned:
            print(f"  {name}")
        print()
    return returned


def restore_scored_wrong():
    """
    Undo wrong verdicts. A curator reports one by setting Activity status to
    "Scored wrong", which means the project is running and the algorithm
    said otherwise: the checkbox this ticks is False inactive. The record
    becomes Active in Activity status and Status, scores 100, and gets False
    inactive so later runs leave it alone.

    One flag cannot say which way a score was wrong, so it only says "alive".
    Marking a project dead is what Status = Inactive is for. The verdict does
    not come from Status, because the scorer writes Status = Inactive below 20
    itself, so a live site wrongly scored dead would come back dead.

    Returns a list of (name, stale_score) for the run summary.
    """
    # Every page, so a curator who flags over 100 listings at once has them
    # all restored on the next run.
    records, complete = at_get_all(LISTINGS_TABLE, {
        "filterByFormula": scored_wrong_formula(),
        "fields[]": [F_NAME, F_LIVELINESS, F_INTERNAL_TAGS],
    })
    if not complete:
        print("::warning::The list of listings flagged Scored wrong was cut short; "
              "the rest are restored on a later run.")
    if not records:
        return []

    restored = []
    updates  = []
    for rec in records:
        f       = rec.get("fields", {})
        fields  = {
            F_ACTIVITY_STATUS: "Active",
            F_STATUS:          "Active",
            F_FALSE_INACTIVE:  True,
            F_LIVELINESS:      EXEMPT_SCORE,
            F_BREAKDOWN:       CURATOR_BREAKDOWN["Active"],
        }
        # A restored record holds the curator's score, not a parent's, so the
        # borrowed-score tag goes in the same write. Removing an option needs
        # no typecast.
        tags = tags_after(f.get(F_INTERNAL_TAGS), False)
        if tags is not None and tags_writable(tags, rec["id"]):
            fields[F_INTERNAL_TAGS] = tags
        updates.append({"id": rec["id"], "fields": fields})
        restored.append((f.get(F_NAME, rec["id"]), f.get(F_LIVELINESS)))

    # A refused write costs only its own records. They keep the flag and are
    # tried again on the next run; the rest of the restore and the day's
    # scoring go ahead.
    failed = _patch_in_batches(updates, "flagged Scored wrong")

    return [row for row, u in zip(restored, updates) if u["id"] not in failed]


def static_na_updates(records):
    """
    The writes that settle finished and static records the queue never scores.

    exclusion_reason() skips anything typed Document and anything already N/A,
    so those records never reach settle_unknown() and would keep a blank or
    Unknown Activity status for good. Status N/A already says timeliness does
    not apply, so its Activity status says so too. A Document the books rule
    has not reached yet (it reads one page) gets the books rule's N/A as well,
    on the same is_na_candidate() test. A record with a score or a band of its
    own is left for a person: something else put it there.
    """
    updates = []
    for r in records:
        f = r.get("fields", {})
        if f.get(F_LIVELINESS) is not None:
            continue
        if _select_name(f.get(F_ACTIVITY_STATUS)) not in (None, "", "Unknown"):
            continue
        status = _select_name(f.get(F_STATUS))
        if f.get(F_FALSE_INACTIVE):
            continue
        if status == "N/A":
            # Only a finished piece of work. Other N/A rows are curator calls
            # or older rulings, and stay as they are.
            if is_na_candidate(r):
                updates.append({"id": r["id"], "fields": {F_ACTIVITY_STATUS: AS_NOT_APPLICABLE}})
        elif status != "Inactive" and is_na_candidate(r):
            updates.append({"id": r["id"], "fields": {F_ACTIVITY_STATUS: AS_NOT_APPLICABLE,
                                                       F_STATUS: "N/A"}})
    return updates


def fetch_static_na_candidates():
    """Records static_na_updates() may settle, read across the whole table."""
    status, activity = _field_name(F_STATUS), _field_name(F_ACTIVITY_STATUS)
    # The Type options as ", a, b,", so each is matched by its whole name.
    types = f'", " & LOWER({{{_field_name(F_TYPE)}}} & "") & ","'
    # Only the finished types: at least one Type, and with each finished one
    # taken out, nothing is left. A Document with any other type beside it is
    # scored by the queue, so it is not fetched here, where static_na_updates()
    # would only skip it. A book with no Type is finished too, read across the
    # whole table rather than only the books sweep's first page.
    formats = f'", " & LOWER(ARRAYJOIN({{{_field_name(F_FORMATS)}}}, ", ")) & ","'
    book = f'AND({{{_field_name(F_TYPE)}}} & "" = "", FIND(", books,", {formats}))'
    rest = types
    for n in sorted(FINISHED_TYPES):
        rest = f'SUBSTITUTE({rest}, ", {n},", ",")'
    records, complete = at_get_all(LISTINGS_TABLE, {
        "fields[]": [F_LIVELINESS, F_ACTIVITY_STATUS, F_STATUS, F_FALSE_INACTIVE,
                     F_TYPE, F_FORMATS],
        "filterByFormula": (
        f'AND(OR(AND({{{_field_name(F_TYPE)}}} & "" != "", {rest} = ","), {book}),'
        f' NOT({{{_field_name(F_FALSE_INACTIVE)}}}),'
        f' OR({{{activity}}} = "", {{{activity}}} = "Unknown"),'
        f' {{{_field_name(F_LIVELINESS)}}} = BLANK(),'
        f' {{{status}}} != "Inactive")'
    )})
    if not complete:
        print("::warning::The list of finished and static listings was cut short; "
              "the rest are settled on a later run.")
    return records


def fetch_na_candidates():
    """
    Records that should be N/A, from the first page of the table only.

    One page of 100 against roughly 16,000 rows, which is where this rule used
    to live entirely. A report typed Document sat outside that page, never got
    looked at, and was scored Inactive by the ordinary run instead: the rule was
    right and simply never saw the record. The rule is now applied to every
    record as it is scored, in compute_liveliness(), which is where it belongs,
    because being a finished piece of work is a property of the record rather
    than of where it happens to fall in a listing.

    This stays as a sweep for records that never come up for scoring at all.
    """
    data = at_get(LISTINGS_TABLE, {
        "filterByFormula": (
            # A record a curator ruled on keeps the ruling, including one
            # restore_scored_wrong() wrote earlier in this same run.
            f'AND(NOT({{{_field_name(F_FALSE_INACTIVE)}}}),'
            f'    NOT(OR({{{_field_name(F_STATUS)}}} = "N/A",'
            f'           {{{_field_name(F_STATUS)}}} = "Inactive")))'
        ),
        "pageSize": 100,
    })
    return [r for r in data.get("records", []) if is_na_candidate(r)]


# Field name cache (Airtable formula filters use field names, not IDs)
_FIELD_NAME_MAP = {
    F_LAST_CHECK:      "Last timeliness check",
    F_STATUS:          "Status",
    F_ACTIVITY_STATUS: "Activity status",
    F_FALSE_INACTIVE:  "False inactive",
    # The curator addresses this same field by the same id in its own map and
    # queries the base by this name, so the pairing is read off working code
    # rather than guessed: lib/ctfg-airtable.mjs maps categories to
    # fldXGB674po9h9xtB, and server.js filters on ARRAYJOIN({Categories},"").
    # The Listings table also has a "Categories 2", which is a different field.
    F_CATEGORIES:      "Categories",
    # Read off the base's schema on 2026-11-10 (fld85Qsj7sU56liv9, fldbzhgtmZEjH7yaK).
    F_TYPE:            "Type",
    F_LIVELINESS:      "Liveliness score",
    # Read off the base's schema on 2026-11-12 (fldSJjJ4rbDBS8849, links to the
    # Format table, whose primary field is Name).
    F_FORMATS:         "Formats",
    # Read off the base's schema on 2026-12-18.
    F_NEW_LAUNCH:      "New launch?",
    F_LAUNCHED:        "Launch date",
    F_BREAKDOWN:       "Score breakdown",
    # Read off the base's schema on 2026-12-27 (links to tblA2kMNiugYaeM5t).
    F_NETWORKS:        "Networks",
    # Read off the base's schema on 2026-12-29.
    F_INTERNAL_TAGS:   "Internal Tags",
}

def _field_name(fid):
    return _FIELD_NAME_MAP.get(fid, fid)


# ── Scoring ───────────────────────────────────────────────────────────────────
#
# How a project is judged lives in the `liveliness` package, which is published
# on its own so anyone can read it, run it and argue with it. This file is the
# part that is specific to the Field Guide: which records come up for scoring,
# where their URLs are stored, and what happens to a verdict once it exists.
#
# The two used to be one file. Keeping them one file meant the only way to show
# somebody the algorithm was to show them the base it reads, so the split is
# what makes the method publishable at all. Nothing else changed: the scoring
# is the same code, and the same records score the same way.

from liveliness import (
    GitHubRateLimited,
    Project,
    close_browser,
    score_project,
    score_to_status,
    set_logger,
)
# The package does not re-export these; they come from core. The labels name
# the last-resort signals, which the package never lets set Status Active.
from liveliness.core import (
    CLOSURE_SOURCE_WORDING,
    SITEMAP_BUILD_LABEL,
    SITEMAP_LABEL,
    WAYBACK_LABEL,
)
LAST_RESORT_LABELS = (SITEMAP_LABEL, SITEMAP_BUILD_LABEL, WAYBACK_LABEL)

# The library says nothing unless asked. This run wants the commentary.
set_logger(print)


class LinksApiDown(requests.RequestException):
    """The Links API failed a read after its retries. Every later record would fail the same
    way and spend its own retries, so the run stops."""


def fetch_links_for_record(listing_id):
    """
    URL and type for each link filed on the listing, from the site's Links API.

    This is the one thing the scoring needs that is not on the record itself,
    and resolving it is storage work, so it happens here rather than in the
    library. Capped at LINKS_CAP to stay inside the per-record time budget.
    A read that fails after its retries raises, which leaves the record in the
    queue instead of scoring it without its links.
    """
    try:
        r = _at_request("GET", LINKS_API, label="links api", timeout=10, max_wait=LINKS_MAX_WAIT_S,
                        headers={"Authorization": f"Bearer {LINKS_API_TOKEN}"},
                        # A share-link submission has no Type until a curator approves it.
                        params={"listing": listing_id, "typed": "1", "limit": LINKS_FETCH})
        r.raise_for_status()
    except requests.RequestException as e:
        raise LinksApiDown(f"the Links API failed ({type(e).__name__}: {e})") from e
    links = [{"url": l["link"], "type": l.get("type") or ""}
             for l in r.json().get("links", []) if l.get("link")]
    # Stable sort: social accounts first, each group in the API's order.
    links.sort(key=lambda l: l["type"] not in SOCIAL_LINK_TYPES)
    return links[:LINKS_CAP]


def check_links_api():
    """
    One read before the batch. A token or configuration fault answers the same
    for every record, so it stops the run here instead of costing each of the
    200 records its retries.
    """
    try:
        r = _at_request("GET", LINKS_API, label="links api", params={"limit": 1},
                        headers={"Authorization": f"Bearer {LINKS_API_TOKEN}"})
    except requests.RequestException as e:
        sys.exit(f"Error: the Links API at {LINKS_API} did not answer ({type(e).__name__})")
    if r.status_code != 200:
        sys.exit(f"Error: the Links API at {LINKS_API} answered {r.status_code}: {r.text[:200]}")


def launch_date_of(rec):
    """The Launch date column, or the submission date when the column is empty
    or holds something other than a date, such as a formula error."""
    value = rec.get("fields", {}).get(F_LAUNCHED)
    if isinstance(value, str):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return value
        except ValueError:
            pass
    return rec.get("createdTime")


def project_from_record(rec):
    """One Airtable row as the thing the scorer actually judges."""
    f = rec.get("fields", {})
    return Project(
        name=f.get(F_NAME, rec["id"]),
        website=f.get(F_WEBSITE),
        repo=f.get(F_GITHUB),
        feeds=list(filter(None, [f.get(F_BLOG_1), f.get(F_BLOG_2)])),
        links=fetch_links_for_record(rec["id"]),
        types=type_names(rec),
        formats=[get_format_names().get(fid, "") for fid in (f.get(F_FORMATS) or [])],
        launch_flag=f.get(F_NEW_LAUNCH),
        added=launch_date_of(rec),
    )


def compute_liveliness(rec, started=None):
    """
    Score one Airtable record.

    started is when the record's RECORD_TIME_BUDGET_S alarm was armed. The
    scorer gets what is left of it, less PARENT_MARGIN_S for the parent lookup an Unknown result goes on to,
    so its sitemap and Wayback Machine checks (which run last) stop before the
    alarm does. Without a budget they take their own 40 seconds however much
    of the record's time has gone, and a record the alarm stops is written
    with no score and no breakdown.
    """
    if started is None:
        started = time.monotonic()
    project = project_from_record(rec)
    left = RECORD_TIME_BUDGET_S - PARENT_MARGIN_S - (time.monotonic() - started)
    # The scorer keeps its own 40-second cap on the sitemap and Wayback Machine
    # checks (liveliness PR "Keep the 40-second cap on the last resorts"), so
    # the budget only cuts them shorter, never longer.
    result = score_project(project, budget_s=max(left, MIN_SCORER_BUDGET_S))
    return settle_unknown(rec, apply_finished_rule(rec, result))


def strongest_is_last_resort(breakdown):
    """True when the breakdown's strongest signal is the sitemap or the Wayback Machine."""
    for line in (breakdown or "").split("\n"):
        if line.startswith("Strongest signal: "):
            return line[len("Strongest signal: "):].startswith(LAST_RESORT_LABELS)
    return False


def apply_finished_rule(rec, result):
    """
    The package's finished-work N/A, held to this base's rule. The package
    knows its own list of ongoing types, which lags the live Type field; a
    listing is finished here only when is_na_candidate() says so. Otherwise
    the N/A and the line explaining it go, and the score stands on its own.
    """
    if not result or result.get("status") != "N/A" or is_na_candidate(rec):
        return result
    lines = [l for l in (result.get("breakdown") or "").split("\n")
             if FINISHED_MARKER not in l]
    # The Status the score earns. Inactive needs evidence the package checks:
    # the site is gone or the page says it closed. The N/A skipped the first
    # check, so only the page's own closure keeps Inactive here.
    score = result.get("score")
    status = score_to_status(score) if score is not None else None
    # Inactive stands only on the package's own closure evidence: the page
    # saying the project has finished.
    if status == "Inactive" and CLOSURE_SOURCE_WORDING not in (result.get("breakdown") or ""):
        status = None
    # The two holds the package applies on its own path, which the N/A skipped:
    # no Active from a sitemap or Wayback Machine date alone, and no Status at
    # all for a listing that redirects to its shutdown notice, unless the page
    # itself says the project closed.
    if status == "Active" and strongest_is_last_resort(result.get("breakdown")):
        status = None
    if (result.get("notice_url") and status in ("Active", "Inactive")
            and CLOSURE_SOURCE_WORDING not in (result.get("breakdown") or "")):
        status = None
    out = dict(result, status=status, breakdown="\n".join(lines))
    adjudication = result.get("adjudication")
    if adjudication:
        out["adjudication"] = dict(
            adjudication, status=status,
            reasons=[l for l in (adjudication.get("reasons") or [])
                     if FINISHED_MARKER not in l])
    return out


# ── What this directory does with an Unknown ──────────────────────────────────
#
# The package reports Unknown when it found nothing dated, and stops there. Two
# things this base knows and the package does not can still settle the record.
#
# A finished piece of work (is_na_candidate: typed only Document, or a book
# with no Type) is not something that runs, so asking how recently it moved is
# the wrong question. It becomes AS_NOT_APPLICABLE, and only when the scorer
# found nothing. A Document beside any other Type is left as Unknown.
#
# Anything else with a parent organization takes the parent's score, said so
# in the breakdown. A project is usually as alive as the organization running
# it, and the parent is the better-documented of the two far more often than
# the reverse.

# The Internal Tags option that marks a score borrowed from a parent. It is
# written with typecast, in a PATCH of its own (write_tags), so Airtable adds the
# option the first time it is used and nobody has to create it by hand.
TAG_PARENT_SCORE = "score from parent"
# Marks a listing the run took out of the Decade-Plus Club, so
# return_live_to_club() can put it back if it turns out to be running.
TAG_LEFT_CLUB = "left Decade-Plus Club"

# Has to exist as an option of the Activity status single select. The write is
# not typecast, so an unknown option fails the record's PATCH. main() checks the
# field once at startup and, if the option is missing, leaves these records
# Unknown rather than writing a value Airtable would refuse.
AS_NOT_APPLICABLE = "Not Applicable"
NOT_APPLICABLE_READY = False


# Only a parent that looks to be running lends its score. A parent that looks
# stale is no evidence about its project either way, and lending its low score
# would mark a listing inactive on somebody else's evidence.
LENDING_BANDS = ("Active", "Likely Active")
PARENTS_READ = 3
# A parent's score older than this is not current enough to lend to anyone.
PARENT_MAX_AGE_DAYS = 180

UNKNOWN_SENTENCE = "Reported as Unknown rather than scored."
# A breakdown line that carries points, as the package writes them: "(+5)",
# "(-50, because ...)", "(no change, ...)", or a base score such as "(70)".
POINTS_LINE = re.compile(r"\((?:[+\-]?\d|no change,)")
FINISHED_MARKER  = "finished piece of work"
# A borrowed score is recognized on a parent by TAG_PARENT_SCORE, or, for
# records written before the tag existed, by this sentence in the breakdown.
# Changing the sentence without also matching the old one would let those
# older scores be borrowed twice.
PARENT_SENTENCE  = "so this listing takes its score from its parent organization"

PARENT_FIELDS = [F_NAME, F_LIVELINESS, F_ACTIVITY_STATUS, F_STATUS, F_FALSE_INACTIVE,
                 F_BREAKDOWN, F_LAST_CHECK, F_CATEGORIES, F_INTERNAL_TAGS]
# One try with a short timeout, inside the record's time budget. A parent that
# cannot be read costs the child nothing but the borrowed score.
PARENT_TIMEOUT_S = 8
_parent_cache = {}
_parent_fetch_warned = set()


_schema_cache = None


def _base_schema():
    """
    The base's schema, read once per run. Needs the token's schema.bases:read
    scope. Raises on failure, and a failed read is tried again next call.
    """
    global _schema_cache
    if _schema_cache is None:
        api, base_id = AT_BASE.rsplit("/", 1)
        r = _at_request("GET", f"{api}/meta/bases/{base_id}/tables")
        r.raise_for_status()
        _schema_cache = r.json()
    return _schema_cache


def _field_choices(field_id):
    """The option names of one select field, from the base's schema."""
    for table in _base_schema().get("tables", []):
        for field in table.get("fields", []):
            if field.get("id") == field_id:
                return [c.get("name") for c in (field.get("options") or {}).get("choices", [])]
    return []


def check_not_applicable_option():
    """
    True when the Activity status field offers AS_NOT_APPLICABLE. Anything
    that stops the check counts as missing.
    """
    try:
        return AS_NOT_APPLICABLE in _field_choices(F_ACTIVITY_STATUS)
    except Exception as e:
        print(f"  Warning: could not read the Activity status options ({e}).", file=sys.stderr)
    return False


# Internal Tags option names a rewritten tag list cannot carry safely: an empty
# name, or a name two options share. A typecast write sends names, and Airtable
# would map those to one option, or a new one, rather than the one the record
# holds. None until read; an unreadable schema reads as "unknown".
_ambiguous_tags = None
_AMBIGUOUS_UNKNOWN = object()


def ambiguous_tag_names():
    """The Internal Tags names that are empty or shared by two options."""
    global _ambiguous_tags
    if _ambiguous_tags is None:
        try:
            names = [(n or "").strip() for n in _field_choices(F_INTERNAL_TAGS)]
            _ambiguous_tags = {n for n in names if not n or names.count(n) > 1}
        except Exception as e:
            print(f"::warning::Could not read the Internal Tags options ({type(e).__name__}); "
                  f"no tag list is rewritten this run.")
            _ambiguous_tags = _AMBIGUOUS_UNKNOWN
    return _ambiguous_tags


def tags_writable(tags, record_id):
    """
    True when a rewritten tag list for record_id is safe to write. A list that
    carries an ambiguous name, or any list while the options are unknown, is
    skipped with a warning; the borrowed-score sentence in the breakdown still
    marks the score.
    """
    ambiguous = ambiguous_tag_names()
    if ambiguous is _AMBIGUOUS_UNKNOWN:
        bad = ["(options unknown)"]
    else:
        bad = [n for n in (tags or []) if (str(_select_name(n) or "").strip() in ambiguous)]
    if bad:
        print(f"::warning::Internal Tags on {record_id} left as they are: the list carries "
              f"{', '.join(repr(b) for b in bad)}, which a rewrite cannot keep safely.")
        return False
    return True


# 429, 5xx and a timeout are Airtable being busy, and the next child asks again.
# A parent absent from a 200 answer is not there. The statuses below say the
# request itself will not work this run, though the parent may well be there:
# a 404 from the list endpoint means the table or base is missing, not the
# record. Cached, so the next child does not ask again, but counted as busy: a
# listing holding a borrowed score keeps it rather than losing it.
PARENT_UNREADABLE = {403, 404, 422}
# Statuses that will not pass on their own: the token is wrong or was rotated.
# Not busy, so no record waits on them, and reported as an error.
PARENT_AUTH_FAILURES = {401}
# Parent ids whose last read failed for a reason that will not pass this run.
_parent_failed_hard = set()
# Parent ids refused with a PARENT_UNREADABLE status this run.
_parent_unreadable = set()
# Set when a parent lookup is refused with a PARENT_UNREADABLE status. That is
# a configuration fault (the token's scope or a malformed request), not load,
# so the listings defer but the run ends red rather than deferring for good.
PARENT_CONFIG_FAULT = False


def _warn_parent_lookup(status, config_fault=True):
    """
    Report a failed parent lookup once per status. Only a per-record lookup's
    refusal is a configuration fault: a refused 50-id prefetch may be the
    request's own size or shape.
    """
    global PARENT_CONFIG_FAULT
    fault = status in PARENT_UNREADABLE and config_fault
    if fault:
        PARENT_CONFIG_FAULT = True
    # Keyed by the fault too, so a prefetch warning does not hide the error a
    # per-record refusal raises afterwards.
    if (status, fault) not in _parent_fetch_warned:
        _parent_fetch_warned.add((status, fault))
        level = "error" if status in PARENT_AUTH_FAILURES or fault else "warning"
        print(f"::{level}::Parent organization lookups are failing with HTTP {status}, "
              f"so listings are not borrowing a parent's score.")


def fetch_parents(record_ids, cache_refusals=True):
    """
    Read the fields parent_lookup() uses for every listed parent not yet in the
    cache, in one request.

    The list endpoint, because the single-record one refuses fields[] with a
    422. One try with a short timeout rather than _at_request's retries: its
    backoff and a 30-second Retry-After would spend the record's whole time
    budget on a score the child can do without.
    """
    wanted = [r for r in record_ids if r not in _parent_cache]
    for rid in [r for r in wanted if not re.fullmatch(r"rec[A-Za-z0-9]{14}", str(r))]:
        _parent_cache[rid] = None
    wanted = [r for r in wanted if r not in _parent_cache and r not in _parent_failed_hard
              and r not in _parent_unreadable]
    if not wanted:
        return
    formula = "OR(%s)" % ",".join("RECORD_ID()='%s'" % r for r in wanted)
    params = ([("returnFieldsByFieldId", "true"), ("pageSize", str(len(wanted))),
               ("filterByFormula", formula)]
              + [("fields[]", f) for f in PARENT_FIELDS])
    try:
        r = requests.get(f"{AT_BASE}/{LISTINGS_TABLE}", headers=AT_HEADERS,
                         params=params, timeout=PARENT_TIMEOUT_S)
    except requests.RequestException as e:
        # Not cached: the next child with these parents may reach them.
        print(f"    parent   → could not be read ({type(e).__name__}); not used")
        return
    if r.status_code != 200:
        _warn_parent_lookup(r.status_code, config_fault=cache_refusals)
        if r.status_code in PARENT_AUTH_FAILURES:
            _parent_failed_hard.update(wanted)
        elif r.status_code in PARENT_UNREADABLE and cache_refusals:
            _parent_unreadable.update(wanted)
        return
    try:
        found = {rec.get("id"): rec for rec in r.json().get("records", [])}
    except ValueError:
        # A 200 whose body is not JSON. Not cached, as for any failed read:
        # the child loses the borrowed score this run and nothing else.
        print("    parent   → the answer could not be read; not used")
        return
    for rid in wanted:
        _parent_cache[rid] = found.get(rid)


PREFETCH_CHUNK = 50


def prefetch_parents(records):
    """
    Read the parents a batch may use, PREFETCH_CHUNK to a request. Only a
    listing that holds no score of its own (Activity status empty or Unknown)
    or a borrowed one is likely to need its parent; any other listing that
    comes out Unknown reads its parents on its own lookup.
    """
    ids = []
    for r in records:
        band = _select_name(r.get("fields", {}).get(F_ACTIVITY_STATUS))
        if band not in (None, "", "Unknown") and not borrowed_before(r):
            continue
        for pid in parent_ids(r):
            if pid not in ids:
                ids.append(pid)
    ids = [p for p in ids if p not in _parent_cache]
    for i in range(0, len(ids), PREFETCH_CHUNK):
        if i:
            time.sleep(0.25)   # Airtable allows 5 requests a second per base
        # A refusal of a 50-id request may be the request's own size or
        # shape, which says nothing about any one parent, so it is not cached:
        # each child's own lookup asks again for its parents alone.
        fetch_parents(ids[i : i + PREFETCH_CHUNK], cache_refusals=False)


def remember_scored(rec, fields):
    """
    Keep the parent cache in step with a record scored on this run, so a later
    child borrows the new verdict rather than the one fetched before it. A
    record that timed out has no new verdict, so it is dropped and read again.
    """
    if fields is None or F_LIVELINESS not in fields:
        _parent_cache.pop(rec["id"], None)
        return
    own = rec.get("fields", {})
    merged = {k: own[k] for k in PARENT_FIELDS if k in own}
    merged.update({k: v for k, v in fields.items() if k in PARENT_FIELDS})
    _parent_cache[rec["id"]] = {"id": rec["id"], "fields": merged}


def cache_after_write(rec, fields, result, new_tags, tags_written, no_write):
    """
    Refresh the parent cache after a record is written. The cache holds the
    tags Airtable now has: the new ones once written, or under --no-write,
    where the run stands in for Airtable. One exception: a record that earned
    its own score is cached without the borrowed-score tag even when removing
    it failed, because its score is real and its children may borrow it this
    run. The next run tries the tag removal again.
    """
    if result and new_tags is not None and (
            tags_written or no_write or not result.get("borrowed")):
        remember_scored(rec, dict(fields, **{F_INTERNAL_TAGS: new_tags}))
    else:
        remember_scored(rec, fields if result else None)


def tags_after(existing, borrowed):
    """
    The record's Internal Tags with TAG_PARENT_SCORE added when its score was
    borrowed and removed when it was not, or None when nothing changes.
    """
    tags = [_select_name(x) for x in (existing or [])]
    if borrowed and TAG_PARENT_SCORE not in tags:
        return tags + [TAG_PARENT_SCORE]
    if not borrowed and TAG_PARENT_SCORE in tags:
        return [x for x in tags if x != TAG_PARENT_SCORE]
    return None


def tags_for(rec, result):
    """
    The Internal Tags to write for this run's result, or None to leave them.

    A new verdict sets or clears TAG_PARENT_SCORE. A timed-out record keeps its
    old score, so it keeps its tag, and a record borrowed before the tag existed
    gets it now: the timeout clears the breakdown that was its only marker.
    """
    f = rec.get("fields", {})
    if result:
        return tags_after(f.get(F_INTERNAL_TAGS), bool(result.get("borrowed")))
    if PARENT_SENTENCE in (f.get(F_BREAKDOWN) or ""):
        return tags_after(f.get(F_INTERNAL_TAGS), True)
    return None


FRESH_LAUNCH_LINE = "Launched in the last 90 days"
# The scorer's words when a launch's site doesn't answer.
SITE_DOWN_LAUNCH  = "its website no longer answers"
# Words that mark an Inactive a closure ruling or a curator wrote.
NOT_SCORER_INACTIVE = ("it has finished", "curator reviewed")


def _scorer_found_site_down(breakdown):
    """True when the breakdown is the scorer's site-down verdict on a launch,
    and not a closure ruling or curator note that kept that sentence."""
    text = str(breakdown or "")
    return SITE_DOWN_LAUNCH in text and not any(m in text for m in NOT_SCORER_INACTIVE)


def _in_launch_window(rec, days=None):
    """True for a flagged launch whose Launch date is in its first `days`
    (FRESH_LAUNCH_DAYS unless given)."""
    f = (rec or {}).get("fields", {})
    if not str(f.get(F_NEW_LAUNCH) or "").strip():
        return False
    try:
        when = datetime.fromisoformat(str(launch_date_of(rec)).replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).days <= (days or FRESH_LAUNCH_DAYS)


def result_fields(result, today, rec=None):
    """The Airtable fields one scored result writes."""
    fields = {
        F_LAST_CHECK:      today,
        F_LIVELINESS:      result["score"],
        F_ACTIVITY_STATUS: result["activity_status"],
        F_BREAKDOWN:       result["breakdown"],
    }
    if result["last_activity_date"]:
        fields[F_LAST_ACTIVITY] = result["last_activity_date"]
    # Status only where the reading is unambiguous. score_to_status()
    # returns a value at 70 and above or under 20 and None in between,
    # so a Likely Active or Possibly Inactive listing keeps whatever a
    # curator put there. Held back until the scoring had been checked
    # against edge cases; released 2026-09-15.
    #
    # Writing Inactive is one-way: is_excluded() skips a record whose
    # Status is Inactive, so it leaves the queue and nothing re-scores
    # it. A wrong one stays wrong with nothing to correct it.
    # A borrowed score and Not Applicable write no Status: any Status sync
    # waits until the scoring is solid.
    status = result["status"]
    if status:
        fields[F_STATUS] = status
    # A launch back from the scorer's site-down Inactive whose site now
    # answers, but which lands below Active, drops that Inactive too.
    elif (rec is not None and rec.get("fields", {}).get(F_STATUS) == "Inactive"
            and _in_launch_window(rec) and result.get("score") is not None
            and result["score"] >= 20 and not result.get("borrowed")
            and result.get("activity_status") != AS_NOT_APPLICABLE):
        fields[F_STATUS] = None
    # An Active that only the 90-day launch score set ends with that score.
    elif (rec is not None and result.get("score") is not None
            and not result.get("borrowed")
            and result.get("activity_status") != AS_NOT_APPLICABLE):
        f = rec.get("fields", {})
        # The breakdown names the launch score, unless a timed-out run blanked
        # it; then a launch past its window still holding 100 says the same.
        launch_set = (FRESH_LAUNCH_LINE in str(f.get(F_BREAKDOWN) or "")
                      or (not str(f.get(F_BREAKDOWN) or "").strip()
                          and f.get(F_LIVELINESS) == 100
                          and _in_launch_window(rec, RECENT_LAUNCH_DAYS)
                          and not _in_launch_window(rec)))
        if (f.get(F_STATUS) == "Active" and launch_set
                and FRESH_LAUNCH_LINE not in str(result.get("breakdown") or "")):
            fields[F_STATUS] = None
    return fields


def _at_once(method, url, **kwargs):
    """
    One Airtable call, one try, a short timeout. For the tag calls, which run
    outside the record's time budget: _at_request's retries and a 30-second
    Retry-After there could hold the whole run over a tag the breakdown
    sentence already stands in for.
    """
    return requests.request(method, url, headers=AT_HEADERS,
                            timeout=PARENT_TIMEOUT_S, **kwargs)


def _read_once(table, record_id):
    r = _at_once("GET", f"{AT_BASE}/{table}/{record_id}",
                 params={"returnFieldsByFieldId": "true"})
    return r.json() if r.status_code == 200 else None


def refresh_tags(record_id, new_tags, rec, read=None):
    """
    new_tags worked out again from the tags the record holds now, or None when
    they already say the right thing.

    The batch was read at the start of the run, which can be long before this
    record is written, and a curator may have tagged it since. Reading the
    record again here keeps their tag. If the read fails, the run falls back
    to the tags it read at the start.
    """
    read = read or _read_once
    try:
        live = read(LISTINGS_TABLE, record_id)
    except (requests.RequestException, ValueError):
        live = None
    current = (live or rec).get("fields", {}).get(F_INTERNAL_TAGS)
    return tags_after(current, TAG_PARENT_SCORE in new_tags)


def write_tags(record_id, tags):
    """
    Write one record's Internal Tags, typecast so a missing option is created.

    Kept apart from the scoring PATCH, which is not typecast: there an unknown
    Activity status option has to fail rather than appear. The write replaces
    the whole list, so refresh_tags() reads the record again just before, and a
    tag a curator adds in the moment between that read and this write is lost.
    """
    if not tags_writable(tags, record_id):
        return False
    r = _at_once("PATCH", f"{AT_BASE}/{LISTINGS_TABLE}", json={
        "records": [{"id": record_id, "fields": {F_INTERNAL_TAGS: tags}}],
        "typecast": True,
    })
    r.raise_for_status()
    return r.json()


def _select_name(value):
    return value.get("name") if isinstance(value, dict) else value


def _usable_parent(f, today):
    """Why this parent's score cannot be lent, or None when it can."""
    if f.get(F_LIVELINESS) is None:
        return "no score of its own"
    # A check that ran out of time still advances Last timeliness check, and
    # clears the breakdown while leaving the old score in place. The date alone
    # would then make an old score look current, so an empty breakdown means
    # the last check did not produce this score.
    if not (f.get(F_BREAKDOWN) or "").strip():
        return "its last check did not finish"
    if _select_name(f.get(F_ACTIVITY_STATUS)) not in LENDING_BANDS:
        return "activity status %s" % (_select_name(f.get(F_ACTIVITY_STATUS)) or "empty")
    if _select_name(f.get(F_STATUS)) in ("Inactive", "N/A"):
        return "status %s" % _select_name(f.get(F_STATUS))
    if f.get(F_FALSE_INACTIVE):
        return "exempted by a curator"
    if borrowed_before({"fields": f}):
        return "its score is borrowed from its own parent"
    slugs = get_category_slugs()
    if any(slugs.get(c, "") == "graveyard" for c in (f.get(F_CATEGORIES) or [])):
        return "in the graveyard"
    try:
        checked = datetime.strptime(str(f.get(F_LAST_CHECK) or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return "never checked"
    if (today - checked).days > PARENT_MAX_AGE_DAYS:
        return "last checked over %d days ago" % PARENT_MAX_AGE_DAYS
    return None


class ParentUnavailable(Exception):
    """A parent could not be read this time, though it may be next time."""


class ParentRefused(Exception):
    """A parent could not be read for a reason that will not pass this run."""


def _cached_parent(pid):
    if pid in _parent_failed_hard:
        raise ParentRefused(pid)
    if pid in _parent_unreadable or pid not in _parent_cache:
        raise ParentUnavailable(pid)
    return _parent_cache[pid]


def deferred_fields(today):
    """
    What a run writes for a record it defers on a busy parent lookup: the
    check stamp alone. The borrowed score, breakdown and tag stay, and the
    stamp sends the record to the back of the queue, so it comes round again
    on the normal cycle instead of on every run.
    """
    return {F_LAST_CHECK: today}


def parent_ids(rec):
    """The first PARENTS_READ parents a record names, less empty entries and itself."""
    named = [p if isinstance(p, str) else (p or {}).get("id")
             for p in (rec.get("fields", {}).get(F_PARENTS) or [])]
    return [p for p in named if p and p != rec.get("id")][:PARENTS_READ]


def parent_lookup(rec, get_record=None, today=None):
    """
    ((score, activity status, parent name) or None, busy).

    busy is True when no parent lent a score and at least one could not be
    read: a timeout, a 429, a 5xx, or a 403, 404 or 422 on this record's own
    lookup. A parent absent from a 200 answer is not there, which is an
    answer, not busy.

    One level only: a parent whose own score was borrowed is passed over, so
    nothing travels further than one step, and a record listed as its own
    parent is ignored, so nothing loops. A parent that is retired, in the
    graveyard, exempted by a curator, or not checked in PARENT_MAX_AGE_DAYS has
    no score worth lending.
    """
    today = today or datetime.now(timezone.utc).date()
    ids = parent_ids(rec)
    if get_record is None:
        fetch_parents(ids)
        get_record = _cached_parent
    best, busy = None, False
    # The parent this listing borrowed from last time, by the name its
    # breakdown gives. If that parent is read fine and no longer lends, the
    # borrowed score has lost its source, and another parent failing to read
    # is no reason to keep it.
    lender = borrowed_from(rec)
    lender_seen = False
    for pid in ids:
        # Only a failed read is caught. RecordTimeout, the record's time
        # budget running out, has to reach the loop in main().
        try:
            parent = get_record(pid)
        except ParentRefused:
            print(f"    parent   → {pid} could not be read (access refused); not used")
            continue
        except (requests.RequestException, ValueError, ParentUnavailable) as e:
            print(f"    parent   → {pid} could not be read ({type(e).__name__}); not used")
            busy = True
            continue
        if not parent:
            continue
        f = parent.get("fields", {})
        if lender and (f.get(F_NAME) or pid) == lender:
            lender_seen = True
        why_not = _usable_parent(f, today)
        if why_not:
            print(f"    parent   → {f.get(F_NAME) or pid}: not used, {why_not}")
            continue
        score = f[F_LIVELINESS]
        if best is None or score > best[0]:
            # The parent's own band, the one that passed the lending check.
            best = (score, _select_name(f[F_ACTIVITY_STATUS]), f.get(F_NAME) or pid)
    return best, busy and best is None and not lender_seen


def borrowed_before(rec):
    """True when the score this record holds now was borrowed from a parent."""
    f = rec.get("fields", {})
    return (TAG_PARENT_SCORE in [_select_name(x) for x in (f.get(F_INTERNAL_TAGS) or [])]
            or PARENT_SENTENCE in (f.get(F_BREAKDOWN) or ""))


def _reasons_without_unknown(breakdown):
    """The breakdown's lines, less the closing line that says it was Unknown."""
    lines = [l for l in (breakdown or "").split("\n") if l]
    if lines and lines[-1].endswith(UNKNOWN_SENTENCE):
        lines.pop()
    return lines


def _settled(result, **changes):
    """
    result with changes, and no page queued for a reading.

    Used for Not Applicable. A reading rules on the listing's own page, and
    apply_adjudications.py would then write a score and breakdown built from
    that page's reasons over the Not Applicable. A borrowed score is not
    settled this way: see settle_unknown().
    """
    return dict(result, adjudication=None, **changes)


def settle_unknown(rec, result, get_record=None, not_applicable=None, today=None):
    """The scorer's result, with an Unknown settled where this base can settle it."""
    if not result:
        return result
    if not_applicable is None:
        not_applicable = NOT_APPLICABLE_READY

    # A finished piece of work gets no score and no band, whatever the package
    # found, and Status is left alone. The queue skips these; this is for a
    # --records run that names one. Without the option, nothing is written.
    if is_na_candidate(rec):
        if not not_applicable:
            return dict(result, leave_alone=True)
        # The package's reasons without its score: the base-score line, each
        # adjustment with its points and the Total line go, because finished
        # work carries no score. The package's finished-work line stays, or
        # this one stands in for it.
        lines = [l for l in _reasons_without_unknown(result["breakdown"])
                 if not l.startswith("Total:") and not POINTS_LINE.search(l)]
        if not any(FINISHED_MARKER in l for l in lines):
            lines.append("This listing is a %s rather than something that runs, so how "
                         "recently it changed does not apply, and it is recorded as %s."
                         % (FINISHED_MARKER, AS_NOT_APPLICABLE))
        # Status is left alone, as everywhere Not Applicable is written: the
        # package's N/A is not written to Status from here.
        return _settled(result, activity_status=AS_NOT_APPLICABLE, status=None, score=None,
                        last_activity_date=None, breakdown="\n".join(lines))

    if result.get("activity_status") != "Unknown":
        return result

    # A listing whose address now redirects to its own shutdown notice is
    # Unknown on purpose: the parent organization is usually the one still
    # busy after the product ended, so its score is no evidence about this one.
    if result.get("notice_url"):
        return result

    found, busy = parent_lookup(rec, get_record, today)
    if found:
        score, band, name = found
        # The child's own itemized lines add up to a different total, so they
        # go. The package's single line survives only when it gives a reason
        # the parent line does not, such as there being nothing to check, and
        # never when it carries points of its own.
        own = _reasons_without_unknown(result["breakdown"])
        lines = ([own[0]] if len(own) == 1 and "dated" not in own[0]
                 and not POINTS_LINE.search(own[0]) else [])
        lines.append("Nothing on this listing could be dated, %s, %s, which scores %g"
                     % (PARENT_SENTENCE, name, score))
        lines.append("Total: %g out of 100 - %s" % (score, band))
        # Status is not inherited. A parent's verdict is not firm enough to
        # mark this listing Active, still less to retire it, and the package
        # only leaves Status empty on an Unknown that is not finished work.
        #
        # The child's page stays queued for a reading. The parent's score says
        # nothing about whether this listing's own page announces that it has
        # shut down, and a closure a person accepts from that reading has to
        # outrank the borrowed score. A page the rules could read as closed
        # never gets here: the scorer caps it and does not report Unknown.
        adjudication = result.get("adjudication")
        if adjudication:
            # score and activity_status describe what the record carries
            # once this run writes, so the person reading the review sees
            # the borrowed values a closure would replace.
            adjudication = dict(adjudication, borrowed_from=name,
                                score=score, activity_status=band)
        return dict(result, score=score, activity_status=band, status=None,
                    breakdown="\n".join(lines), borrowed=True, adjudication=adjudication)

    if busy and borrowed_before(rec):
        # Airtable was busy, so this run cannot tell whether the parent still
        # lends its score. Writing Unknown would wipe a score that is probably
        # still right, so main() keeps it and writes only the check stamp
        # (deferred_fields), and the record comes round on the next cycle.
        return dict(result, retry_parent=True)

    return result


# ── The queue of pages the rules could not settle ─────────────────────────────
#
# score_project() returns a candidate and decides nothing about it. Where that
# goes is this deployment's business, so the file lives here.

ADJUDICATION_DIR    = os.environ.get("ADJUDICATION_DIR", "adjudication")
ADJUDICATION_QUEUE  = os.path.join(ADJUDICATION_DIR, "queue.jsonl")


def written_values(fields):
    """
    What a run left on the record, carried on its queued page. A reading is
    stale only once the record holds something else: a later run that only
    moved the check date (a timeout, a busy-parent deferral) is not a new
    verdict.
    """
    return {"score": fields.get(F_LIVELINESS),
            "activity_status": _select_name(fields.get(F_ACTIVITY_STATUS)),
            "breakdown": fields.get(F_BREAKDOWN)}


def queued_entry(adjudication, fields, no_write):
    """
    A page for the queue, carrying what its run wrote. Under --no-write nothing
    was written, so written is None and staleness falls back to the check date.
    """
    return dict(adjudication, written=None if no_write else written_values(fields))


def write_scored(record_id, fields):
    """One record's scoring PATCH. A refused write costs that record only."""
    try:
        at_patch(LISTINGS_TABLE, [{"id": record_id, "fields": fields}])
        return True
    except requests.RequestException as e:
        print(f"    write    → {record_id} could not be written ({type(e).__name__}); "
              f"left in the queue")
        return False


def defer_record(rec, result, today, no_write):
    """
    A borrowed score Airtable was too busy to confirm: keep it, write only the
    check stamp, and still queue the listing's own page for a reading, since
    the parent's score says nothing about whether that page announces a
    closure. Returns (stamped, queued): whether the check stamp was written
    (always True under --no-write) and whether the page was queued.
    """
    stamped = True
    if not no_write:
        try:
            at_patch(LISTINGS_TABLE, [{"id": rec["id"], "fields": deferred_fields(today)}])
        except requests.RequestException as e:
            print(f"    stamp    → could not be written ({type(e).__name__})")
            stamped = False
    adjudication = result.get("adjudication")
    if not adjudication:
        return stamped, False
    held = written_values(rec.get("fields", {}))
    entry = dict(adjudication, score=held["score"],
                 activity_status=held["activity_status"], written=held)
    lender = borrowed_from(rec)
    if lender:
        entry["borrowed_from"] = lender
    return stamped, queue_adjudication(rec["id"], entry)


def borrowed_from(rec):
    """The parent a held borrowed score came from, as its breakdown names it."""
    if not borrowed_before(rec):
        return None
    m = re.search(re.escape(PARENT_SENTENCE) + r", (.+), which scores ",
                  rec.get("fields", {}).get(F_BREAKDOWN) or "")
    return m.group(1) if m else "its parent organization"


def queue_adjudication(record_id, entry):
    """
    Append one page to the queue the local reading pass works from.

    Appending, never rewriting: a run that is killed halfway keeps the rows it
    had already written, and two runs can queue into the same file. Duplicate
    record ids are expected, because the same listing comes round again on the
    next sweep, and the reading pass rules the newest row for an id and drops
    the rest, since an older row's page text is months stale.

    A queue that cannot be written is not a reason to fail a scoring run: the
    scores are already correct without it.
    """
    try:
        os.makedirs(ADJUDICATION_DIR, exist_ok=True)
        row = dict(entry, id=record_id,
                   queued=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        with open(ADJUDICATION_QUEUE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError as e:
        print(f"    queue    → could not write {ADJUDICATION_QUEUE} ({e.strerror})")
        return False


# ── Entry point ───────────────────────────────────────────────────────────────

# Hard wall-clock cap per record: even with capped downloads, a record with
# many slow URLs could otherwise eat the whole CI job.
RECORD_TIME_BUDGET_S = 120
# Time held back for the parent lookup after scoring, the only work left under
# the record's alarm (main() clears it before the Airtable write). The parents
# come in one batched read, usually already cached by prefetch_parents, with
# PARENT_TIMEOUT_S for the connect and again for the response, since requests
# applies its timeout to each separately. A server that trickles its body
# slower than that still meets the alarm.
PARENT_MARGIN_S = PARENT_TIMEOUT_S * 2
# The least the scorer gets. Never more than the time left: the budget only
# limits the sitemap and Wayback Machine checks, so a record whose link fetches
# used up its time skips those and still gets a score and breakdown from the
# rest, where running into the alarm would write neither.
MIN_SCORER_BUDGET_S = 1


class RecordTimeout(BaseException):
    # Not an Exception: the scoring package catches Exception in places, and
    # the per-record alarm has to reach main() through them.
    pass


def _record_timeout_handler(signum, frame):
    raise RecordTimeout()

def drop_waiting_flags(records):
    """
    The named records less any flagged Scored wrong. The restore at the start
    of a run handles those, and a --no-write run skips the restore, so
    scoring them here would write over the curator's flag.
    """
    kept = []
    for rec in records:
        if is_scored_wrong(rec.get("fields", {}).get(F_ACTIVITY_STATUS)):
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"  Skipping {name}: flagged Scored wrong, left for the restore.")
        else:
            kept.append(rec)
    return kept


def run_failed(crashed, rate_limited, failed, updates, deferred=()):
    """
    True when the run should end red: records crashed, GitHub ran out, more
    records failed than were written, or a parent lookup was refused for a
    configuration fault that will not pass on its own.
    """
    if PARENT_CONFIG_FAULT:
        print("\n✗ Parent organization lookups were refused (HTTP 403, 404 or 422). Listings "
              "holding a borrowed score kept it, but nothing can confirm those scores "
              "until the token or the request is fixed.")
    # Deferred records are not failures: they kept a score that is probably
    # right. They count only toward the records the run handled.
    handled = len(updates) + len(deferred)
    return bool(crashed or rate_limited or len(failed) > handled or PARENT_CONFIG_FAULT)


def order_parents_first(records):
    """
    The batch ordered so every record comes after its parents in the batch, at
    every level, so a parent is scored, and its cached result refreshed, before
    a child borrows from it. Otherwise the input order is kept, and a cycle of
    parent links falls back to it.
    """
    by_id = {r["id"]: r for r in records}
    out, done, visiting = [], set(), set()

    def visit(r):
        rid = r["id"]
        if rid in done or rid in visiting:
            return                          # placed already, or a cycle
        visiting.add(rid)
        for pid in parent_ids(r):
            if pid in by_id:
                visit(by_id[pid])
        visiting.discard(rid)
        done.add(rid)
        out.append(r)

    for r in records:
        visit(r)
    return out


def named_records(record_ids):
    """
    (records, all_flagged) for a --records run: the named records less any
    waiting for the restore, and whether every one fetched was such a flag.
    """
    fetched = fetch_by_ids(record_ids)
    records = drop_waiting_flags(fetched)
    return records, bool(fetched) and not records


def fetch_by_ids(record_ids):
    """
    Fetch specific records by ID (for targeted test runs).

    The list endpoint has no recordIds[] parameter and Airtable ignores query
    params it does not recognise, so asking that way returns the first page of
    the table: a run meant for two records scores and writes 100 unrelated
    listings instead. Fetch them one at a time.
    """
    records = []
    for rid in record_ids:
        rec = at_get_record(LISTINGS_TABLE, rid)
        if rec:
            records.append(rec)
        else:
            print(f"  Warning: record {rid} not found, skipping", file=sys.stderr)
    return records


def main():
    import argparse
    parser = argparse.ArgumentParser(description="CTFG timeliness checker")
    parser.add_argument("--records", nargs="+", metavar="recXXX",
                        help="Specific record IDs to check (skips normal batch queue)")
    # Scores everything and writes nothing. The queue file is still written,
    # which is the point: it is how a batch of real pages is collected for the
    # eval set without a run of the scorer landing on 200 live listings.
    parser.add_argument("--no-write", action="store_true",
                        help="Score and queue as normal, but send nothing to Airtable")
    args = parser.parse_args()

    if not LINKS_API_TOKEN:
        sys.exit("Error: set LINKS_API_TOKEN environment variable")
    check_links_api()

    if args.no_write:
        print("--no-write: nothing will be sent to Airtable. "
              "Pages the rules cannot settle are still queued.\n")

    global NOT_APPLICABLE_READY
    NOT_APPLICABLE_READY = check_not_applicable_option()
    if not NOT_APPLICABLE_READY:
        msg = (f'The Activity status field has no "{AS_NOT_APPLICABLE}" option, or it '
               f"could not be read. Listings that would be recorded as {AS_NOT_APPLICABLE} "
               f"stay Unknown on this run. Add the option to the field to turn this on.")
        print(f"::warning::{msg}")
        print(msg, file=sys.stderr)

    # Restore records a curator flagged as wrongly scored, before anything else
    restored = [] if args.no_write else restore_scored_wrong()
    if restored:
        print(f"Restoring {len(restored)} wrongly scored record(s)...")
        for name, stale_score in restored:
            was = "no score" if stale_score is None else f"scored {stale_score}"
            print(f"  {name} → Active, score {EXEMPT_SCORE} "
                  f"(was {was}; exempt from future checks)")
        print()

    # Mark books/document listings as N/A before the normal timeliness check
    if not args.no_write:
        sweep_books_na()

    # Settle the finished and static records the queue skips, once the
    # Activity status field can take the answer.
    # Not on a --records run, which is for looking at the listings named.
    if NOT_APPLICABLE_READY and not args.no_write and not args.records:
        sweep_static_na()

    if args.records:
        print(f"Fetching {len(args.records)} specified records...")
        records, all_flagged = named_records(args.records)
        if all_flagged:
            print("Every named record is flagged Scored wrong and waits for the restore. "
                  "Nothing to score.")
            sys.exit(0)
    else:
        print(f"Fetching next {BATCH_SIZE} projects to check...")
        records = fetch_batch()
    if not records:
        # Nothing to check is not a healthy state. Both queues are meant to
        # always have something: the never-checked pool, or failing that the
        # oldest-checked records due for a re-check. Coming up empty means the
        # queue is jammed, and exiting 0 would leave the scheduled run green
        # while nothing gets scored for weeks.
        if args.records:
            msg = "None of the specified record IDs could be fetched."
        else:
            msg = ("No eligible records found. The scoring queue is stalled. "
                   "Check fetch_batch() paging and the is_excluded() rules.")
        print(f"::error::{msg}")
        print(msg, file=sys.stderr)
        sys.exit(1)

    print(f"Got {len(records)} records.\n")
    today        = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    updates      = []
    queued       = 0
    failed       = []
    deferred     = []
    crashed      = []
    rate_limited = False
    links_down = False

    # Parents before their children, so a child borrows this run's verdict.
    records = order_parents_first(records)

    # Every parent the batch names, read before the clock starts on any one
    # record. The per-record lookup stays as the fallback for any it missed.
    prefetch_parents(records)

    signal.signal(signal.SIGALRM, _record_timeout_handler)

    for rec in records:
        signal.alarm(RECORD_TIME_BUDGET_S)
        started = time.monotonic()
        try:
            result = compute_liveliness(rec, started=started)
        except RecordTimeout:
            signal.alarm(0)
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"\n  [{name}] ✗ exceeded {RECORD_TIME_BUDGET_S}s budget — marking checked without a score")
            result = None
        except LinksApiDown as e:
            signal.alarm(0)
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"\n  [{name}] ✗ {e} — stopping the run")
            print(f"    This record and the {len(records) - records.index(rec) - 1} after it "
                  f"are left unstamped and stay at the head of the queue.")
            links_down = True
            break
        except requests.RequestException as e:
            signal.alarm(0)
            # The network gave out on this record after its retries. One record
            # is not worth the other thousand: it is left unstamped so it stays
            # in the queue, and the run carries on. Nothing is written for it,
            # deliberately, since a Last timeliness check with no score would
            # advance the queue past a record nobody actually checked.
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"\n  [{name}] ✗ network failed ({type(e).__name__}) — skipped, "
                  f"left in the queue")
            failed.append((rec["id"], name, type(e).__name__))
            continue
        except GitHubRateLimited as e:
            signal.alarm(0)
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"\n  [{name}] ✗ {e} — stopping the run")
            print(f"    This record and the {len(records) - records.index(rec) - 1} after it "
                  f"are left unstamped and stay at the head of the queue.")
            if not GITHUB_TOKEN:
                print("    No GITHUB_TOKEN was set, so this run had 60 calls/hour "
                      "instead of 5000. Export one and rerun.")
            rate_limited = True
            break
        except Exception as e:
            signal.alarm(0)
            # A bug, not the network: one record's page tripped something the
            # scorer did not expect. It is left unstamped and the run carries
            # on, then exits non-zero at the end so the failure is reported
            # instead of passing as a normal day.
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"\n  [{name}] ✗ scoring raised {type(e).__name__}: {e}")
            traceback.print_exc(file=sys.stdout)
            crashed.append((rec["id"], name, f"{type(e).__name__}: {e}"))
            continue
        finally:
            signal.alarm(0)

        if (result or {}).get("leave_alone"):
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"    finished → {name} is a finished piece of work and the "
                  f"{AS_NOT_APPLICABLE} option is missing; nothing written")
            continue

        if (result or {}).get("retry_parent"):
            # The record holds a borrowed score and Airtable was too busy to
            # say whether the parent still lends it. Only the check stamp is
            # written, so the score stands and the record waits for the next
            # cycle rather than coming back on every run.
            name = rec.get("fields", {}).get(F_NAME, rec["id"])
            print(f"    parent   → lookup busy; {name} keeps its borrowed score")
            stamped, was_queued = defer_record(rec, result, today, args.no_write)
            if was_queued:
                queued += 1
            # A stamp that did not land leaves the record at the head of the
            # queue, so it counts as failed rather than deferred.
            if stamped:
                deferred.append((rec["id"], name))
            else:
                failed.append((rec["id"], name, "stamp refused"))
            continue

        if result:
            fields = result_fields(result, today, rec)
        else:
            fields = {F_LAST_CHECK: today}
            # Timed out. Last timeliness check still advances so the record
            # cannot block the queue, which leaves the profile page saying it
            # was checked today. The old reasons were not among what was
            # checked today, so they go rather than stand under that date.
            # A launch held Inactive for a site that didn't answer keeps its
            # breakdown, which is what brings it back next week.
            f = rec.get("fields", {})
            if not (f.get(F_STATUS) == "Inactive" and _in_launch_window(rec)
                    and _scorer_found_site_down(f.get(F_BREAKDOWN))):
                fields[F_BREAKDOWN] = ""

        # Write each record as soon as it's done: a stalled or killed run keeps
        # its progress, and Last timeliness check always advances the queue
        # past a record that hangs.
        new_tags = tags_for(rec, result)
        tags_written = False
        if not args.no_write:
            if not write_scored(rec["id"], fields):
                name = rec.get("fields", {}).get(F_NAME, rec["id"])
                failed.append((rec["id"], name, "write refused"))
                _parent_cache.pop(rec["id"], None)
                continue
            if new_tags is not None:
                try:
                    wanted = new_tags
                    new_tags = refresh_tags(rec["id"], new_tags, rec)
                    if new_tags is None:
                        # Airtable already holds the right tag, so the cache
                        # takes the wanted list rather than the stale start.
                        new_tags = wanted
                        tags_written = True
                    elif write_tags(rec["id"], new_tags) is not False:
                        tags_written = True
                except requests.RequestException as e:
                    # The score is written. A missing tag only means a child
                    # may borrow this score once more, and the breakdown
                    # sentence still marks it.
                    print(f"    tags     → could not be written ({type(e).__name__})")

        cache_after_write(rec, fields, result, new_tags, tags_written, args.no_write)

        # Queued after the write, not before it: the row describes a record
        # whose score is already in Airtable, so a run that dies between the
        # two leaves a scored record and no queue row rather than the reverse.
        if (result or {}).get("adjudication"):
            if queue_adjudication(rec["id"], queued_entry(result["adjudication"], fields,
                                                          args.no_write)):
                queued += 1

        update = {"id": rec["id"], "fields": fields}
        update["_discovered_url"] = (result or {}).get("discovered_url")  # stored locally, not sent to Airtable
        updates.append(update)
        time.sleep(0.5)

    # After the scoring, so a listing this run ruled Inactive leaves the club
    # today. Not on a --records run, which is for looking at the listings named.
    if not args.no_write and not args.records:
        sweep_dead_from_club()
        return_live_to_club()

    if rate_limited:
        print(f"\n✗ Stopped early — {len(updates)} record(s) written before the "
              f"GitHub rate limit was hit.\n")
    elif links_down:
        print(f"\n✗ Stopped early — {len(updates)} record(s) written before the "
              f"Links API stopped answering.\n")
    elif args.no_write:
        print(f"\n✓ Done — {len(updates)} record(s) scored, none written.\n")
    else:
        print(f"\n✓ Done — {len(updates)} record(s) written.\n")

    if failed:
        print(f"{len(failed)} record(s) were skipped because the network failed on them or Airtable refused the write. "
              f"They keep their place in the queue:")
        for rid, name, why in failed[:20]:
            print(f"  {rid}  {name} ({why})")
        if len(failed) > 20:
            print(f"  ... and {len(failed) - 20} more")
        print()

    if deferred:
        # Not a failure: these records hold a score that is probably still
        # right. They come round again on the next cycle.
        print(f"{len(deferred)} record(s) holding a borrowed score kept it "
              f"because Airtable was too busy to read their parents:")
        for rid, name in deferred[:20]:
            print(f"  {rid}  {name}")
        if len(deferred) > 20:
            print(f"  ... and {len(deferred) - 20} more")
        print()

    if queued:
        print(f"{queued} page(s) the rules could not settle were queued to "
              f"{ADJUDICATION_QUEUE}. They are scored as though no reading existed; "
              f"run adjudicate.mjs to read them.\n")
    print(f"{'Record ID':<20} {'Score':>7}  {'Activity status':<20}  {'Status':<10}  Last activity")
    print("-" * 80)
    for u in updates:
        f       = u["fields"]
        disc    = u.get("_discovered_url") or ""
        suffix  = f"  → homepage: {disc}" if disc else ""
        print(
            f"{u['id']:<20} "
            f"{str(f.get(F_LIVELINESS, 'n/a')):>7}  "
            f"{f.get(F_ACTIVITY_STATUS, ''):<20}  "
            f"{(f.get(F_STATUS, '(no change)') or '(cleared)'):<10}  "
            f"{f.get(F_LAST_ACTIVITY, 'n/a')}"
            + suffix
        )

    if crashed:
        print(f"\n✗ {len(crashed)} record(s) raised an error while being scored. "
              f"They were left unstamped and will be tried again next run:")
        for rid, name, why in crashed:
            print(f"  {rid}  {name}  {why}")
    # Each of these leaves projects unscored, so the run is marked failed and
    # the workflow emails the team rather than passing as a normal day.
    if run_failed(crashed, rate_limited or links_down, failed, updates, deferred):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    finally:
        close_browser()
