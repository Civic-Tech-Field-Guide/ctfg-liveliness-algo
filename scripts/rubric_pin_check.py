#!/usr/bin/env python3
"""
Compare the scoring rubric this scan runs (the liveliness commit pinned in
requirements.txt) with the latest one, and ask the team whether to update.

The pin is deliberate: a rubric that changed under a scheduled run would
rescore the directory without anyone deciding to. The cost of the pin is that
nothing moves it, so without this check the scan can run an old rubric for a
year. When the pin is behind, this emails the team a plain question with the
list of changes. It emails on Mondays, or on any run started by hand
(SEND_NOW=1), so the question comes once a week until someone decides.

Exit status: 0 when the comparison worked, whether or not the pin is behind;
1 when it could not compare or could not send. The workflow step continues on
error, so a failure here shows as a warning on the run and never sets off the
email that tells the team projects went unscored.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone

import requests

REPO = "Civic-Tech-Field-Guide/liveliness"
RUNNER_REPO = "Civic-Tech-Field-Guide/ctfg-liveliness-algo"
API = "https://api.github.com"
PIN = re.compile(r"liveliness\s*@\s*git\+https://github\.com/" + re.escape(REPO) + r"(?:\.git)?@([0-9a-f]{7,40})")
PR_SUFFIX = re.compile(r"\s*\(#\d+\)\s*$")
MERGE_TITLE = re.compile(r"^Merge pull request #\d+ from ")


def pinned_commit(requirements_text):
    m = PIN.search(requirements_text)
    if not m:
        raise ValueError("requirements.txt has no liveliness pin")
    return m.group(1)


def changes_on_main(compare, head):
    """
    The changes as they landed on main, newest first: one line per merged pull
    request or direct commit, never the commits inside a merged branch. Walks
    first parents back from main's head. GitHub's compare lists at most 250
    commits, so on a pin further behind the walk stops early, and the second
    value says the list is incomplete.
    """
    commits = compare.get("commits") or []
    by_sha = {c["sha"]: c for c in commits}
    out = []
    sha = head
    while sha in by_sha:
        c = by_sha[sha]
        lines = [l.strip() for l in c["commit"]["message"].split("\n") if l.strip()]
        title = lines[0] if lines else c["sha"][:7]
        if MERGE_TITLE.match(title) and len(lines) > 1:
            title = lines[1]
        title = PR_SUFFIX.sub("", title)
        out.append((c["commit"]["committer"]["date"][:10], title))
        parents = c.get("parents") or []
        sha = parents[0]["sha"] if parents else None
    complete = sha is None or compare.get("total_commits", len(commits)) <= len(commits)
    return out, complete


def email_text(pin_date, changes, latest_sha, compare_url, complete=True):
    opening = ("We still score projects in our daily liveliness scan with the scoring "
               "rubric from %s. " % pin_date)
    if not changes:
        lines = [opening + "We have changed the rubric many times since then."]
    else:
        if complete:
            count = "%d time%s" % (len(changes), "" if len(changes) == 1 else "s")
        else:
            count = "over %d times (the newest are below)" % len(changes)
        lines = [opening + "We have changed the rubric %s since then:" % count, ""]
        lines += ["- %s: %s" % (d, t) for d, t in changes]
    lines += [
        "",
        "Do we want to update the scan to the latest rubric?",
        "",
        "If we update, each listing gets the new rubric the next time the scan "
        "checks it, and some scores and bands will move. To update, set the "
        "liveliness commit in requirements.txt in %s to %s, check what the "
        "changes do to scores, and merge." % (RUNNER_REPO, latest_sha[:7]),
        "",
        "Every change since the rubric the scan uses: " + compare_url,
        "",
        "This email comes every Monday until the scan uses the latest rubric.",
    ]
    return "\n".join(lines) + "\n"


COMPARE_PAGES = 10   # 100 commits a page; past 1,000 the list says it is incomplete


def same_tree(a, b):
    """True when two commits hold exactly the same files."""
    tree = lambda sha: get("/repos/%s/commits/%s" % (REPO, sha))["commit"]["tree"]["sha"]
    return tree(a) == tree(b)


def get_compare(pin, head):
    """
    Every commit between the pin and main's head, compared against that one
    commit so a merge landing mid-run can't leave the head out of the list.
    GitHub returns the oldest commits
    first, 250 at most without paging, so a pin far behind would leave main's
    newest commits out and the walk from main's head would find nothing.
    """
    first = None
    commits = []
    for page in range(1, COMPARE_PAGES + 1):
        data = get("/repos/%s/compare/%s...%s?per_page=100&page=%d" % (REPO, pin, head, page))
        first = first or data
        batch = data.get("commits") or []
        commits += batch
        if not batch or len(commits) >= data.get("total_commits", 0):
            break
    return dict(first, commits=commits)


def get(path):
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    r = requests.get(API + path, headers=headers, timeout=20)
    r.raise_for_status()
    return r.json()


def send(subject, text):
    key = os.environ.get("RESEND_API_KEY")
    if not key:
        raise RuntimeError("RESEND_API_KEY is not set, so the rubric email was not sent")
    r = requests.post("https://api.resend.com/emails", timeout=20,
                      headers={"Authorization": "Bearer " + key},
                      json={"from": "Civic Tech Field Guide <noreply@mail.civictech.guide>",
                            "to": ["info@civictech.guide"],
                            "subject": subject, "text": text})
    r.raise_for_status()


def should_send(now=None):
    now = now or datetime.now(timezone.utc)
    return os.environ.get("SEND_NOW") == "1" or now.weekday() == 0


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "requirements.txt"), encoding="utf-8") as f:
        pin = pinned_commit(f.read())
    latest = get("/repos/%s/commits/main" % REPO)["sha"]
    compare = get_compare(pin, latest)
    # A pin on a pull request's own commit that was later squash-merged never
    # appears on main, though main holds the same code. Same tree, same rubric.
    if compare.get("ahead_by", 0) and compare.get("status") == "diverged":
        if same_tree(pin, latest):
            compare = dict(compare, ahead_by=0)
    if compare.get("ahead_by", 0) == 0:
        print("The scan uses the latest scoring rubric (%s)." % pin[:7])
        return 0
    pin_date = get("/repos/%s/commits/%s" % (REPO, pin))["commit"]["committer"]["date"][:10]
    changes, complete = changes_on_main(compare, latest)
    text = email_text(pin_date, changes, latest, compare["html_url"], complete)
    print("::warning::The scan's scoring rubric is %d commit(s) behind liveliness main." % compare["ahead_by"])
    print(text)
    if should_send():
        send("Should the liveliness scan use the latest scoring rubric?", text)
        print("Emailed info@civictech.guide.")
    else:
        print("Not emailed today: the email goes on Mondays, or on a run started by hand.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # any failure to compare or send fails the step
        print("::error::The rubric check could not finish: %s: %s" % (type(e).__name__, e))
        sys.exit(1)
