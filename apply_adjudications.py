#!/usr/bin/env python3
"""
What happens to a reading once adjudicate.mjs has made one.

    python apply_adjudications.py              # triage; reads, writes no record
    python apply_adjudications.py --commit     # write the decided readings back

Two kinds of ruling come out of the local pass and they are not treated alike.

A "running" or "unclear" ruling changes nothing. The sweep already scored that
record as though no reading existed, and the reading agrees there is nothing to
add, so the score standing in Airtable is the right one. Those are resolved here
and no request is made for them: a write that sets a field to what it already
holds is not a no-op to anyone reading the record's history.

A "finished" ruling does change something, and what it changes is the one thing
in this system that cannot be taken back. It caps the score at CLOSED_CAP, which
puts Status at Inactive, and is_excluded() skips an Inactive record for good,
so nothing ever comes back to re-score it and a wrong one stays wrong with
nothing to correct it. That is a decision for a person. Those rulings are
written to adjudication/review.jsonl with decision: null, a reviewer sets each
to one of accept / reject / n_a / graveyard, and --commit writes the ones that
write something. See DECISIONS below for what each means.

    adjudication/verdicts.jsonl   in:  rulings from adjudicate.mjs
    adjudication/review.jsonl     out: the finished ones, awaiting a decision
    adjudication/committed.jsonl  out: what was actually sent to Airtable
"""

import argparse
import json
import os
import re
from urllib.parse import parse_qsl, urlsplit
import sys
from datetime import datetime, timezone

import requests

from timeliness_check import (
    LISTINGS_TABLE, at_patch, at_get_record, at_get_all, at_get,
    F_LIVELINESS, F_ACTIVITY_STATUS, F_STATUS, F_BREAKDOWN, F_CATEGORIES,
    F_POSTMORTEM, F_LAST_CHECK, F_INTERNAL_TAGS, F_FALSE_INACTIVE,
    is_scored_wrong, written_values, tags_after, check_not_applicable_option, tags_writable,
    AS_NOT_APPLICABLE, TAG_PARENT_SCORE, _select_name as _name, borrowed_before,
    ADJUDICATION_DIR, get_category_slugs,
)
# The closure wording and cap moved into the scoring package with the rest of
# the method. The package does not re-export them, so they come from core.
from liveliness.core import (CLOSED_CAP, CLOSURE_SOURCE_READING, closure_sentence,
                             score_to_activity_status, score_to_status)

VERDICTS_FILE  = os.path.join(ADJUDICATION_DIR, "verdicts.jsonl")
REVIEW_FILE    = os.path.join(ADJUDICATION_DIR, "review.jsonl")
COMMITTED_FILE = os.path.join(ADJUDICATION_DIR, "committed.jsonl")
# Readings dropped because the record moved on after their page was queued,
# keyed by id and queued time, so triage never brings the same page back.
SUPERSEDED_FILE = os.path.join(ADJUDICATION_DIR, "superseded.jsonl")
# Readings a person rejected, by id and queued time, so triage does not ask
# about the same page again.
REJECTED_FILE = os.path.join(ADJUDICATION_DIR, "rejected.jsonl")

# Four outcomes, because a reading of "finished" is not one thing. The model
# only ever says the page reads as finished; what that means for the listing is
# a curator's call, and three of the four calls below write something different.
#
#   accept     the project ran and has stopped. Cap the score, Status Inactive.
#   reject     the reading is wrong. Write nothing, ask no more.
#   n_a        timeliness does not apply to this record at all: a dataset with a
#              fixed span, an exhibition that ran for a week, a conference held
#              every year. Status N/A and nothing else. Capping the score here
#              would assert the thing went stale, which is a different and wrong
#              claim about a record that was never meant to stay current.
#   graveyard  the project is dead and the listing should say so. The dead-link
#              triage codebook writes that as one unit, so this does too:
#              Graveyard category, Status Inactive, capped score. A record left
#              with one third of it has a state the codebook has no name for.
DECISIONS = ("accept", "reject", "n_a", "graveyard")

# The decisions that reach Airtable. A rejection is a decision and is recorded
# as one, but it sends no request.
WRITES = ("accept", "n_a", "graveyard")


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_jsonl(path, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def latest_per_id(rows, key="ruled"):
    """The newest row per record id, so a re-run of the pass supersedes."""
    by = {}
    for row in rows:
        prev = by.get(row.get("id"))
        if not prev or str(row.get(key) or "") >= str(prev.get(key) or ""):
            by[row["id"]] = row
    return list(by.values())


def rebuild_breakdown(row):
    """
    The public breakdown this record would carry if the reading were accepted.

    Built from the reasons the sweep had already written when it reached the
    page, plus the two lines a closure decides: the closure itself, and the
    total. Not built by editing the breakdown that is in Airtable now, which
    may end with "Nothing dated was found ... Reported as Unknown rather than
    scored": a closure answers that rather than qualifying it.
    """
    why = list(row.get("reasons") or [])
    raw = row.get("raw_score")
    closed = row.get("closed_score")
    capped = ""
    if raw is not None and closed is not None and closed < raw:
        capped = " (capped at %g)" % CLOSED_CAP
    # The scorer's own notice sentence ("now redirects to <address>, which
    # reads as a shutdown notice") already names the address, and the
    # breakdown names it once.
    named = row.get("notice_url") and any(
        "redirects to %s," % row["notice_url"] in l for l in why)
    if row.get("notice_url") and row.get("verdict") == "finished":
        if not named:
            why.append("This listing's address now redirects to a shutdown notice (%s)"
                       % row["notice_url"])
        why.append(closure_sentence(CLOSURE_SOURCE_READING,
                                    row.get("evidence") or row.get("reason") or "", capped))
    elif row.get("notice_url"):
        # The reading did not find an ending, so its quote cannot stand as the
        # evidence for one. The person who accepted read the notice.
        why.append("A person read %s and recorded that it has finished%s"
                   % ("that shutdown notice" if named else
                      "the shutdown notice this listing's address now redirects to (%s)"
                      % row["notice_url"],
                      ", so its score is capped at %g" % CLOSED_CAP if capped else ""))
    else:
        why.append(closure_sentence(CLOSURE_SOURCE_READING,
                                    row.get("evidence") or row.get("reason") or "", capped))
    why.append("Total: %g out of 100 - %s" % (closed, row.get("closed_activity_status")))
    return "\n".join(why)


_graveyard_id = None


def graveyard_category_id():
    """The Categories record id whose slug is "graveyard", looked up once."""
    global _graveyard_id
    if _graveyard_id is None:
        for cid, slug in get_category_slugs().items():
            if slug == "graveyard":
                _graveyard_id = cid
                break
        else:
            raise SystemExit("No category with slug \"graveyard\" in the Categories "
                             "table, so a graveyard decision cannot be written.")
    return _graveyard_id


def stale_reason(row, live):
    """
    Why this reading no longer applies to the record as it stands, or None.

    A page is queued on one run and read hours or days later. If a later run
    checked the record again, that run's result may be the newer answer, and a
    reading of the older page would write over it: a borrowed score, a Not
    Applicable, or a score from evidence found since. commit() drops such a
    reading rather than asking about it again: asking again would show the
    same old page, so a second yes would still write a verdict about the site
    as it was. The record's next check queues its current page, and that one
    gets read.

    Last timeliness check holds a day, not a time, so a second check on the
    same day as the queueing is not seen here.
    """
    # A curator's correction outranks any reading, whichever way it points.
    if live.get(F_FALSE_INACTIVE):
        return "a curator corrected this record's score, so a reading does not apply"
    if is_scored_wrong(_name(live.get(F_ACTIVITY_STATUS))):
        return "a curator flagged this record Scored wrong, so a reading does not apply"
    # An n_a decision says the same thing as Not Applicable, so the record
    # becoming Not Applicable is no reason to drop it.
    if (_name(live.get(F_ACTIVITY_STATUS)) == AS_NOT_APPLICABLE
            and row.get("decision") != "n_a"):
        return "the record is now %s, so a reading does not apply" % AS_NOT_APPLICABLE
    # A record retired since (Status N/A or Inactive) keeps that ruling unless
    # the decision would write the same Status.
    held = _name(live.get(F_STATUS))
    if held in ("N/A", "Inactive"):
        decision = row.get("decision")
        would = ("N/A" if decision == "n_a" else "Inactive" if decision == "graveyard"
                 else row.get("closed_status"))
        if would != held:
            return "the record's Status is now %s, so a reading does not apply" % held
    # N/A says the record is not a timeliness question at all. A newer page of
    # the same site does not change that, so a re-check does not drop it.
    if row.get("decision") == "n_a":
        return None
    # Only a real re-score supersedes. The queued page carries what its run
    # wrote; a later run that only moved Last timeliness check (a timeout, a
    # busy-parent deferral) left those values as they were.
    # Score and band only: a timeout blanks the breakdown without a verdict.
    written = row.get("written")
    if isinstance(written, dict):
        now = written_values(live)
        if any(now[k] != written.get(k) for k in ("score", "activity_status")):
            return ("the record was scored again after this page was queued on %s"
                    % str(row.get("queued") or "")[:10])
        return None
    # Pages queued before they carried what was written: the check date decides.
    queued = str(row.get("queued") or "")[:10]
    checked = str(live.get(F_LAST_CHECK) or "")[:10]
    if queued and checked and checked > queued:
        return ("the record was checked again on %s, after this page was queued on %s"
                % (checked, queued))
    return None


def _without_parent_tag(live, record_id="the record"):
    """
    Internal Tags less TAG_PARENT_SCORE, or None when the record carries no
    such tag, or when its list carries a name a rewrite cannot keep safely
    (tags_writable). Whether the score is borrowed is a separate question
    (borrowed_before() also reads the breakdown).
    """
    tags = tags_after(live.get(F_INTERNAL_TAGS), False)
    if tags is None or not tags_writable(tags, record_id):
        return None
    return tags


# Whether the Activity status field offers Not Applicable, read once.
_na_option = None


def na_option():
    global _na_option
    if _na_option is None:
        _na_option = check_not_applicable_option()
    return _na_option


def fields_for(row, decision, live=None):
    """The Airtable fields one decision writes. Empty dict means write nothing."""
    live = live if live is not None else {}
    tags = _without_parent_tag(live, row.get("id", "the record"))
    borrowed = borrowed_before({"fields": live})
    if decision == "n_a":
        # Status alone. The score and the breakdown stay as the sweep left them,
        # because N/A is a statement about the record, not about the project.
        # A score borrowed from a parent is not this record's own, though, and
        # N/A takes the record out of the queue for good, which leaves nothing
        # to clear it later. That score and its band go here. Activity status
        # becomes Not Applicable when the field offers that option, and is
        # cleared when it does not.
        if not borrowed:
            return {F_STATUS: "N/A"}
        out = {F_STATUS: "N/A", F_LIVELINESS: None,
               F_ACTIVITY_STATUS: AS_NOT_APPLICABLE if na_option() else None,
               F_BREAKDOWN: "A person reviewed this listing's page and recorded that "
                            "how recently it changed does not apply."}
        if tags is not None:
            out[F_INTERNAL_TAGS] = tags
        return out

    fields = {
        F_LIVELINESS:      row["closed_score"],
        F_ACTIVITY_STATUS: row.get("closed_activity_status"),
        F_BREAKDOWN:       rebuild_breakdown(row),
    }
    if row.get("closed_status"):
        fields[F_STATUS] = row["closed_status"]

    # The closure is this listing's own evidence, so a score it once borrowed
    # from a parent is no longer what it carries.
    if tags is not None:
        fields[F_INTERNAL_TAGS] = tags

    if decision == "graveyard":
        if not live:
            raise ValueError("a graveyard decision needs the record as it stands, "
                             "or its other categories would be dropped")

        # Added to whatever categories the record already carries rather than
        # replacing them: F_CATEGORIES is a link field and a bare write would
        # drop every other category the record is filed under.
        current = live.get(F_CATEGORIES) or []
        gid = graveyard_category_id()
        fields[F_CATEGORIES] = current if gid in current else list(current) + [gid]
        fields[F_STATUS] = "Inactive"

        # Postmortem is never derived, only carried. It takes a substantive
        # account of why the project ended: who ran it, when it stopped, what it
        # achieved, what becomes of the work, where people should go now. A
        # shutdown banner, a redirect notice, a "this site has moved" page or an
        # archive snapshot of the homepage are none of those, and most dead
        # projects never write the real thing, so the field stays empty far more
        # often than it gets filled. Set "postmortem" on the review row by hand
        # when a page has genuinely earned it; leaving it out is the norm, not
        # an omission. Never overwrite a link a curator already chose.
        postmortem = (row.get("postmortem") or "").strip()
        if postmortem and not (live.get(F_POSTMORTEM) or "").strip():
            fields[F_POSTMORTEM] = postmortem

    return fields


_TRACKING = re.compile(r"^(?:utm_\w+|gclid|fbclid|msclkid|mc_cid|mc_eid|igshid|_ga)$", re.I)


def notice_key(url):
    """
    A notice address compared without tracking tags, fragment, case of host or
    trailing slash. The rest of the query and any path parameter (;p=101) stay:
    on some sites they name the page.
    """
    try:
        p = urlsplit(url or "")
    except ValueError:                      # a malformed host: compare it as written
        return (url or "").strip()
    query = "&".join(sorted(f"{k}={v}" for k, v in parse_qsl(p.query, keep_blank_values=True)
                            if not _TRACKING.match(k)))
    host = (p.hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    try:
        port = p.port
    except ValueError:
        port = None
    if port and port not in (80, 443):
        host += ":%d" % port
    return host + (p.path or "").rstrip("/") + ("?" + query if query else "")


def needs_a_person(row):
    """
    True for a reading a person decides: one that read the page as finished,
    and any page the scorer flagged as the product's shutdown notice, whatever
    the reading said. A notice such as "X has moved, we are continuing that
    work elsewhere" often reads as running, which would otherwise settle it
    with nobody looking.
    """
    return row.get("verdict") == "finished" or bool(row.get("notice_url"))


def describe(row):
    """One record's proposed change, as a short block for a person to read."""
    was = "no score" if row.get("score") is None else "%g" % row["score"]
    if row.get("borrowed_from"):
        was += " (borrowed from %s)" % row["borrowed_from"]
    now = "no score" if row.get("closed_score") is None else "%g" % row["closed_score"]
    status_move = "%s → %s" % (row.get("status") or "(unset)",
                               row.get("closed_status") or "(unset)")
    return ("  %s  %s\n    %s\n    score %s → %s, activity %s → %s, Status %s\n"
            "    quoted: %s"
            % (row["id"], row.get("name") or "(unnamed)", row.get("url") or "",
               was, now,
               row.get("activity_status") or "(unset)",
               row.get("closed_activity_status") or "(unset)",
               status_move,
               "(nothing quoted)" if row.get("unread")
               else row.get("evidence") or row.get("reason") or "(nothing quoted)")
            + ("\n    flagged: the listed address now redirects to %s, which reads as a "
               "shutdown notice. %s\n    Decide on the notice, not the "
               "reading: accept if the notice means the project ended; reject if it lives "
               "on, then update its Website URL to where it moved"
               % (row["notice_url"],
                  "The model gave no reading (%s), so open it yourself."
                  % ("the page was too long for it" if row.get("unread") == "too long"
                     else "its call failed: %s"
                     % (row.get("reason") or "").replace("The page was not read: ", "")
                     ) if row.get("unread")
                  else "The reading said %s." % (row.get("verdict") or "nothing"))
               if row.get("notice_url") else "")
            )


# What at_get_record() and read_live() return for a record Airtable no longer has.
GONE = {"gone": True}
GONE_REASON = "the record no longer exists"
LIVE_CHUNK = 50


_table_ok = None


def table_readable():
    """True when the listings table answers a one-row read. Checked once."""
    global _table_ok
    if _table_ok is None:
        try:
            at_get(LISTINGS_TABLE, {"maxRecords": 1, "pageSize": 1})
            _table_ok = True
        except requests.RequestException:
            _table_ok = False
    return _table_ok


def read_live(ids):
    """
    {id: record or GONE} for the ids, read LIVE_CHUNK to a request with one
    filterByFormula each rather than one GET per row. An id missing from a
    complete answer is gone. A chunk that cannot be read leaves its ids out,
    and commit() checks them again before writing.
    """
    # Only well-formed record ids go into the formula.
    ids = [rid for rid in ids if re.fullmatch(r"rec[A-Za-z0-9]{14}", str(rid))]
    out = {}
    for i in range(0, len(ids), LIVE_CHUNK):
        chunk = ids[i : i + LIVE_CHUNK]
        formula = "OR(%s)" % ",".join("RECORD_ID()='%s'" % rid for rid in chunk)
        try:
            records, complete = at_get_all(LISTINGS_TABLE, {"filterByFormula": formula})
        except requests.RequestException:
            continue
        found = {rec["id"]: rec for rec in records}
        for rid in chunk:
            if rid in found:
                out[rid] = found[rid]
            elif complete:
                out[rid] = GONE
    return out


def triage():
    """Split the rulings, refresh the review file, and report. Writes no record."""
    rulings = latest_per_id(read_jsonl(VERDICTS_FILE))
    if not rulings:
        print(f"No rulings in {VERDICTS_FILE}. Run: node adjudicate.mjs rule")
        return 1

    finished = [r for r in rulings if needs_a_person(r)]
    settled  = [r for r in rulings if not needs_a_person(r)
                and r.get("verdict") in ("running", "unclear")]

    # Already decided, by id, so a refresh never asks the same question twice or
    # discards a decision someone has already made.
    review = {r["id"]: r for r in read_jsonl(REVIEW_FILE)}
    # By id and queued time, as commit() dedupes: a newer page of a committed
    # listing is a new reading. A committed row from before queue times were
    # logged has no queued time and holds the whole id.
    committed_rows = read_jsonl(COMMITTED_FILE)
    committed = {(r.get("id"), r.get("queued")) for r in committed_rows}
    # Only a row from before queue times were logged (no queued key at all)
    # covers every page of its id.
    legacy = {r.get("id") for r in committed_rows if "queued" not in r}
    dropped = {(r.get("id"), r.get("queued")) for r in read_jsonl(SUPERSEDED_FILE)}
    rejected_rows = read_jsonl(REJECTED_FILE)
    dropped |= {(r.get("id"), r.get("queued")) for r in rejected_rows}
    # A notice a person has already rejected stays rejected while the listing
    # still redirects to the same notice: each sweep queues it afresh under a
    # new time, and needs_a_person() would otherwise ask again every time.
    rejected_notices = {(r.get("id"), notice_key(r.get("notice_url"))) for r in rejected_rows
                        if r.get("notice_url")}
    # Only a rejection recorded against a notice covers one. A rejected
    # reading of the listing's own page says nothing about a notice it later
    # redirects to.

    added_ids = set()
    already_rejected = 0
    already_done = 0
    for r in finished:
        if (reading_key(r) in committed or r["id"] in legacy
                or (r["id"], r.get("queued")) in dropped):
            already_done += 1
            continue
        if (r.get("notice_url") and r.get("verdict") != "finished"
                and (r["id"], notice_key(r["notice_url"])) in rejected_notices):
            already_rejected += 1
            continue
        prior = review.get(r["id"])
        if prior and prior.get("decision") in DECISIONS:
            continue                        # a decision stands until it is committed
        row = dict(r, decision=None)
        # A notice can arrive with nothing to cap: the scorer counts nothing
        # dated on it. A person who accepts one has read it and ruled, so the
        # cap itself is the score to write.
        if row.get("notice_url") and row.get("closed_score") is None:
            row.update(closed_score=CLOSED_CAP,
                       closed_activity_status=score_to_activity_status(CLOSED_CAP),
                       closed_status=score_to_status(CLOSED_CAP))
        # The scorer holds Status on a notice it cannot confirm. A person who
        # accepts has confirmed it, so the closed score's Status is written too.
        if row.get("notice_url") and not row.get("closed_status"):
            row["closed_status"] = score_to_status(row["closed_score"])
        row["would_write"] = {
            "score":           row.get("closed_score"),
            "activity_status": row.get("closed_activity_status"),
            "status":          row.get("closed_status"),
        }
        review[r["id"]] = row
        added_ids.add(r["id"])

    # A reading the record has already moved on from is never shown: it goes
    # straight to superseded.jsonl, as commit() would send it. A record that
    # cannot be read is kept, and commit() checks it again before writing.
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    moved = []
    pending_ids = [rid for rid, r in review.items() if r.get("decision") not in DECISIONS]
    live = read_live(pending_ids)
    for rid in pending_ids:
        if rid not in live:
            continue                     # could not be read; commit() checks again
        r = review[rid]
        found = live[rid]
        reason = (GONE_REASON if found is GONE
                  else stale_reason(r, found.get("fields", {})))
        if reason:
            moved.append((r, reason))
            del review[rid]
    if moved:
        append_jsonl(SUPERSEDED_FILE, [{
            "id": r["id"], "name": r.get("name"), "queued": r.get("queued"),
            "superseded": when, "reason": reason} for r, reason in moved])

    rows = list(review.values())
    write_jsonl(REVIEW_FILE, rows)

    pending = [r for r in rows if r.get("decision") not in DECISIONS]
    accepted = [r for r in rows if r.get("decision") in WRITES]

    print(f"{len(rulings)} ruling(s) read from {VERDICTS_FILE}.\n")
    for r, reason in moved:
        print(f"Dropped, the record has moved on: {r['id']} {r.get('name')}: {reason}.\n")
    if already_done:
        print(f"{already_done} reading(s) already committed, rejected or superseded, "
              f"not asked again.\n")
    if already_rejected:
        print(f"{already_rejected} shutdown notice(s) a person already rejected, not asked again.\n")
    print(f"{len(settled)} read as running or unclear. The sweep's score already stands for "
          f"those,\n  so nothing is written for them and they are done.\n")
    shown = [review[i] for i in added_ids if i in review]
    flagged = sum(1 for r in shown if r.get("verdict") != "finished")
    print(f"Added this run: {len(shown) - flagged} reading(s) as finished, which change a score and retire a "
          f"listing, and {flagged} held because the listing's address now redirects to a "
          f"shutdown notice,\n  which a person reads. They wait for a decision "
          f"in {REVIEW_FILE} ("
          f"{len(pending)} still undecided, {len(accepted)} decided and not yet written).\n")

    if pending:
        print("Undecided. Set \"decision\" on each to one of:\n")
        print("  accept     it ran and has stopped      → capped score, Status Inactive")
        print("  reject     the reading is wrong        → nothing written")
        print("             (a flagged notice: it has not ended; fix its Website URL by hand)")
        print("  n_a        timeliness does not apply   → Status N/A, score untouched")
        print("  graveyard  dead, and say so            → Graveyard category, Inactive, capped\n")
        for r in pending:
            print(describe(r))
            print()
        print("accept and graveyard both write Status Inactive, and is_excluded() then skips that")
        print("record for good: nothing will ever re-score it, so nothing will correct a wrong one.")
        print("n_a is skipped for good too, and says the record was never a timeliness question.")
    if accepted:
        print(f"\n{len(accepted)} decided and waiting to be written. "
              f"Run: python apply_adjudications.py --commit")
    return 0


def commit():
    """Write the accepted readings to Airtable, one record at a time."""
    rows = read_jsonl(REVIEW_FILE)
    if not rows:
        print(f"No {REVIEW_FILE}. Run the triage pass first: python apply_adjudications.py")
        return 1

    decided = [r for r in rows if r.get("decision") in WRITES]
    if not decided and not any(r.get("decision") == "reject" for r in rows):
        undecided = sum(1 for r in rows if r.get("decision") not in DECISIONS)
        print(f"Nothing to write in {REVIEW_FILE} "
              f"({undecided} undecided, {len(rows) - undecided} decided). Nothing written.")
        return 0

    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    written, skipped, superseded = [], [], []
    # Readings an earlier, interrupted commit already wrote. Not written again.
    done = {(c.get("id"), c.get("queued")) for c in read_jsonl(COMMITTED_FILE)}

    try:
        _commit_rows(decided, when, done, written, skipped, superseded)
    finally:
        _finish_commit(rows, when, written, skipped, superseded)
    return 0


def _same(live_value, wanted):
    """A live field equals the value a decision would write (select names compared)."""
    if isinstance(wanted, list):
        return sorted(map(str, (_name(x) for x in (live_value or [])))) == sorted(map(str, wanted))
    if wanted is None:
        return live_value in (None, "", [])
    return _name(live_value) == wanted


def reading_key(r, when=None):
    """
    The key committed.jsonl holds for a reading: its id and queue time, or its
    ruling time when it has no queue time, or the commit time as a last resort.
    Triage, the commit retry check and the log all use this.
    """
    return (r.get("id"), r.get("queued") or r.get("ruled") or when)


def _committed_row(r, decision, fields, when):
    return {
        "id": r["id"], "name": r.get("name"), "url": r.get("url"),
        # Never empty for a new commit: an empty queue time would read as a
        # legacy row and cover every later page of the listing.
        "queued": reading_key(r, when)[1],
        "committed": when, "model": r.get("model"), "decision": decision,
        "verdict": r.get("verdict"), "evidence": r.get("evidence"),
        "was": {"score": r.get("score"), "activity_status": r.get("activity_status"),
                "status": r.get("status"),
                **({"borrowed_from": r["borrowed_from"]} if r.get("borrowed_from") else {})},
        "wrote": {"score": fields.get(F_LIVELINESS),
                  "activity_status": fields.get(F_ACTIVITY_STATUS),
                  "status": fields.get(F_STATUS),
                  "graveyard": decision == "graveyard"},
    }


def _commit_rows(decided, when, done, written, skipped, superseded):
    for r in decided:
        decision = r["decision"]

        if reading_key(r) in done:
            written.append(r)
            continue

        # A record with nothing checkable cannot be queued in the first place,
        # because queueing needs a website that answered, so this should not
        # happen. If it does, the reading has nothing to cap, and writing a
        # guessed score would be worse than leaving the record alone. N/A is
        # exempt: it writes no score, so it has none to be missing.
        if decision != "n_a" and r.get("closed_score") is None:
            skipped.append((r, "the run found no signal to cap, so there is no score to write"))
            continue

        # The record as it stands now. If it cannot be read, nothing is
        # written: the staleness check below cannot be made blind.
        try:
            found = at_get_record(LISTINGS_TABLE, r["id"], gone=GONE)
        except requests.RequestException as e:
            skipped.append((r, f"the record could not be read ({type(e).__name__}); "
                               "tried again on the next commit"))
            continue
        if found is GONE:
            # A 404 means the record is gone only while the table answers. A
            # missing table or base 404s every record, and retiring every row
            # for that would lose every decision.
            if not table_readable():
                raise SystemExit(
                    f"::error::{LISTINGS_TABLE} could not be read, so a 404 on {r['id']} "
                    f"does not show the record is gone. Nothing more was written; every "
                    f"decided row not yet written stays in {REVIEW_FILE}.")
            superseded.append((r, GONE_REASON))
            continue
        if not found:
            skipped.append((r, "the record could not be read, so it was not "
                               "checked for changes since the page was queued"))
            continue
        live = found.get("fields", {})

        # Already what this decision would write, by whatever route: logged as
        # committed, not dropped as superseded, and nothing is sent.
        wanted = fields_for(r, decision, live)
        if wanted and all(_same(live.get(k), v) for k, v in wanted.items()):
            append_jsonl(COMMITTED_FILE, [_committed_row(r, decision, wanted, when)])
            written.append(r)
            print(f"  {r['id']}  {r.get('name')} [{decision}] → already in place")
            continue

        stale = stale_reason(r, live)
        if stale:
            superseded.append((r, stale))
            continue

        fields = wanted

        # One record per request, written as it is decided rather than batched:
        # an interrupted commit leaves a committed.jsonl that matches Airtable,
        # and the next run picks up from there instead of re-sending.
        try:
            at_patch(LISTINGS_TABLE, [{"id": r["id"], "fields": fields}])
        except requests.RequestException as e:
            skipped.append((r, f"Airtable did not take the write ({type(e).__name__}); "
                               "tried again on the next commit"))
            continue
        append_jsonl(COMMITTED_FILE, [_committed_row(r, decision, fields, when)])
        written.append(r)
        wrote_score = ("no score change" if F_LIVELINESS not in fields
                       else "score cleared" if fields[F_LIVELINESS] is None
                       else "%g" % fields[F_LIVELINESS])
        print(f"  {r['id']}  {r.get('name')} [{decision}] → {wrote_score}, "
              f"{fields.get(F_STATUS) or 'Status unchanged'}")


def _finish_commit(rows, when, written, skipped, superseded):
    """Rewrite the review file and log the dropped readings, however commit ended."""
    # Drop what was written from the review file, and drop the rejections with
    # it: a rejection is a decision and does not need asking again. What stays
    # is whatever is still undecided, plus anything decided that could not be
    # written, which still needs someone to look at it.
    done_ids = {r["id"] for r in written}
    # A reading the record has moved on from is dropped and logged, so triage
    # does not bring the same page back. The next check queues a fresh one.
    if superseded:
        append_jsonl(SUPERSEDED_FILE, [{
            "id": r["id"], "name": r.get("name"), "queued": r.get("queued"),
            "superseded": when, "reason": reason} for r, reason in superseded])
    gone = {r["id"] for r, _ in superseded}
    rejected_rows = [r for r in rows if r.get("decision") == "reject"]
    if rejected_rows:
        append_jsonl(REJECTED_FILE, [
            dict({"id": r["id"], "queued": r.get("queued")},
                 **({"notice_url": r["notice_url"]} if r.get("notice_url") else {}))
            for r in rejected_rows])
    # Only what was written, superseded or rejected goes. Anything decided and
    # not reached, because commit stopped partway, keeps its decision.
    keep = [r for r in rows if r["id"] not in gone and r["id"] not in done_ids
            and r.get("decision") != "reject"]
    write_jsonl(REVIEW_FILE, keep)

    print(f"\n{len(written)} record(s) written and logged to {COMMITTED_FILE}.")
    rejected = sum(1 for r in rows if r.get("decision") == "reject")
    if rejected:
        print(f"{rejected} rejected reading(s) dropped without being written.")
    for r, reason in skipped:
        print(f"Left alone: {r['id']} {r.get('name')}: {reason}")
    for r, reason in superseded:
        print(f"Dropped, the record has moved on: {r['id']} {r.get('name')}: {reason}. "
              f"Its next check queues the page as it is now.")


def main():
    parser = argparse.ArgumentParser(
        description="Apply the readings adjudicate.mjs made of queued pages")
    parser.add_argument("--commit", action="store_true",
                        help="write the accepted readings to Airtable "
                             "(without it, nothing is sent)")
    args = parser.parse_args()
    sys.exit(commit() if args.commit else triage())


if __name__ == "__main__":
    main()
