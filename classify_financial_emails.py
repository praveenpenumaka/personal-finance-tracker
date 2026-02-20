#!/usr/bin/env python3
"""
Classify cached emails as financial or not, and store the result in the email cache.

Two runs (recommended for speed):
  1. --rules-only   Apply rules only (fast). Sets empty / rule_filtered; rest stay NULL.
  2. --llm-only     Run LLM only on remaining unclassified. Sets financial / non_financial / error_classify.

Single run (default): rules then LLM in one pass (same as before).

Process flow: build_email_cache → classify_financial_emails [--rules-only] [--llm-only] → process_emails
"""
import argparse
import sys
import time

from financial_db import (
    get_cached_email_count,
    get_cache_connection,
    init_email_cache_db,
    iter_cached_emails,
    update_email_cache_classification,
)
from financial_email_rules import should_reject_by_rules
from process_emails import is_financial


def _elapsed(start: float) -> str:
    s = int(time.monotonic() - start)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s"


def run_rules_only(cache_conn) -> dict:
    """Apply rules only. Set empty / rule_filtered; leave rest NULL. No LLM."""
    total = get_cached_email_count(only_unclassified=True)
    if total == 0:
        return {"total": 0, "empty": 0, "rule_filtered": 0}

    print(f"Rules-only: processing {total} unclassified emails (no LLM).", flush=True)
    start = time.monotonic()
    empty = 0
    rule_filtered = 0

    for i, row in enumerate(iter_cached_emails(only_unclassified=True)):
        current = i + 1
        stored_id = row["email_message_id"]
        subject = row["subject"] or ""
        from_ = row["from_addr"] or ""
        body = row["body_plain"] or ""
        gmail_labels = row.get("gmail_labels") or ""

        if not body and not subject:
            update_email_cache_classification(cache_conn, stored_id, "empty")
            empty += 1
            if current % 500 == 0 or current == total:
                print(f"  {current}/{total} ... empty: {empty}, rule_filtered: {rule_filtered}", flush=True)
            continue

        if should_reject_by_rules(subject, body, from_, gmail_labels):
            update_email_cache_classification(cache_conn, stored_id, "rule_filtered")
            rule_filtered += 1
            if current % 500 == 0 or current == total:
                print(f"  {current}/{total} ... empty: {empty}, rule_filtered: {rule_filtered}", flush=True)
            continue

        if current % 500 == 0 or current == total:
            print(f"  {current}/{total} ... empty: {empty}, rule_filtered: {rule_filtered}", flush=True)

    remaining = total - empty - rule_filtered
    print(f"Done in {_elapsed(start)}. Empty: {empty}, rule_filtered: {rule_filtered}, remaining for LLM: {remaining}", flush=True)
    return {"total": total, "empty": empty, "rule_filtered": rule_filtered}


def run_llm_only(cache_conn) -> dict:
    """Run LLM only on rows where classification IS NULL. Set financial / non_financial / error_classify."""
    total = get_cached_email_count(only_unclassified=True)
    if total == 0:
        print("No unclassified emails left for LLM. Run --rules-only first or already done.", flush=True)
        return {"total": 0, "financial": 0, "non_financial": 0, "error_classify": 0}

    print(f"LLM-only: classifying {total} remaining emails.", flush=True)
    print("", flush=True)
    start = time.monotonic()
    financial = 0
    non_financial = 0
    error_classify = 0

    for i, row in enumerate(iter_cached_emails(only_unclassified=True)):
        current = i + 1
        stored_id = row["email_message_id"]
        subject = row["subject"] or ""
        body = row["body_plain"] or ""

        print(f"[ {current:>6}/{total} ] Classifying (LLM)...", flush=True)
        try:
            if is_financial(subject, body):
                update_email_cache_classification(cache_conn, stored_id, "financial")
                financial += 1
                print(f"[ {current:>6}/{total} ] Financial → cache", flush=True)
            else:
                update_email_cache_classification(cache_conn, stored_id, "non_financial")
                non_financial += 1
                print(f"[ {current:>6}/{total} ] Non-financial → cache", flush=True)
        except Exception as e:
            update_email_cache_classification(cache_conn, stored_id, "error_classify")
            error_classify += 1
            print(f"[ {current:>6}/{total} ] Error (classify): {e} → cache", flush=True)

    print("", flush=True)
    print(f"Done in {_elapsed(start)}. Financial: {financial}, non_financial: {non_financial}, error: {error_classify}", flush=True)
    return {"total": total, "financial": financial, "non_financial": non_financial, "error_classify": error_classify}


def run_both(cache_conn) -> int:
    """Single pass: rules then LLM (original behavior)."""
    total = get_cached_email_count(only_unclassified=True)
    if total == 0:
        print("No unclassified emails in cache. All done.", flush=True)
        return 0

    print(f"Classifying {total} unclassified emails (rules + LLM in one pass). Results saved to cache.", flush=True)
    print("", flush=True)
    start_time = time.monotonic()
    classified = 0
    empty = 0
    rule_filtered = 0
    financial = 0
    non_financial = 0
    error_classify = 0

    for i, row in enumerate(iter_cached_emails(only_unclassified=True)):
        current = i + 1
        stored_id = row["email_message_id"]
        subject = row["subject"] or ""
        from_ = row["from_addr"] or ""
        body = row["body_plain"] or ""
        gmail_labels = row.get("gmail_labels") or ""

        if not body and not subject:
            update_email_cache_classification(cache_conn, stored_id, "empty")
            empty += 1
            print(f"[ {current:>6}/{total} ] Skip (empty) → cache", flush=True)
            classified += 1
            continue

        if should_reject_by_rules(subject, body, from_, gmail_labels):
            update_email_cache_classification(cache_conn, stored_id, "rule_filtered")
            rule_filtered += 1
            print(f"[ {current:>6}/{total} ] Rule-filtered → cache", flush=True)
            classified += 1
            continue

        print(f"[ {current:>6}/{total} ] Classifying (LLM)...", flush=True)
        try:
            if is_financial(subject, body):
                update_email_cache_classification(cache_conn, stored_id, "financial")
                financial += 1
                print(f"[ {current:>6}/{total} ] Financial → cache", flush=True)
            else:
                update_email_cache_classification(cache_conn, stored_id, "non_financial")
                non_financial += 1
                print(f"[ {current:>6}/{total} ] Non-financial → cache", flush=True)
            classified += 1
        except Exception as e:
            update_email_cache_classification(cache_conn, stored_id, "error_classify")
            error_classify += 1
            print(f"[ {current:>6}/{total} ] Error (classify): {e} → cache", flush=True)
            classified += 1

    elapsed = _elapsed(start_time)
    print("", flush=True)
    print("=" * 60, flush=True)
    print("DONE", flush=True)
    print(f"  Classified:     {classified}", flush=True)
    print(f"  Empty:          {empty}", flush=True)
    print(f"  Rule-filtered: {rule_filtered}", flush=True)
    print(f"  Financial:      {financial}", flush=True)
    print(f"  Non-financial: {non_financial}", flush=True)
    print(f"  Error:          {error_classify}", flush=True)
    print(f"  Time:           {elapsed}", flush=True)
    print("=" * 60, flush=True)
    print("Run process_emails.py to extract and save financial entries.", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Classify cached emails (rules and/or LLM). Use --rules-only then --llm-only for faster two-run workflow.",
    )
    parser.add_argument(
        "--rules-only",
        action="store_true",
        help="Apply rules only (fast). Set empty/rule_filtered; rest stay unclassified for --llm-only.",
    )
    parser.add_argument(
        "--llm-only",
        action="store_true",
        help="Run LLM only on unclassified emails (run after --rules-only to reduce LLM calls).",
    )
    args = parser.parse_args()

    cache_conn = get_cache_connection()
    init_email_cache_db(cache_conn)

    if args.rules_only and args.llm_only:
        print("Use either --rules-only or --llm-only, not both. For both in one pass, omit both flags.", file=sys.stderr)
        return 1

    if args.rules_only:
        run_rules_only(cache_conn)
        cache_conn.close()
        print("Next: run with --llm-only to classify remaining with LLM.", flush=True)
        return 0

    if args.llm_only:
        run_llm_only(cache_conn)
        cache_conn.close()
        print("Next: run process_emails.py to extract financial entries.", flush=True)
        return 0

    # Default: both in one pass
    run_both(cache_conn)
    cache_conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
