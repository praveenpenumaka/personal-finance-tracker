# Personal Financial Agent (using emails)

A **personal financial agent** that uses your **email** to track and understand your finances. It ingests mail from an mbox export (e.g. Gmail “All Mail”), extracts transactions and financial events, stores them in a local SQLite database, and can produce summaries and a simple dashboard—all on your machine with no data sent elsewhere.

## Goals

- **Email as source of truth** – Use existing transaction emails (banks, cards, payments, subscriptions) instead of linking bank APIs.
- **Local-first** – All processing is local: mbox files, SQLite, and optional Ollama for extraction. No cloud upload of your data. Run the scripts with no network (e.g. disconnect or use a local-only Ollama) so that no data is copied or queried off your machine.
- **Structured financial data** – Parse and categorize entries (amount, date, provider, category) and persist them for querying and reporting.
- **Summaries and dashboard** – Aggregate data and generate a local dashboard (e.g. spending by category, over time).

## How it works

1. **Mail input** – You provide an mbox file (e.g. from Gmail “Download your data” or another client). Paths are configured in `financial_email_config.py` or via environment variables.
2. **Extraction** – The pipeline reads emails and extracts financial information (transactions, payments, refunds, etc.), optionally using **Ollama** for smarter parsing and categorization.
3. **Storage** – Extracted entries are stored in a local **SQLite** database (`financial_entries`: type, provider, category, date, amount, description, etc.).
4. **Output** – Aggregated JSON and an HTML dashboard can be generated for a high-level view of your finances.

## Prerequisites

- **Python 3.12** – The project is pinned to 3.12 (see `pyproject.toml` and `.python-version`). With uv, `uv sync` will use 3.12 for the project venv.
- **[uv](https://docs.astral.sh/uv/)** – Python package and env manager (install: `curl -LsSf https://astral.sh/uv/install.sh | sh` or `pip install uv`)
- **Ollama** (optional) – For LLM-assisted extraction; install and run locally ([ollama.com](https://ollama.com)), e.g. `ollama pull llama3.2`
- **Mbox export** – Export your mail to mbox (e.g. Gmail Takeout) and place the file in `maildata/` or set `MBOX_DIR` / `MBOX_FILE` (see Configuration).

## Setup (uv)

From the project root:

```bash
cd lg-fintech
uv sync
```

This creates a virtual environment (e.g. `.venv`) and installs dependencies. Use `uv run` to run scripts without activating the venv.

## Configuration

Edit `financial_email_config.py` or use environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `MBOX_DIR` | `maildata/` (project-relative) | Directory containing your mbox file(s) |
| `MBOX_FILE` | `All mail Including Spam and Trash-002.mbox` | Mbox filename (or pattern) |
| `FINANCIAL_DB` | `financial_data.db` | SQLite database path |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama API base URL |
| `OLLAMA_MODEL` | `llama3.2` | Ollama model for extraction |

Output (aggregated JSON, dashboard HTML) is written to `output/` by default.

## Privacy and what not to commit

- **Keep your data local.** Put your mbox file in `maildata/` (or set `MBOX_DIR` / `MBOX_FILE`). **Do not commit** `maildata/`, `*.db` files, or `output/` to version control—they contain your emails and financial data. The repo’s `.gitignore` is set up to exclude them.
- All processing is on your machine; no email or financial data is sent elsewhere. Ollama runs locally when used.

## Running

1. **Process emails** (reads mbox, filters non-financial with Ollama, extracts structured data with Ollama, stores in SQLite). Requires Ollama running locally, e.g. `ollama serve` and `ollama pull llama3.2`:

   ```bash
   uv run python process_emails.py
   ```

   The database is created automatically. Already-processed emails (by `Message-ID`) are skipped on re-runs.

2. **Aggregate and build dashboard**:

   ```bash
   uv run python aggregate.py
   ```

   This writes `output/aggregated.json` and `output/dashboard.html`.

3. **View the dashboard** – Open `output/dashboard.html` in your browser (file://). Data is embedded in the HTML so it works fully offline.

## Project layout

```
lg-fintech/
├── .python-version       # Pins Python to 3.12 (for uv)
├── agent.py              # LangGraph agent (legacy: top gainers web-search pipeline)
├── process_emails.py     # Mbox → filter financial → Ollama extract → SQLite
├── aggregate.py          # SQLite → aggregated JSON + dashboard HTML
├── financial_email_config.py   # Paths and settings for the email-based financial pipeline
├── financial_db.py       # SQLite schema and helpers for financial_entries
├── maildata/             # Place your mbox export(s) here (or set MBOX_DIR)
├── output/               # Generated aggregated.json and dashboard.html
├── pyproject.toml        # Project and dependencies (uv)
├── uv.lock               # Lock file (after uv sync)
└── README.md
```

## Useful uv commands

| Command | Description |
|--------|-------------|
| `uv sync` | Create/update venv and install dependencies |
| `uv run python <script>` | Run script in project env (no activate needed) |
| `uv add <package>` | Add a dependency and update lockfile |
| `uv lock` | Refresh lock file from pyproject.toml |

## Legacy: Top Gainers agent

The repo still includes `agent.py`, a LangGraph pipeline that searches the web for top stock gainers (e.g. Indian market), crawls pages, and summarizes with Ollama. Run it with:

```bash
uv run python agent.py
```

See the script’s docstring and code for options (streaming, run until node, custom graph with checkpointer, etc.). This is separate from the email-based personal financial agent described above.
