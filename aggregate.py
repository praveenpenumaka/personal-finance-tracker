#!/usr/bin/env python3
"""
Aggregate financial data from SQLite and write JSON + dashboard HTML.
All data stays on this machine. Dashboard HTML embeds data so it works offline (file://).
"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from financial_email_config import AGGREGATED_JSON, DB_PATH, OUTPUT_DIR, DASHBOARD_HTML
from financial_db import get_connection, get_all_entries

# Number of top debits/credits to keep for anomaly view
TOP_N_ANOMALIES = 20
# Max months to include in by_year_month (recent window)
BY_YEAR_MONTH_LIMIT = 120  # 10 years


def _parse_year_month(date_str):
    """Extract (year, month) from date. month 1-12 or None if only year. Return (None, None) if unparseable."""
    if not date_str or not isinstance(date_str, str):
        return (None, None)
    s = str(date_str).strip()
    # YYYY-MM-DD or YYYY-MM
    m = re.match(r"^(\d{4})(?:-(\d{1,2}))?(?:-\d{1,2})?.*$", s)
    if m:
        year = int(m.group(1))
        month = int(m.group(2)) if m.group(2) else None
        if month is not None and (month < 1 or month > 12):
            month = None
        return (year, month)
    # YYYY only
    if re.match(r"^\d{4}$", s):
        return (int(s), None)
    return (None, None)


def aggregate(conn) -> dict:
    """Build aggregated view: by type, by provider, by category, subscriptions summary, totals,
    by year, by year-month, direction-aware in/out, category by year, subscription by year,
    top debits/credits, savings rate. Entries with empty or invalid amount are skipped."""
    rows = get_all_entries(conn)
    by_type = defaultdict(list)
    by_provider = defaultdict(list)
    by_category = defaultdict(list)
    subscriptions = []
    transactions = []
    refunds = []
    entries_with_amount = []
    total_in = 0.0
    total_out = 0.0
    currency_totals = defaultdict(lambda: {"in": 0.0, "out": 0.0})
    # Time-based: year -> { in, out, count }; (year, month) -> { in, out, count }
    by_year = defaultdict(lambda: {"in": 0.0, "out": 0.0, "count": 0})
    by_year_month = defaultdict(lambda: {"in": 0.0, "out": 0.0, "count": 0})
    # category by year: year -> category -> sum amount
    by_category_by_year = defaultdict(lambda: defaultdict(float))
    subscription_by_year = defaultdict(float)
    # For top debits/credits (entries with amount)
    list_debits = []
    list_credits = []

    for r in rows:
        row = dict(r)
        amount = row.get("amount")
        if amount is None or amount == "":
            continue
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            continue
        currency = (row.get("currency") or "INR").upper()
        type_ = row.get("type") or "other"
        direction = (row.get("direction") or "").strip().lower()
        # Direction-aware: credit -> in, debit -> out; else use type heuristic
        if direction == "credit":
            is_in = True
        elif direction == "debit":
            is_in = False
        else:
            is_in = type_ == "refund"
        entries_with_amount.append(row)

        by_type[type_].append(row)
        if row.get("provider"):
            by_provider[row["provider"]].append(row)
        if row.get("category"):
            by_category[row["category"]].append(row)

        if is_in:
            total_in += amount
            currency_totals[currency]["in"] += amount
            list_credits.append((amount, row))
        else:
            total_out += amount
            currency_totals[currency]["out"] += amount
            list_debits.append((amount, row))

        if type_ == "subscription":
            subscriptions.append(row)
            subscription_by_year[_parse_year_month(row.get("date") or "")[0]] += amount
        elif type_ == "refund":
            refunds.append(row)
        else:
            transactions.append(row)

        year, month = _parse_year_month(row.get("date") or "")
        if year is not None:
            by_year[year]["count"] += 1
            if is_in:
                by_year[year]["in"] += amount
            else:
                by_year[year]["out"] += amount
            if month is not None:
                by_year_month[(year, month)]["count"] += 1
                if is_in:
                    by_year_month[(year, month)]["in"] += amount
                else:
                    by_year_month[(year, month)]["out"] += amount
        if year is not None and row.get("category"):
            by_category_by_year[year][row["category"]] += amount

    # Subscription summary: unique providers with total spent
    sub_by_provider = defaultdict(lambda: {"count": 0, "amount": 0.0, "currency": "INR"})
    for s in subscriptions:
        p = s.get("provider") or "Unknown"
        sub_by_provider[p]["count"] += 1
        amt = s.get("amount") or 0
        try:
            amt = float(amt)
        except (TypeError, ValueError):
            amt = 0
        sub_by_provider[p]["amount"] += amt
        if s.get("currency"):
            sub_by_provider[p]["currency"] = (s.get("currency") or "INR").upper()

    # By year as list with savings rate
    by_year_list = []
    for y in sorted(by_year.keys()):
        d = by_year[y]
        in_ = d["in"]
        out_ = d["out"]
        savings_pct = round((in_ - out_) / in_ * 100, 1) if in_ and in_ > 0 else None
        by_year_list.append({
            "year": y,
            "total_in": round(in_, 2),
            "total_out": round(out_, 2),
            "net": round(in_ - out_, 2),
            "count": d["count"],
            "savings_rate_pct": savings_pct,
        })

    # By year-month as list (recent first, limit size)
    ymm_list = [
        {"year": y, "month": m, "total_in": round(d["in"], 2), "total_out": round(d["out"], 2), "count": d["count"]}
        for (y, m), d in sorted(by_year_month.items(), key=lambda x: (-x[0][0], -x[0][1] or 0))
    ]
    by_year_month_list = ymm_list[:BY_YEAR_MONTH_LIMIT]

    # Category by year: list of { year, category, amount } for top categories per year
    category_by_year_list = []
    for y in sorted(by_category_by_year.keys()):
        for cat, amt in sorted(by_category_by_year[y].items(), key=lambda x: -x[1])[:15]:
            category_by_year_list.append({"year": y, "category": cat, "amount": round(amt, 2)})

    subscription_by_year_list = [
        {"year": y, "amount": round(amt, 2)}
        for y, amt in sorted((k, v) for k, v in subscription_by_year.items() if k is not None)
    ]

    # Top debits and credits (by amount)
    list_debits.sort(key=lambda x: -x[0])
    list_credits.sort(key=lambda x: -x[0])
    top_debits = [row for _, row in list_debits[:TOP_N_ANOMALIES]]
    top_credits = [row for _, row in list_credits[:TOP_N_ANOMALIES]]

    return {
        "summary": {
            "total_entries": len(entries_with_amount),
            "total_subscriptions": len(subscriptions),
            "total_transactions": len(transactions),
            "total_refunds": len(refunds),
            "total_out": round(total_out, 2),
            "total_in": round(total_in, 2),
            "net": round(total_in - total_out, 2),
            "savings_rate_pct": round((total_in - total_out) / total_in * 100, 1) if total_in and total_in > 0 else None,
            "by_currency": {k: dict(v) for k, v in currency_totals.items()},
        },
        "by_year": by_year_list,
        "by_year_month": by_year_month_list,
        "by_category_by_year": category_by_year_list,
        "subscription_by_year": subscription_by_year_list,
        "top_debits": top_debits,
        "top_credits": top_credits,
        "subscriptions_summary": [
            {"provider": p, **v}
            for p, v in sorted(sub_by_provider.items(), key=lambda x: -x[1]["amount"])
        ],
        "by_type": {k: v for k, v in by_type.items()},
        "by_provider": {k: v for k, v in by_provider.items()},
        "by_category": {k: v for k, v in by_category.items()},
        "subscriptions": subscriptions,
        "transactions": transactions,
        "refunds": refunds,
        "all_entries": entries_with_amount,
    }


def serialize_for_json(obj):
    """Convert rows (sqlite3.Row / dict) and other types to JSON-serializable form."""
    if hasattr(obj, "keys"):
        return {k: serialize_for_json(obj[k]) for k in obj.keys()}
    if isinstance(obj, list):
        return [serialize_for_json(x) for x in obj]
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    return str(obj)


def build_dashboard_html(aggregated: dict) -> str:
    """Single HTML file with embedded JSON so it works offline (file://)."""
    data_json = json.dumps(serialize_for_json(aggregated), indent=2)
    # Embed in application/json script to avoid </script> in data breaking the page
    data_escaped = data_json.replace("</script>", "<\\/script>")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Financial overview</title>
  <style>
    :root {{ --bg: #0f1419; --card: #1a2332; --text: #e6edf3; --muted: #8b949e; --accent: #58a6ff; --green: #3fb950; --red: #f85149; }}
    * {{ box-sizing: border-box; }}
    body {{ font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 1rem; line-height: 1.5; }}
    h1 {{ font-size: 1.5rem; margin-bottom: 1rem; }}
    h2 {{ font-size: 1.1rem; margin: 1rem 0 0.5rem; color: var(--muted); }}
    .cards {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 0.75rem; margin-bottom: 1rem; }}
    .card {{ background: var(--card); border-radius: 8px; padding: 1rem; border: 1px solid rgba(255,255,255,0.06); }}
    .card .value {{ font-size: 1.25rem; font-weight: 600; }}
    .card .label {{ font-size: 0.85rem; color: var(--muted); }}
    .out {{ color: var(--red); }}
    .in {{ color: var(--green); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
    th, td {{ text-align: left; padding: 0.5rem 0.75rem; border-bottom: 1px solid rgba(255,255,255,0.06); }}
    th {{ color: var(--muted); font-weight: 500; }}
    .amount {{ text-align: right; font-variant-numeric: tabular-nums; }}
    section {{ margin-bottom: 2rem; }}
    .provider-list {{ display: grid; gap: 0.5rem; }}
    .provider-row {{ display: flex; justify-content: space-between; align-items: center; padding: 0.5rem 0.75rem; background: var(--card); border-radius: 6px; }}
  </style>
</head>
<body>
  <h1>Financial overview</h1>
  <div id="root">Loading…</div>
  <script type="application/json" id="aggregated-data">{data_escaped}</script>
  <script>
    const AGGREGATED = JSON.parse(document.getElementById("aggregated-data").textContent);
    const root = document.getElementById("root");

    function fmtNum(n) {{
      if (n == null || Number.isNaN(n)) return "—";
      return Number(n).toLocaleString("en-IN", {{ maximumFractionDigits: 2 }});
    }}
    function fmtDate(s) {{
      if (!s) return "—";
      return s;
    }}

    const s = AGGREGATED.summary || {{}};
    const subs = AGGREGATED.subscriptions_summary || [];
    const entries = AGGREGATED.all_entries || [];
    const byYear = AGGREGATED.by_year || [];
    const topDebits = AGGREGATED.top_debits || [];
    const topCredits = AGGREGATED.top_credits || [];
    const subByYear = AGGREGATED.subscription_by_year || [];

    let html = "<section><h2>Summary</h2><div class=\\"cards\\">";
    html += "<div class=\\"card\\"><span class=\\"label\\">Total entries</span><div class=\\"value\\">" + (s.total_entries || 0) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Subscriptions</span><div class=\\"value\\">" + (s.total_subscriptions || 0) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Transactions</span><div class=\\"value\\">" + (s.total_transactions || 0) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Refunds</span><div class=\\"value\\">" + (s.total_refunds || 0) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Total in (credits)</span><div class=\\"value in\\">" + fmtNum(s.total_in) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Total out (debits)</span><div class=\\"value out\\">" + fmtNum(s.total_out) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Net</span><div class=\\"value\\">" + fmtNum(s.net) + "</div></div>";
    html += "<div class=\\"card\\"><span class=\\"label\\">Savings rate</span><div class=\\"value\\">" + (s.savings_rate_pct != null ? s.savings_rate_pct + "%" : "—") + "</div></div>";
    html += "</div></section>";

    html += "<section><h2>By year</h2><table><thead><tr><th>Year</th><th>In</th><th>Out</th><th>Net</th><th>Count</th><th>Savings %</th></tr></thead><tbody>";
    byYear.slice().reverse().forEach(function (r) {{
      html += "<tr><td>" + r.year + "</td><td class=\\"amount in\\">" + fmtNum(r.total_in) + "</td><td class=\\"amount out\\">" + fmtNum(r.total_out) + "</td><td class=\\"amount\\">" + fmtNum(r.net) + "</td><td>" + (r.count || 0) + "</td><td>" + (r.savings_rate_pct != null ? r.savings_rate_pct + "%" : "—") + "</td></tr>";
    }});
    if (byYear.length === 0) html += "<tr><td colspan=\\"6\\">No dated entries.</td></tr>";
    html += "</tbody></table></section>";

    html += "<section><h2>Subscription spend by year</h2><table><thead><tr><th>Year</th><th>Amount</th></tr></thead><tbody>";
    subByYear.forEach(function (r) {{
      html += "<tr><td>" + r.year + "</td><td class=\\"amount out\\">" + fmtNum(r.amount) + "</td></tr>";
    }});
    if (subByYear.length === 0) html += "<tr><td colspan=\\"2\\">No subscription data by year.</td></tr>";
    html += "</tbody></table></section>";

    html += "<section><h2>Subscriptions by provider</h2><div class=\\"provider-list\\">";
    subs.forEach(function (row) {{
      html += "<div class=\\"provider-row\\"><span>" + (row.provider || "—") + "</span><span class=\\"amount out\\">" + (row.currency || "INR") + " " + fmtNum(row.amount) + " (" + (row.count || 0) + ")</span></div>";
    }});
    if (subs.length === 0) html += "<p class=\\"muted\\">No subscriptions extracted yet.</p>";
    html += "</div></section>";

    html += "<section><h2>Top debits (largest outflows)</h2><table><thead><tr><th>Date</th><th>Provider</th><th>Category</th><th>Amount</th><th>Description</th></tr></thead><tbody>";
    topDebits.forEach(function (e) {{
      html += "<tr><td>" + fmtDate(e.date) + "</td><td>" + (e.provider || "—") + "</td><td>" + (e.category || "—") + "</td><td class=\\"amount out\\">" + (e.currency || "") + " " + fmtNum(e.amount) + "</td><td>" + (e.description || e.raw_subject || "—").slice(0, 50) + "</td></tr>";
    }});
    if (topDebits.length === 0) html += "<tr><td colspan=\\"5\\">No debits.</td></tr>";
    html += "</tbody></table></section>";

    html += "<section><h2>Top credits (largest inflows)</h2><table><thead><tr><th>Date</th><th>Provider</th><th>Category</th><th>Amount</th><th>Description</th></tr></thead><tbody>";
    topCredits.forEach(function (e) {{
      html += "<tr><td>" + fmtDate(e.date) + "</td><td>" + (e.provider || "—") + "</td><td>" + (e.category || "—") + "</td><td class=\\"amount in\\">" + (e.currency || "") + " " + fmtNum(e.amount) + "</td><td>" + (e.description || e.raw_subject || "—").slice(0, 50) + "</td></tr>";
    }});
    if (topCredits.length === 0) html += "<tr><td colspan=\\"5\\">No credits.</td></tr>";
    html += "</tbody></table></section>";

    html += "<section><h2>Recent entries</h2><table><thead><tr><th>Date</th><th>Type</th><th>Provider</th><th>Category</th><th>Amount</th><th>Currency</th><th>Description</th></tr></thead><tbody>";
    (entries.slice(0, 100)).forEach(function (e) {{
      html += "<tr><td>" + fmtDate(e.date) + "</td><td>" + (e.type || "—") + "</td><td>" + (e.provider || "—") + "</td><td>" + (e.category || "—") + "</td><td class=\\"amount\\">" + fmtNum(e.amount) + "</td><td>" + (e.currency || "—") + "</td><td>" + (e.description || e.raw_subject || "—").slice(0, 60) + "</td></tr>";
    }});
    html += "</tbody></table></section>";
    root.innerHTML = html;
  </script>
</body>
</html>
"""


def main() -> int:
    if not DB_PATH.exists():
        print(f"DB not found: {DB_PATH}. Run process_emails.py first.", file=sys.stderr)
        return 1
    conn = get_connection()
    agg = aggregate(conn)
    conn.close()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(AGGREGATED_JSON, "w", encoding="utf-8") as f:
        json.dump(serialize_for_json(agg), f, indent=2)
    html = build_dashboard_html(agg)
    DASHBOARD_HTML.write_text(html, encoding="utf-8")
    print(f"Wrote {AGGREGATED_JSON} and {DASHBOARD_HTML}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
