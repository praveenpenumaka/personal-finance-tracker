"""
Rule-based pre-filter for financial emails. Rules are loaded from a JSON file.

Evaluated in order; first match wins. Each rule can use labels_contains and/or
sender_contains (all specified keys must match – AND). Set "reject": True or "allow": True.
All matching is case-insensitive substring.

Default: if no rule matches, the email is REJECTED (filtered out). Only emails that
match an "allow" rule (or don't match a "reject" rule when a reject matches first)
get through to the LLM.

Config: financial_email_rules.json (path from financial_email_config.RULES_JSON_PATH).
"""

import json
from pathlib import Path

from financial_email_config import RULES_JSON_PATH


def _load_rules() -> list[dict]:
    """Load rules from JSON file. Raises FileNotFoundError if file missing."""
    if not RULES_JSON_PATH.exists():
        raise FileNotFoundError(
            f"Rules file not found: {RULES_JSON_PATH}\n"
            "Create it from the example in the project root or run the pipeline once to see the prompt."
        )
    with open(RULES_JSON_PATH, encoding="utf-8") as f:
        data = json.load(f)
    rules = data.get("rules")
    if rules is None:
        raise ValueError(
            f"{RULES_JSON_PATH}: must contain a 'rules' array. See existing JSON for format."
        )
    if not isinstance(rules, list):
        raise ValueError(f"{RULES_JSON_PATH}: 'rules' must be a JSON array.")
    return rules


def get_specific_rules() -> list[dict]:
    """Return the list of rules (loaded from JSON). Use this for reading; evaluation uses it internally."""
    return _load_rules()


def _specific_rule_matches(
    rule: dict, gmail_labels: str, from_addr: str
) -> bool:
    """True if all specified conditions in the rule match (AND)."""
    if rule.get("labels_contains") and rule["labels_contains"].lower() not in gmail_labels:
        return False
    if rule.get("sender_contains") and rule["sender_contains"].lower() not in from_addr:
        return False
    # At least one condition must be present
    return bool(rule.get("labels_contains") or rule.get("sender_contains"))


def should_reject_by_rules(
    subject: str,
    body: str,
    from_addr: str,
    gmail_labels: str = "",
) -> bool:
    """
    Return True if this email should be rejected by rules (skip without calling LLM).
    Rules are loaded from financial_email_rules.json; evaluated in order, first match wins.
    """
    gmail_labels = (gmail_labels or "").lower()
    from_addr = (from_addr or "").lower()
    rules = _load_rules()

    for rule in rules:
        if not _specific_rule_matches(rule, gmail_labels, from_addr):
            continue
        if rule.get("reject") is True:
            return True
        if rule.get("allow") is True:
            return False
    # No rule matched: reject by default (only allow-list gets through)
    return True
