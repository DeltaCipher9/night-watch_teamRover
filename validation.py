"""Request validation and strict JSON equality helpers for Night Watch."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from keywords import (
    AGE_BANDS,
    DECISIONS,
    ENTRY_MODES,
    EVENT_TYPES,
    FRAUD_REASONS,
    MONEY_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
)

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def parse_ts(val: Any) -> datetime | None:
    if not isinstance(val, str) or not TS_RE.match(val):
        return None
    try:
        iso = val[:-1] + "+00:00" if val.endswith("Z") else val
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            return None
        return dt
    except ValueError:
        return None


def parse_date(val: Any) -> date | None:
    if not isinstance(val, str) or not DATE_RE.match(val):
        return None
    try:
        return date.fromisoformat(val)
    except ValueError:
        return None


def json_equal(a: Any, b: Any) -> bool:
    """Strict JSON equality: booleans never equal ints, ints never equal floats."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(json_equal(x, y) for x, y in zip(a, b))
    return a == b


def _require_fields(obj: dict[str, Any], fields: tuple[str, ...]) -> tuple[str, int] | None:
    for f in fields:
        if f not in obj or obj[f] is None:
            return ("MISSING_FIELD", 400)
    return None


def _validate_customer(cust: Any) -> tuple[str, int] | None:
    if not isinstance(cust, dict):
        return ("INVALID_FIELD", 400)
    err = _require_fields(
        cust,
        ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"),
    )
    if err:
        return err
    if not is_nonempty_str(cust["id"]) or not isinstance(cust["home_geo"], str):
        return ("INVALID_FIELD", 400)
    if cust["segment"] not in SEGMENTS:
        return ("INVALID_FIELD", 400)
    if cust["age_band"] not in AGE_BANDS:
        return ("INVALID_FIELD", 400)
    for k in ("account_age_days", "last_active_days", "avg_monthly_out"):
        if not is_strict_int(cust[k]) or cust[k] < 0:
            return ("INVALID_FIELD", 400)
    return None


def _validate_ruleset_structure(rules: Any) -> tuple[str, int] | None:
    if not isinstance(rules, dict):
        return ("INVALID_FIELD", 400)
    err = _require_fields(rules, ("version", "default", "rules"))
    if err:
        return err
    if not isinstance(rules["version"], str):
        return ("INVALID_FIELD", 400)
    default = rules["default"]
    if not isinstance(default, dict):
        return ("INVALID_FIELD", 400)
    err = _require_fields(default, ("decision", "reason"))
    if err:
        return err
    if default["decision"] not in DECISIONS or default["reason"] not in FRAUD_REASONS:
        return ("INVALID_FIELD", 400)
    if not isinstance(rules["rules"], list):
        return ("INVALID_FIELD", 400)
    for r in rules["rules"]:
        if not isinstance(r, dict):
            return ("INVALID_FIELD", 400)
        err = _require_fields(r, ("id", "priority", "enabled", "text"))
        if err:
            return err
        if (
            not is_nonempty_str(r["id"])
            or not is_strict_int(r["priority"])
            or not isinstance(r["enabled"], bool)
            or not isinstance(r["text"], str)
        ):
            return ("INVALID_FIELD", 400)
    return None


def _validate_config(config: Any) -> tuple[str, int] | None:
    if not isinstance(config, dict):
        return ("INVALID_FIELD", 400)
    err = _require_fields(
        config,
        ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"),
    )
    if err:
        return err
    if parse_ts(config["night_start"]) is None or parse_ts(config["night_end"]) is None:
        return ("INVALID_FIELD", 400)
    if not is_strict_int(config["hold_capacity_per_hour"]) or config["hold_capacity_per_hour"] < 0:
        return ("INVALID_FIELD", 400)
    if not is_strict_int(config["gap_timeout_ms"]) or config["gap_timeout_ms"] < 0:
        return ("INVALID_FIELD", 400)
    if not isinstance(config["accounts"], list):
        return ("INVALID_FIELD", 400)
    for acc in config["accounts"]:
        if not isinstance(acc, dict):
            return ("INVALID_FIELD", 400)
        err = _require_fields(acc, ("account_id", "customer_id", "balance"))
        if err:
            return err
        if (
            not is_nonempty_str(acc["account_id"])
            or not is_nonempty_str(acc["customer_id"])
            or not is_strict_int(acc["balance"])
            or acc["balance"] < 0
        ):
            return ("INVALID_FIELD", 400)
    return _validate_ruleset_structure(config["rules"])


def validate_event_envelope_and_fields(event: Any) -> tuple[str, int] | None:
    """Validate JSON object structure, envelope, type, and type-specific fields."""
    if not isinstance(event, dict):
        return ("MALFORMED_JSON", 400)

    # Check required envelope fields
    err = _require_fields(event, ("session_id", "seq", "type", "ts", "received_at"))
    if err:
        return err

    if not is_nonempty_str(event["session_id"]):
        return ("INVALID_FIELD", 400)
    if not is_strict_int(event["seq"]) or event["seq"] < 1:
        return ("INVALID_FIELD", 400)
    if not isinstance(event["type"], str):
        return ("INVALID_FIELD", 400)
    if event["type"] not in EVENT_TYPES:
        return ("UNKNOWN_TYPE", 400)
    if parse_ts(event["ts"]) is None or parse_ts(event["received_at"]) is None:
        return ("INVALID_FIELD", 400)

    etype = event["type"]

    if etype == "SESSION_START":
        if event["seq"] != 1:
            return ("INVALID_FIELD", 400)
        err = _require_fields(event, ("config",))
        if err:
            return err
        return _validate_config(event["config"])

    if etype == "SESSION_END":
        return None

    if etype == "RULES_UPDATE":
        err = _require_fields(event, ("rules",))
        if err:
            return err
        return _validate_ruleset_structure(event["rules"])

    if etype == "ANALYST_VERDICT":
        err = _require_fields(event, ("ref_seq", "verdict"))
        if err:
            return err
        if not is_strict_int(event["ref_seq"]) or event["ref_seq"] < 1:
            return ("INVALID_FIELD", 400)
        if event["verdict"] not in VERDICTS:
            return ("INVALID_FIELD", 400)
        return None

    # All remaining event types require customer
    err = _require_fields(event, ("customer",))
    if err:
        return err
    err = _validate_customer(event["customer"])
    if err:
        return err

    if etype == "SIM_SWAP":
        return None

    if etype == "LOGIN":
        err = _require_fields(event, ("device_id", "geo", "success"))
        if err:
            return err
        if not is_nonempty_str(event["device_id"]) or not isinstance(event["geo"], str) or not isinstance(event["success"], bool):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "DEVICE_CHANGE":
        err = _require_fields(event, ("old_device_id", "new_device_id"))
        if err:
            return err
        if not is_nonempty_str(event["old_device_id"]) or not is_nonempty_str(event["new_device_id"]):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "PASSWORD_RESET":
        err = _require_fields(event, ("device_id", "method"))
        if err:
            return err
        if not is_nonempty_str(event["device_id"]) or not is_nonempty_str(event["method"]):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "BENEFICIARY_ADD":
        err = _require_fields(event, ("beneficiary",))
        if err:
            return err
        ben = event["beneficiary"]
        if not isinstance(ben, dict):
            return ("INVALID_FIELD", 400)
        err = _require_fields(ben, ("account_id", "bank", "name"))
        if err:
            return err
        if not is_nonempty_str(ben["account_id"]) or not isinstance(ben["bank"], str) or not isinstance(ben["name"], str):
            return ("INVALID_FIELD", 400)
        return None

    # Money events all require account_id and positive integer amount
    if etype in MONEY_TYPES:
        err = _require_fields(event, ("account_id", "amount"))
        if err:
            return err
        if not is_nonempty_str(event["account_id"]) or not is_strict_int(event["amount"]) or event["amount"] <= 0:
            return ("INVALID_FIELD", 400)

    if etype == "SALARY_CREDIT":
        err = _require_fields(event, ("source",))
        if err:
            return err
        if not isinstance(event["source"], str):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "REMITTANCE_IN":
        err = _require_fields(event, ("source_country",))
        if err:
            return err
        if not isinstance(event["source_country"], str):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "BILL_PAY":
        err = _require_fields(event, ("biller_category",))
        if err:
            return err
        if not isinstance(event["biller_category"], str):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "CARD_TXN":
        err = _require_fields(event, ("card_id", "merchant", "entry_mode"))
        if err:
            return err
        if not is_nonempty_str(event["card_id"]) or event["entry_mode"] not in ENTRY_MODES:
            return ("INVALID_FIELD", 400)
        merch = event["merchant"]
        if not isinstance(merch, dict):
            return ("INVALID_FIELD", 400)
        err = _require_fields(merch, ("id", "category", "country"))
        if err:
            return err
        if not is_nonempty_str(merch["id"]) or not isinstance(merch["category"], str) or not isinstance(merch["country"], str):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "MFS_CASHOUT":
        err = _require_fields(event, ("agent_id", "geo"))
        if err:
            return err
        if not is_nonempty_str(event["agent_id"]) or not isinstance(event["geo"], str):
            return ("INVALID_FIELD", 400)
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            return ("INVALID_FIELD", 400)
        return None

    if etype == "TRANSFER":
        err = _require_fields(event, ("rail", "device_id", "geo", "counterparty"))
        if err:
            return err
        if event["rail"] not in RAILS or not is_nonempty_str(event["device_id"]) or not isinstance(event["geo"], str):
            return ("INVALID_FIELD", 400)
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            return ("INVALID_FIELD", 400)
        cp = event["counterparty"]
        if not isinstance(cp, dict):
            return ("INVALID_FIELD", 400)
        err = _require_fields(cp, ("account_id", "bank", "name"))
        if err:
            return err
        if "first_seen" not in cp:
            return ("MISSING_FIELD", 400)
        if not is_nonempty_str(cp["account_id"]) or not isinstance(cp["bank"], str) or not isinstance(cp["name"], str):
            return ("INVALID_FIELD", 400)
        if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
            return ("INVALID_FIELD", 400)
        return None

    return ("UNKNOWN_TYPE", 400)
