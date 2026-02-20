"""
SQLite schema and helpers for financial data from emails.
All data stays on this machine.
Checkpoint table allows restartable processing: once an email is in the checkpoint,
it will be skipped on resume (no re-classify/re-extract).

Stored email_message_id is always a consistent SHA-256 hex hash of the raw message id.
"""
import hashlib
import sqlite3
from pathlib import Path
from typing import Any


def hash_email_message_id(email_message_id: str) -> str:
    """Return a consistent SHA-256 hex hash of the message id. Use this for all DB storage and lookups."""
    return hashlib.sha256(email_message_id.encode("utf-8", errors="replace")).hexdigest()

from financial_email_config import DB_PATH, EMAIL_CACHE_DB_PATH

# Max chars to store in email cache body (enough for processing without mbox)
EMAIL_CACHE_BODY_MAX_CHARS = 500_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS financial_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_message_id TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL,
    provider TEXT,
    category TEXT,
    date TEXT,
    datetime_iso TEXT,
    amount REAL,
    currency TEXT,
    description TEXT,
    raw_subject TEXT,
    raw_snippet TEXT,
    direction TEXT,
    processed_at TEXT DEFAULT CURRENT_TIMESTAMP,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_financial_entries_type ON financial_entries(type);
CREATE INDEX IF NOT EXISTS idx_financial_entries_date ON financial_entries(date);
CREATE INDEX IF NOT EXISTS idx_financial_entries_provider ON financial_entries(provider);
CREATE INDEX IF NOT EXISTS idx_financial_entries_category ON financial_entries(category);
CREATE INDEX IF NOT EXISTS idx_financial_entries_direction ON financial_entries(direction);

-- Checkpoint: every email we've ever processed (saved or skipped). Enables resume.
CREATE TABLE IF NOT EXISTS processing_checkpoint (
    email_message_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    processed_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_checkpoint_processed_at ON processing_checkpoint(processed_at);
"""

# Separate DB: cache of raw email details for processing without re-reading mbox
# classification: 'financial' | 'non_financial' | 'rule_filtered' | 'empty' | 'error_classify' | NULL (not yet classified)
EMAIL_CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS email_cache (
    email_message_id TEXT PRIMARY KEY,
    raw_message_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    from_addr TEXT NOT NULL,
    to_addr TEXT,
    cc_addr TEXT,
    date_header TEXT,
    body_plain TEXT,
    received_at TEXT,
    cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
    classification TEXT,
    gmail_labels TEXT
);
CREATE INDEX IF NOT EXISTS idx_email_cache_received_at ON email_cache(received_at);
CREATE INDEX IF NOT EXISTS idx_email_cache_cached_at ON email_cache(cached_at);
"""


def _normalize_direction(direction: str | None) -> str:
    """Return 'credit', 'debit', or '' for unknown."""
    if not direction or not str(direction).strip():
        return ""
    d = str(direction).strip().lower()
    if d in ("credit", "debit"):
        return d
    return ""


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection | None = None) -> None:
    c = conn or get_connection()
    try:
        c.executescript(SCHEMA)
        # Migration: add direction column for existing DBs
        cur = c.execute("PRAGMA table_info(financial_entries)")
        columns = [row[1] for row in cur.fetchall()]
        if "direction" not in columns:
            c.execute("ALTER TABLE financial_entries ADD COLUMN direction TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS idx_financial_entries_direction ON financial_entries(direction)")
        if conn is None:
            c.commit()
    finally:
        if conn is None:
            c.close()


def insert_entry(
    conn: sqlite3.Connection,
    email_message_id: str,
    type_: str,
    provider: str | None = None,
    category: str | None = None,
    date: str | None = None,
    datetime_iso: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
    description: str | None = None,
    raw_subject: str | None = None,
    raw_snippet: str | None = None,
    direction: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO financial_entries
        (email_message_id, type, provider, category, date, datetime_iso, amount, currency, description, raw_subject, raw_snippet, direction)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            email_message_id,
            type_,
            provider or "",
            category or "",
            date or "",
            datetime_iso or "",
            amount,
            currency or "",
            description or "",
            raw_subject or "",
            raw_snippet or "",
            _normalize_direction(direction),
        ),
    )
    conn.commit()
    return cur.lastrowid or 0


def get_all_entries(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM financial_entries ORDER BY date DESC, id DESC"
    )
    return [dict(row) for row in cur.fetchall()]


def known_message_ids(conn: sqlite3.Connection) -> set[str]:
    cur = conn.execute("SELECT email_message_id FROM financial_entries")
    return {row[0] for row in cur.fetchall()}


def get_checkpointed_message_ids(conn: sqlite3.Connection) -> set[str]:
    """All email_message_ids already processed (saved or skipped). Used for resume."""
    cur = conn.execute("SELECT email_message_id FROM processing_checkpoint")
    return {row[0] for row in cur.fetchall()}


def checkpoint_mark_processed(
    conn: sqlite3.Connection,
    email_message_id: str,
    status: str,
) -> None:
    """Record that this email was processed (saved or skipped). Idempotent."""
    conn.execute(
        "INSERT OR REPLACE INTO processing_checkpoint (email_message_id, status) VALUES (?, ?)",
        (email_message_id, status),
    )
    conn.commit()


def backfill_checkpoint_from_entries(conn: sqlite3.Connection) -> int:
    """One-time: add existing financial_entries to checkpoint so they are skipped on resume. Returns count added."""
    before = conn.total_changes
    conn.execute(
        """
        INSERT OR IGNORE INTO processing_checkpoint (email_message_id, status)
        SELECT email_message_id, 'saved' FROM financial_entries
        """
    )
    conn.commit()
    return conn.total_changes - before


# ---------- Email cache DB (separate file for raw email copy) ----------


def get_cache_connection(cache_path: Path | None = None) -> sqlite3.Connection:
    """Connection to the email cache database (separate from main financial DB)."""
    path = cache_path or EMAIL_CACHE_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    # Timeout 30s so a writer can wait if another connection is reading (e.g. iterator).
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    # WAL allows concurrent read (classify iterator) and write (update_email_cache_classification).
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_email_cache_db(conn: sqlite3.Connection | None = None) -> None:
    """Create email_cache table if missing; add classification column if it doesn't exist (migration)."""
    c = conn or get_cache_connection()
    try:
        c.executescript(EMAIL_CACHE_SCHEMA)
        # Migration: add classification column for existing DBs created before this column existed
        cur = c.execute("PRAGMA table_info(email_cache)")
        columns = [row[1] for row in cur.fetchall()]
        if "classification" not in columns:
            c.execute("ALTER TABLE email_cache ADD COLUMN classification TEXT")
        if "gmail_labels" not in columns:
            c.execute("ALTER TABLE email_cache ADD COLUMN gmail_labels TEXT")
        # Ensure index exists (new DBs have column from schema; old DBs got it from ALTER above)
        c.execute("CREATE INDEX IF NOT EXISTS idx_email_cache_classification ON email_cache(classification)")
        if conn is None:
            c.commit()
    finally:
        if conn is None:
            c.close()


def email_in_cache(conn: sqlite3.Connection, email_message_id: str) -> bool:
    """Return True if this email_message_id is already in the cache."""
    row = conn.execute(
        "SELECT 1 FROM email_cache WHERE email_message_id = ? LIMIT 1",
        (email_message_id,),
    ).fetchone()
    return row is not None


def insert_email_cache(
    conn: sqlite3.Connection,
    email_message_id: str,
    raw_message_id: str,
    subject: str,
    from_addr: str,
    to_addr: str | None = None,
    cc_addr: str | None = None,
    date_header: str | None = None,
    body_plain: str | None = None,
    received_at: str | None = None,
    classification: str | None = None,
    gmail_labels: str | None = None,
) -> None:
    """Insert one email's details in the cache only if not already present (no duplicates)."""
    if email_in_cache(conn, email_message_id):
        return
    if body_plain is not None and len(body_plain) > EMAIL_CACHE_BODY_MAX_CHARS:
        body_plain = body_plain[:EMAIL_CACHE_BODY_MAX_CHARS]
    conn.execute(
        """
        INSERT INTO email_cache
        (email_message_id, raw_message_id, subject, from_addr, to_addr, cc_addr, date_header, body_plain, received_at, classification, gmail_labels)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            email_message_id,
            raw_message_id or "",
            subject or "",
            from_addr or "",
            to_addr or "",
            cc_addr or "",
            date_header or "",
            body_plain or "",
            received_at or "",
            classification,
            gmail_labels or "",
        ),
    )
    conn.commit()


def update_email_cache_classification(
    conn: sqlite3.Connection,
    email_message_id: str,
    classification: str,
) -> None:
    """Set classification for a cached email. Values: financial, non_financial, rule_filtered, empty, error_classify."""
    conn.execute(
        "UPDATE email_cache SET classification = ? WHERE email_message_id = ?",
        (classification, email_message_id),
    )
    conn.commit()


def get_cached_email_count(
    cache_path: Path | None = None,
    *,
    only_classification: str | None = None,
    only_unclassified: bool = False,
) -> int:
    """Return number of emails in the cache. Optionally filter by classification = only_classification or classification IS NULL (only_unclassified)."""
    conn = get_cache_connection(cache_path)
    try:
        if only_unclassified:
            row = conn.execute("SELECT COUNT(*) AS n FROM email_cache WHERE classification IS NULL").fetchone()
        elif only_classification is not None:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM email_cache WHERE classification = ?",
                (only_classification,),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS n FROM email_cache").fetchone()
        return row["n"] if row else 0
    finally:
        conn.close()


def iter_cached_emails(
    conn: sqlite3.Connection | None = None,
    order_by: str = "received_at",
    *,
    only_classification: str | None = None,
    only_unclassified: bool = False,
):
    """Yield cached emails as dicts. Filter by only_classification (e.g. 'financial') or only_unclassified (classification IS NULL). order_by: received_at or cached_at."""
    col = "received_at" if order_by == "received_at" else "cached_at"
    c = conn or get_cache_connection()
    try:
        if only_unclassified:
            cur = c.execute(f"SELECT * FROM email_cache WHERE classification IS NULL ORDER BY {col} ASC")
        elif only_classification is not None:
            cur = c.execute(
                f"SELECT * FROM email_cache WHERE classification = ? ORDER BY {col} ASC",
                (only_classification,),
            )
        else:
            cur = c.execute(f"SELECT * FROM email_cache ORDER BY {col} ASC")
        for row in cur:
            yield dict(row)
    finally:
        if conn is None:
            c.close()
