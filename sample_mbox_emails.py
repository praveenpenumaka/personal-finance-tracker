#!/usr/bin/env python3
"""
Print full content of 5 sample emails from the mbox (all headers + body).
Shows everything a single mail contains.
"""
import sys
from mailbox import mbox

from financial_email_config import MBOX_DIR, MBOX_FILE


def header_str(val):
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip()
    return str(val).strip()


def get_body(msg):
    """Extract plain text body from message (first text/plain or decoded payload)."""
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                try:
                    raw = part.get_payload(decode=True)
                    if raw:
                        body = raw.decode(errors="replace")
                    break
                except Exception:
                    pass
            elif ctype == "text/html" and not body:
                try:
                    raw = part.get_payload(decode=True)
                    if raw:
                        body = raw.decode(errors="replace")
                        body = "(HTML content, first 2000 chars)\n" + body[:2000]
                    break
                except Exception:
                    pass
    else:
        try:
            raw = msg.get_payload(decode=True)
            if raw:
                body = raw.decode(errors="replace")
            if msg.get_content_type() == "text/html":
                body = "(HTML content, first 2000 chars)\n" + body[:2000]
        except Exception:
            body = ""
    return body or "(no body)"


def main():
    mbox_path = MBOX_DIR / MBOX_FILE
    if not mbox_path.exists():
        print(f"Mbox not found: {mbox_path}", file=sys.stderr)
        print("Set MBOX_DIR and MBOX_FILE in financial_email_config or env.", file=sys.stderr)
        return 1

    sample_size = 5
    messages = list(mbox(mbox_path))
    total = len(messages)
    if total == 0:
        print("No emails in mbox.", file=sys.stderr)
        return 1

    take = min(sample_size, total)
    print(f"Showing {take} of {total} emails from {mbox_path}\n")
    print("=" * 72)

    for i, msg in enumerate(messages[:take]):
        print(f"\n--- Email {i + 1} ---\n")

        # All headers
        print("Headers:")
        for name in msg.keys():
            value = header_str(msg.get(name))
            if len(value) > 80:
                value = value[:77] + "..."
            print(f"  {name}: {value}")

        print("\nBody:")
        body = get_body(msg)
        if len(body) > 3000:
            body = body[:3000] + "\n... (truncated)"
        print(body)

        print("\n" + "=" * 72)

    return 0


if __name__ == "__main__":
    sys.exit(main())
