# How to run this project

The **personal finance tracker** runs as an email-based pipeline. The recommended way is to use the guided script **`run_pipeline.sh`**, which runs the steps in order and stops on the first failure. This document describes setup, then the script, then the individual steps for manual runs or troubleshooting.

---

## 1. Prerequisites

- **Python 3.12** (project is pinned in `.python-version`)
- **[uv](https://docs.astral.sh/uv/)** – `curl -LsSf https://astral.sh/uv/install.sh | sh` or `pip install uv`
- **Ollama** – Install from [ollama.com](https://ollama.com), then run `ollama serve` and pull a model, e.g. `ollama pull llama3.2`
- **Mbox export** – Your mail exported as mbox (e.g. [Gmail Takeout](https://takeout.google.com) → Mail → export as mbox)

---

## 2. One-time setup

From the project root:

```bash
cd personal-finance-tracker
uv sync
```

This creates a virtual environment and installs dependencies. You do **not** need to activate the venv.

Place your mbox file in the project:

- **Default:** Put the mbox file in `maildata/` and name it `All mail Including Spam and Trash-002.mbox` (or set `MBOX_DIR` / `MBOX_FILE` – see Configuration).

---

## 3. Configuration

Paths and Ollama settings are in `financial_email_config.py`. You can override them with environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `MBOX_DIR` | `maildata/` (under project) | Directory containing the mbox file |
| `MBOX_FILE` | `All mail Including Spam and Trash-002.mbox` | Mbox filename |
| `FINANCIAL_DB` | `financial_data.db` (project root) | SQLite database path |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama API URL (use for remote Ollama) |
| `OLLAMA_MODEL` | `llama3.2` | Ollama model used for classification and extraction |

Example (custom mbox path and DB):

```bash
export MBOX_DIR=/path/to/my/mail
export MBOX_FILE=Takeout-Mail.mbox
export FINANCIAL_DB=/path/to/my/financial_data.db
```

---

## 4. Run the pipeline

### Recommended: use the guided script

From the project root:

```bash
./run_pipeline.sh
```

(or `bash run_pipeline.sh`). The script runs the steps below in sequence (build cache → classify with rules → classify with LLM → process emails → aggregate). It checks that Ollama is reachable before the steps that need it and prints clear errors if something is missing. When it finishes, open `output/dashboard.html` in your browser.

If you need to run steps individually (e.g. to retry from a certain step or debug), use the manual steps below.

---

### Manual steps (run individually if needed)

#### Step 1: Build the email cache (from mbox)

First, populate the email cache from your mbox file:

```bash
uv run python build_email_cache.py
```

This reads the mbox from `MBOX_DIR` / `MBOX_FILE`, extracts headers and body from each email, and stores them in `email_cache.db`. Re-runs are safe (already-cached emails are skipped). You only need to run this when you have a new or updated mbox.

**If the cache is empty:** You'll see `Email cache is empty. Run build_email_cache.py first.` Run Step 1 above.

#### Step 2: Classify emails (rules + LLM → cache)

**Recommended: two runs** (rules first is fast; LLM only on the rest).

**2a) Rules only** (no Ollama needed; fast):

```bash
uv run python classify_financial_emails.py --rules-only
```

- Reads unclassified rows from the cache and applies rules only (`financial_email_rules.py`)
- Sets `empty` or `rule_filtered`; the rest stay unclassified for the next run

**2b) LLM only** (requires Ollama):

```bash
uv run python classify_financial_emails.py --llm-only
```

- Runs only on rows still unclassified after rules (fewer emails → fewer LLM calls)
- Sets `financial`, `non_financial`, or `error_classify`

**Single run (rules + LLM in one pass):** omit both flags: `uv run python classify_financial_emails.py`. Use this if you prefer one command; Ollama must be running.

**If Ollama is not running:** `--llm-only` (or the default single run) will fail. Start Ollama and ensure the model is pulled (`ollama pull llama3.2` or the model set in `OLLAMA_MODEL`).

#### Step 3: Process financial emails (extract → SQLite)

```bash
uv run python process_emails.py
```

This script:

- Reads from the **email cache** only rows with `classification = 'financial'`
- For each: extracts structured data (type, provider, category, date, amount, etc.) with Ollama and inserts into the SQLite DB
- Skips emails already in the checkpoint, so re-runs are safe and incremental

**If no financial emails in cache:** Run `build_email_cache.py` then `classify_financial_emails.py` first.

#### Step 4: Aggregate and build dashboard

After at least one successful run of `process_emails.py` (Step 3):

```bash
uv run python aggregate.py
```

This:

- Reads all entries from the SQLite database
- Writes `output/aggregated.json` (summary, by type/provider/category, subscriptions, transactions, refunds)
- Writes `output/dashboard.html` (single HTML file with embedded data, works offline)

If the DB doesn’t exist yet, you’ll see: `DB not found: ... Run process_emails.py first.`

#### Step 5: View the dashboard

Open the generated HTML in your browser (file:// is fine):

```bash
open output/dashboard.html
```

Or open `output/dashboard.html` from your file manager. No server needed; data is embedded in the page.

---

## 5. Run order summary

**To run everything:** use `./run_pipeline.sh` (recommended). It runs the pipeline steps below in order. For manual or partial runs, use this order:

| Order | Command | Purpose |
|-------|---------|--------|
| 1 | `uv sync` | One-time: install deps |
| 2 | `uv run python build_email_cache.py` | Mbox → email cache (`email_cache.db`) |
| 3a | `uv run python classify_financial_emails.py --rules-only` | Cache → rules only (fast; no Ollama) |
| 3b | `uv run python classify_financial_emails.py --llm-only` | Cache (unclassified only) → LLM → save classification (requires Ollama) |
| 4 | `uv run python process_emails.py` | Cache (financial only) → extract with Ollama → SQLite (requires Ollama) |
| 5 | `uv run python aggregate.py` | SQLite → `output/aggregated.json` + `output/dashboard.html` |
| 6 | Open `output/dashboard.html` | View summary and recent entries |

Re-running `build_email_cache.py` is safe (adds new emails to cache). Re-running `process_emails.py` is safe: new emails are processed, already-checkpointed ones skipped. After re-runs, run `aggregate.py` again to refresh the dashboard.

---

## 6. Using a remote Ollama

If Ollama runs on another machine:

```bash
export OLLAMA_BASE_URL=http://192.168.1.100:11434
uv run python process_emails.py
```

Use the same `OLLAMA_BASE_URL` when running `process_emails.py`; `aggregate.py` does not use Ollama.

---

## 7. Optional: initialize the database only

The database is created automatically on first `process_emails.py` run. If you want to create it (and tables) without processing:

```bash
uv run python -c "from financial_db import init_db; init_db()"
```
