#!/usr/bin/env python3
"""
Process emails from cache: extract structured data with Ollama and store in SQLite.

Reads only emails already classified as 'financial' in the cache. Run in order:
  1. build_email_cache.py   – populate cache from mbox
  2. classify_financial_emails.py – classify and save to cache
  3. process_emails.py (this) – extract financial data for cache rows with classification='financial'
"""
import hashlib
import json
import re
import sys
import time
from typing import Any

from bs4 import BeautifulSoup
import requests

from financial_email_config import DB_PATH, OLLAMA_BASE_URL, OLLAMA_MODEL
from financial_db import (
    backfill_checkpoint_from_entries,
    checkpoint_mark_processed,
    get_cached_email_count,
    get_connection,
    get_checkpointed_message_ids,
    init_db,
    insert_entry,
    iter_cached_emails,
)

# Maximum characters of email body to send to Ollama (avoid context limits)
MAX_BODY_CHARS = 8000
# Ollama request timeout (seconds)
OLLAMA_TIMEOUT = 120
# Print summary line every N emails
STATUS_INTERVAL = 25


def _elapsed(start: float) -> str:
    s = int(time.monotonic() - start)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s"


def _status_line(
    i: int,
    total: int,
    *,
    saved: int = 0,
    skipped_already: int = 0,
    skipped_empty: int = 0,
    skipped_extract_failed: int = 0,
    skipped_no_transaction: int = 0,
    start_time: float = 0,
) -> None:
    parts = [
        f"  --- {i}/{total}",
        f"Saved: {saved}",
        f"Already in checkpoint: {skipped_already}",
        f"No content: {skipped_empty}",
        f"Extract failed: {skipped_extract_failed}",
        f"No transaction data: {skipped_no_transaction}",
    ]
    if start_time:
        parts.append(f"Elapsed: {_elapsed(start_time)}")
    print(" | ".join(parts) + " ---", flush=True)

FINANCIAL_CLASSIFY_PROMPT = """You are a classifier. Does this email look FINANCIAL?
Financial = payment, subscription, bank transaction, card statement, refund, invoice, bill, EMI, investment, mutual fund, UPI, wallet, insurance premium, tax, salary credit, etc.
Reply with JSON only, no other text.
If financial: {{"is_financial": true}}
If not financial (promotions, newsletters, social, travel booking confirmations that are just confirmations without payment details, etc.): {{"is_financial": false}}
Email subject: {subject}
Email body (excerpt):
{body}
"""

EXTRACT_PROMPT = """Extract financial details from this email into a single JSON object.
Use this exact structure. Use null only when the information is truly not in the email.
CRITICAL: Whenever the email mentions a payment, charge, refund, or any money value, you MUST extract:
  - "amount" as a number (e.g. 499.00 or 1234.56). Strip currency symbols and commas. Use the primary/most prominent amount.
  - "currency" as a 3-letter code: INR for Rupees/₹/Rs, USD for $/dollars, EUR for euros, etc. Default to INR if in India context.
  - "direction": "credit" = money IN (salary credit, refund received, transfer received, interest credited). "debit" = money OUT (payment, charge, purchase, transfer out, EMI debited). Use "unknown" only if unclear.
{{
  "type": "transaction" | "subscription" | "refund" | "investment" | "other",
  "provider": "company or service name",
  "category": "e.g. Utilities, Entertainment, Banking, Shopping",
  "date": "YYYY-MM-DD if visible",
  "datetime_iso": "ISO 8601 if visible else null",
  "amount": number (e.g. 499.00),
  "currency": "INR or USD or EUR etc",
  "direction": "credit" | "debit" | "unknown",
  "description": "short one-line description"
}}
If multiple transactions in one email, pick the primary one or summarize as one entry.
Reply with only the JSON object, no markdown or extra text.

Email subject: {subject}
Email body:
{body}
"""


def extract_text_from_email(msg) -> str:
    """Get plain text from email, stripping HTML."""
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                try:
                    body = part.get_payload(decode=True)
                    if body:
                        body = body.decode(errors="replace")
                    break
                except Exception:
                    pass
            elif ctype == "text/html" and not body:
                try:
                    raw = part.get_payload(decode=True)
                    if raw:
                        soup = BeautifulSoup(raw.decode(errors="replace"), "html.parser")
                        body = soup.get_text(separator=" ", strip=True)
                except Exception:
                    pass
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                body = payload.decode(errors="replace")
            if msg.get_content_type() == "text/html":
                soup = BeautifulSoup(body, "html.parser")
                body = soup.get_text(separator=" ", strip=True)
        except Exception:
            body = ""
    if not isinstance(body, str):
        body = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body)
    # Normalize whitespace
    body = re.sub(r"\s+", " ", body).strip()
    return body[:MAX_BODY_CHARS]


def _header_str(val) -> str:
    """Normalize an email header value to str (handles Header, bytes, None)."""
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip()
    return str(val).strip()


def get_message_id(msg, body_snippet: str = "") -> str:
    """Stable unique ID for the email. Uses Message-ID when present, else SHA256 of headers + body."""
    mid = _header_str(msg.get("Message-ID")) or _header_str(msg.get("Message-Id"))
    if mid:
        mid = mid.strip("<>").strip()
    if not mid:
        date = _header_str(msg.get("Date"))
        subj = _header_str(msg.get("Subject"))
        from_ = _header_str(msg.get("From"))
        payload = f"{date}\n{subj}\n{from_}\n{(body_snippet or '')[:500]}"
        mid = "msg_" + hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()
    return mid or "unknown"


def call_ollama(prompt: str) -> str:
    """Call local Ollama generate API. No data leaves this machine."""
    url = f"{OLLAMA_BASE_URL.rstrip('/')}/api/generate"
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
    }
    try:
        r = requests.post(url, json=payload, timeout=OLLAMA_TIMEOUT)
        r.raise_for_status()
        out = r.json()
        return (out.get("response") or "").strip()
    except requests.RequestException as e:
        raise RuntimeError(f"Ollama request failed: {e}") from e


def _escape_format(s: str) -> str:
    """Escape curly braces so str.format() won't treat {foo} in content as placeholders."""
    return (s or "").replace("{", "{{").replace("}", "}}")


def parse_json_from_response(text: str) -> dict | None:
    """Extract a single JSON object from model output."""
    text = text.strip()
    # Try to find JSON block
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    end = -1
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end == -1:
        return None
    try:
        parsed = json.loads(text[start:end])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


# Regex to find first amount and optional currency in text (Rs/₹/INR before or after number, or $/USD)
_AMOUNT_CURRENCY_PATTERNS = [
    # Rs. 1,234.56 or ₹ 500 or INR 500
    re.compile(
        r"(?:Rs\.?|₹|INR)\s*([\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    # 500 INR or 1,234.56 Rs
    re.compile(
        r"([\d,]+(?:\.\d+)?)\s*(?:Rs\.?|₹|INR)",
        re.IGNORECASE,
    ),
    # $99.00 or USD 100
    re.compile(
        r"(?:\$|USD)\s*([\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"([\d,]+(?:\.\d+)?)\s*(?:\$|USD)",
        re.IGNORECASE,
    ),
    # EUR, GBP similar
    re.compile(
        r"(?:EUR|€|GBP|£)\s*([\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"([\d,]+(?:\.\d+)?)\s*(?:EUR|GBP)",
        re.IGNORECASE,
    ),
    # Bare number that looks like money (e.g. "amount: 499.00" or "debited 1234")
    re.compile(r"(?:amount|debited|credited|paid|charge|₹|Rs\.?|INR|USD|\$)\s*[:\s]*([\d,]+(?:\.\d+)?)", re.IGNORECASE),
]

_CURRENCY_FROM_PATTERN = [
    (re.compile(r"Rs\.?|₹|INR", re.IGNORECASE), "INR"),
    (re.compile(r"\$|USD", re.IGNORECASE), "USD"),
    (re.compile(r"€|EUR", re.IGNORECASE), "EUR"),
    (re.compile(r"£|GBP", re.IGNORECASE), "GBP"),
]


def _normalize_currency(raw: str | None) -> str:
    """Return 3-letter currency code. Default INR if unknown or India-looking."""
    if not raw or not str(raw).strip():
        return "INR"
    s = str(raw).strip().upper()
    if len(s) == 3:
        return s
    for pat, code in _CURRENCY_FROM_PATTERN:
        if pat.search(raw or ""):
            return code
    return "INR"


def _parse_amount_value(val: Any) -> float | None:
    """Parse amount from LLM output: number, or string like '499', '₹ 499', '1,234.56'."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            return float(val)
        except (TypeError, ValueError):
            return None
    s = str(val).strip()
    if not s:
        return None
    # Strip common prefixes/suffixes (currency symbols, text)
    s = re.sub(r"^[^\d\-.]*", "", s)
    s = re.sub(r"[^\d\-.,]+$", "", s)
    s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _fallback_amount_currency_from_text(subject: str, body: str) -> tuple[float | None, str]:
    """Scan subject and body for first amount and infer currency. Return (amount, currency)."""
    text = f"{subject} {body}"
    for pat in _AMOUNT_CURRENCY_PATTERNS:
        m = pat.search(text)
        if m:
            amount_str = m.group(1).replace(",", "")
            try:
                amount = float(amount_str)
            except ValueError:
                continue
            if amount <= 0:
                continue
            currency = "INR"
            for cpat, code in _CURRENCY_FROM_PATTERN:
                if cpat.search(m.group(0)):
                    currency = code
                    break
            return (amount, currency)
    return (None, "INR")


def is_financial(subject: str, body: str) -> bool:
    """Use Ollama to classify if email is financial."""
    prompt = FINANCIAL_CLASSIFY_PROMPT.format(
        subject=_escape_format(subject[:500]),
        body=_escape_format(body[:4000]),
    )
    resp = call_ollama(prompt)
    data = parse_json_from_response(resp)
    if data is None or not isinstance(data, dict):
        return False
    val = data.get("is_financial")
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "yes", "1")
    return False


def extract_financial(subject: str, body: str) -> dict | None:
    """Use Ollama to extract structured financial data."""
    prompt = EXTRACT_PROMPT.format(
        subject=_escape_format(subject[:500]),
        body=_escape_format(body[:6000]),
    )
    resp = call_ollama(prompt)
    return parse_json_from_response(resp)


def process_from_cache(conn, *, skip_existing: bool = True) -> dict:
    """Process emails from the cache that are already classified as 'financial'. Restartable via checkpoint. Returns dict with counts and start_time."""
    start_time = time.monotonic()
    seen = get_checkpointed_message_ids(conn) if skip_existing else set()
    processed = 0
    skipped_already = 0
    skipped_empty = 0
    skipped_extract_failed = 0
    skipped_no_transaction = 0

    total = get_cached_email_count(only_classification="financial")
    if total == 0:
        return {
            "processed": 0,
            "skipped_already": 0,
            "skipped_empty": 0,
            "skipped_extract_failed": 0,
            "skipped_no_transaction": 0,
            "total": 0,
            "start_time": start_time,
        }
    print(f"Processing {total} financial emails from cache. Checkpoint: {len(seen)} already processed (will skip).", flush=True)
    print("Extracting with Ollama (one LLM call per email)...", flush=True)
    print("", flush=True)

    for i, row in enumerate(iter_cached_emails(only_classification="financial")):
        current = i + 1
        stored_id = row["email_message_id"]
        subject = row["subject"] or ""
        from_ = row["from_addr"] or ""
        to_ = row["to_addr"] or ""
        cc_ = row["cc_addr"] or ""
        date_header = row["date_header"] or ""
        body = row["body_plain"] or ""
        print(f"[ {current:>6}/{total} ] From: {from_[:70]!r} | Subject: {subject[:80]!r}", flush=True)

        if skip_existing and stored_id in seen:
            skipped_already += 1
            print(f"[ {current:>6}/{total} ] Skip (checkpoint: already processed)", flush=True)
            _maybe_summary(current, total, start_time, processed, skipped_already, skipped_empty, skipped_extract_failed, skipped_no_transaction)
            continue

        if not body and not subject:
            skipped_empty += 1
            checkpoint_mark_processed(conn, stored_id, "empty")
            seen.add(stored_id)
            print(f"[ {current:>6}/{total} ] Skip (no subject/body)", flush=True)
            _maybe_summary(current, total, start_time, processed, skipped_already, skipped_empty, skipped_extract_failed, skipped_no_transaction)
            continue

        print(f"[ {current:>6}/{total} ] Extracting...", flush=True)
        try:
            extracted = extract_financial(subject, body)
        except Exception as e:
            skipped_extract_failed += 1
            checkpoint_mark_processed(conn, stored_id, "error_extract")
            seen.add(stored_id)
            print(f"[ {current:>6}/{total} ] Error (extract): {e}", flush=True)
            _maybe_summary(current, total, start_time, processed, skipped_already, skipped_empty, skipped_extract_failed, skipped_no_transaction)
            continue

        if not extracted:
            skipped_extract_failed += 1
            checkpoint_mark_processed(conn, stored_id, "extract_failed")
            seen.add(stored_id)
            print(f"[ {current:>6}/{total} ] Skip (extract returned no JSON)", flush=True)
            _maybe_summary(current, total, start_time, processed, skipped_already, skipped_empty, skipped_extract_failed, skipped_no_transaction)
            continue

        type_ = extracted.get("type") or "other"
        if type_ not in ("transaction", "subscription", "refund", "investment", "other"):
            type_ = "other"
        amount = _parse_amount_value(extracted.get("amount"))
        currency_raw = extracted.get("currency")
        currency = _normalize_currency(currency_raw) if currency_raw else ""
        # Fallback: when amount or currency missing, try to extract from subject/body
        if amount is None or not currency:
            fallback_amt, fallback_curr = _fallback_amount_currency_from_text(subject, body)
            if amount is None and fallback_amt is not None:
                amount = fallback_amt
            if not currency and fallback_curr:
                currency = fallback_curr
        if not currency:
            currency = "INR"
        # Skip emails with no transaction data (no amount found)
        if amount is None:
            skipped_no_transaction += 1
            checkpoint_mark_processed(conn, stored_id, "no_transaction")
            seen.add(stored_id)
            print(f"[ {current:>6}/{total} ] Skip (no transaction data / no amount)", flush=True)
            _maybe_summary(current, total, start_time, processed, skipped_already, skipped_empty, skipped_extract_failed, skipped_no_transaction)
            continue
        provider = str(extracted.get("provider") or "")[:40]
        direction_raw = extracted.get("direction")
        direction = str(direction_raw).strip().lower() if isinstance(direction_raw, str) else ""
        if direction not in ("credit", "debit"):
            direction = ""
        amt_str = f" {currency} {amount}" if amount is not None else ""
        dir_str = f" [{direction}]" if direction else ""

        insert_entry(
            conn,
            email_message_id=stored_id,
            type_=type_,
            provider=extracted.get("provider"),
            category=extracted.get("category"),
            date=extracted.get("date"),
            datetime_iso=extracted.get("datetime_iso"),
            amount=amount,
            currency=currency,
            description=extracted.get("description"),
            raw_subject=subject[:500],
            raw_snippet=body[:500],
            direction=direction or None,
        )
        checkpoint_mark_processed(conn, stored_id, "saved")
        processed += 1
        seen.add(stored_id)
        print(f"[ {current:>6}/{total} ] Saved: {type_}{dir_str} | {provider}{amt_str} | {_elapsed(start_time)}", flush=True)
        _maybe_summary(current, total, start_time, processed, skipped_already, skipped_empty, skipped_extract_failed, skipped_no_transaction)

    return {
        "processed": processed,
        "skipped_already": skipped_already,
        "skipped_empty": skipped_empty,
        "skipped_extract_failed": skipped_extract_failed,
        "skipped_no_transaction": skipped_no_transaction,
        "total": total,
        "start_time": start_time,
    }


def _maybe_summary(
    current: int,
    total: int,
    start_time: float,
    processed: int,
    skipped_already: int,
    skipped_empty: int = 0,
    skipped_extract_failed: int = 0,
    skipped_no_transaction: int = 0,
) -> None:
    if current % STATUS_INTERVAL == 0 or current == total:
        _status_line(
            current,
            total,
            saved=processed,
            skipped_already=skipped_already,
            skipped_empty=skipped_empty,
            skipped_extract_failed=skipped_extract_failed,
            skipped_no_transaction=skipped_no_transaction,
            start_time=start_time,
        )
        if current < total:
            print("", flush=True)


def main() -> int:
    if get_cached_email_count(only_classification="financial") == 0:
        print("No financial emails in cache. Run build_email_cache.py then classify_financial_emails.py first.", file=sys.stderr)
        return 1
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = get_connection()
    init_db(conn)
    backfilled = backfill_checkpoint_from_entries(conn)
    if backfilled:
        print(f"Checkpoint: backfilled {backfilled} existing entries (resume-safe).", flush=True)
    print(f"DB:   {DB_PATH}", flush=True)
    print("", flush=True)
    result = process_from_cache(conn)
    conn.close()
    elapsed = _elapsed(result["start_time"])
    print("", flush=True)
    print("=" * 60, flush=True)
    print("DONE", flush=True)
    print(f"  Financial (cached):  {result['total']}", flush=True)
    print(f"  Saved:               {result['processed']}", flush=True)
    print(f"  Already (checkpoint): {result['skipped_already']}", flush=True)
    print(f"  No content:          {result['skipped_empty']}", flush=True)
    print(f"  Extract failed:      {result['skipped_extract_failed']}", flush=True)
    print(f"  No transaction data: {result['skipped_no_transaction']}", flush=True)
    print(f"  Time:                {elapsed}", flush=True)
    print("=" * 60, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
