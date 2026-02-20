"""
Configuration for the financial email pipeline.
All paths and URLs are local; no data is sent off this machine.
"""
import os
from pathlib import Path

# Directory containing mbox file(s). Can override with env MBOX_DIR.
BASE_DIR = Path(__file__).resolve().parent
MBOX_DIR = Path(os.environ.get("MBOX_DIR", BASE_DIR / "maildata"))
# Single mbox file or glob pattern; script will use MBOX_DIR / MBOX_FILE
MBOX_FILE = os.environ.get("MBOX_FILE", "All mail Including Spam and Trash-002.mbox")

# SQLite database path (local only)
DB_PATH = Path(os.environ.get("FINANCIAL_DB", BASE_DIR / "financial_data.db"))

# Email cache DB: raw email details copied from mbox for processing without re-reading mbox
EMAIL_CACHE_DB_PATH = Path(
    os.environ.get("EMAIL_CACHE_DB", BASE_DIR / "email_cache.db")
)

# Rules for pre-filtering emails (labels/sender allow/reject); user-editable JSON
RULES_JSON_PATH = Path(
    os.environ.get("FINANCIAL_RULES_JSON", BASE_DIR / "financial_email_rules.json")
)

# Ollama (local only; must run on this machine for offline use)
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")

# Output for aggregate and dashboard
OUTPUT_DIR = BASE_DIR / "output"
AGGREGATED_JSON = OUTPUT_DIR / "aggregated.json"
DASHBOARD_HTML = OUTPUT_DIR / "dashboard.html"
