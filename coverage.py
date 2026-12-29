#!/usr/bin/env python3
"""
How far through the directory the sweep has got.

Answers three questions the run log cannot: how many listings carry a score,
how many are still waiting, and how many of those waiting the sweep will
actually pick up. The last one is the only one that predicts anything, because
a record the eligibility rules pass over is not waiting for a run, it is out.

Needs AIRTABLE_PAT and AIRTABLE_BASE_ID. Read-only: it writes nothing and stamps nothing.
"""

import sys

import timeliness_check as t


def count(formula, apply_rules=False):
    """Rows matching a formula, and how many of those pass the Python rules."""
    total, eligible, offset = 0, 0, None
    for _ in range(t.AT_MAX_PAGES * 2):
        params = {"pageSize": 100, "fields[]": t.F_LAST_CHECK}
        if formula:
            params["filterByFormula"] = formula
        if apply_rules:
            # The rules read fields the count above does not ask for, so the
            # page has to come back whole for them to mean anything.
            params.pop("fields[]")
        if offset:
            params["offset"] = offset
        data = t.at_get(t.LISTINGS_TABLE, params)
        page = data.get("records", [])
        total += len(page)
        if apply_rules:
            eligible += sum(1 for r in page if not t.is_excluded(r))
        offset = data.get("offset")
        if not offset:
            return total, eligible
    print("  Warning: paging stopped at the cap, so this count is short.",
          file=sys.stderr)
    return total, eligible


def main():
    name = t._field_name(t.F_LAST_CHECK)
    scored, _    = count(f'{{{name}}} != ""')
    waiting, _   = count(f'{{{name}}} = ""')
    due, due_ok  = count(t._queue_formula(checked=False), apply_rules=True)

    print(f"scored so far:        {scored:,}")
    print(f"never checked:        {waiting:,}")
    print(f"  of those, the query keeps: {due:,}")
    print(f"  and the rules keep:        {due_ok:,}")
    print(f"total listings:       {scored + waiting:,}")
    if due_ok:
        print(f"\nAt 200 a day that backlog clears in {-(-due_ok // 200)} run(s).")


if __name__ == "__main__":
    main()
