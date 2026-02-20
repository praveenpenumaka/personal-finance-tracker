#!/usr/bin/env python3
"""
Build the email cache from mbox. Run this first to populate email_cache.db;
process_emails.py then reads from the cache instead of the mbox file.
"""
import sys
from mailbox import mbox
from pathlib import Path

from financial_email_config import MBOX_DIR, MBOX_FILE
from financial_db import (
    get_cached_email_count,
    get_cache_connection,
    hash_email_message_id,
    init_email_cache_db,
    insert_email_cache,
)
from process_emails import _header_str, extract_text_from_email, get_message_id


def build_cache_from_mbox(mbox_path: Path) -> None:
    """Read mbox and insert each email into the cache (skips already-cached)."""
    cache_conn = get_cache_connection()
    init_email_cache_db(cache_conn)
    try:
        messages = list(mbox(mbox_path))
        total = len(messages)
        print(f"Loading mbox: {mbox_path}", flush=True)
        print(f"Found {total} emails. Caching...", flush=True)
        for i, msg in enumerate(messages):
            subject = _header_str(msg.get("Subject"))
            from_ = _header_str(msg.get("From"))
            to_ = _header_str(msg.get("To"))
            cc_ = _header_str(msg.get("Cc"))
            date_header = _header_str(msg.get("Date"))
            gmail_labels = _header_str(msg.get("X-Gmail-Labels")) or None
            body = extract_text_from_email(msg)
            mid = get_message_id(msg, body)
            stored_id = hash_email_message_id(mid)
            insert_email_cache(
                cache_conn,
                email_message_id=stored_id,
                raw_message_id=mid,
                subject=subject,
                from_addr=from_,
                to_addr=to_ or None,
                cc_addr=cc_ or None,
                date_header=date_header or None,
                body_plain=body or None,
                received_at=date_header or None,
                gmail_labels=gmail_labels,
            )
            if (i + 1) % 500 == 0 or (i + 1) == total:
                print(f"  Processed {i + 1}/{total}...", flush=True)
    finally:
        cache_conn.close()


def main() -> int:
    mbox_path = MBOX_DIR / MBOX_FILE
    if not mbox_path.exists():
        print(f"Mbox not found: {mbox_path}", file=sys.stderr)
        print("Set MBOX_DIR and MBOX_FILE in financial_email_config or env.", file=sys.stderr)
        return 1
    build_cache_from_mbox(mbox_path)
    n = get_cached_email_count()
    print(f"Done. {n} emails in cache.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
