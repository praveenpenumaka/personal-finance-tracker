#!/usr/bin/env bash
# Run the financial email pipeline in sequence. Stops on first failure.
# Usage: ./run_pipeline.sh   or   bash run_pipeline.sh

set -e
cd "$(dirname "$0")"

# Warn if not macOS (script tested on Mac only)
if [ "$(uname -s)" != "Darwin" ]; then
  echo "Warning: This script is not tested on $(uname -s). It is developed and tested on macOS only." >&2
  echo "Proceeding anyway. If you see issues, run the pipeline steps manually (see run.md)." >&2
  echo "" >&2
fi

# Ollama base URL (default from project config; override with OLLAMA_BASE_URL)
OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://localhost:11434}"

check_ollama() {
  if curl -sS -f --max-time 5 "${OLLAMA_BASE_URL}/api/tags" >/dev/null 2>&1; then
    return 0
  fi
  echo "Ollama is not running or not reachable at ${OLLAMA_BASE_URL}" >&2
  echo "" >&2
  echo "Steps to fix:" >&2
  echo "  1. Install Ollama from https://ollama.com if you haven't already." >&2
  echo "  2. Start the server:  ollama serve" >&2
  echo "  3. Pull a model (e.g.):  ollama pull llama3.2" >&2
  echo "" >&2
  echo "Then run this script again." >&2
  return 1
}

# Set MBOX_DIR and MBOX_FILE env variables
export MBOX_DIR=./maildata
export MBOX_FILE="All mail Including Spam and Trash-002.mbox"

# Prompt user to configure rules (JSON) if needed
RULES_JSON="financial_email_rules.json"
if [ -f "$RULES_JSON" ]; then
  echo "Using rules from $RULES_JSON. Edit this file to allow/reject by Gmail labels or sender (see _comment inside)."
else
  echo "Warning: $RULES_JSON not found. Classification will fail until you add it." >&2
  echo "Copy the example or create a file with a 'rules' array (see run.md or financial_email_rules.py)." >&2
  echo "Press Enter to continue anyway or Ctrl+C to abort." >&2
  read -r
fi
echo ""

echo "=== 1. Build email cache (mbox → email_cache.db) ==="
uv run python build_email_cache.py

echo ""
echo "=== 2. Classify emails (rules only) ==="
uv run python classify_financial_emails.py --rules-only

echo ""
echo "=== 3. Classify emails (LLM only; requires Ollama) ==="
check_ollama || exit 1
uv run python classify_financial_emails.py --llm-only

echo ""
echo "=== 4. Process financial emails (extract → SQLite) ==="
check_ollama || exit 1
uv run python process_emails.py

echo ""
echo "=== 5. Aggregate and build dashboard ==="
uv run python aggregate.py

echo ""
echo "=== Done. Open output/dashboard.html to view. ==="
