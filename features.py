"""Built-in facts, historical features, and condition evaluator for Night Watch."""

from __future__ import annotations

import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

from keywords import BUILTIN_FACTS, FEATURES, MONEY_OUT_TYPES
from validation import is_strict_int, json_equal, parse_date, parse_ts

DHAKA_TZ = timezone(timedelta(hours=6))


def _strict_key(val: Any) -> tuple[type, Any]:
    return (type(val), val)


def get_event_field(event: dict[str, Any], keyword: str) -> Any:
    """Resolve an `event.<path>` keyword on an event dict; None if missing."""
    if not keyword.startswith("event."):
        return None
    parts = keyword[6:].split(".")
    cur: Any = event
    for p in parts:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
        if cur is None:
            return None
    return cur


def _extract_key(event: dict[str, Any], key_kind: str) -> Any:
    if key_kind == "account_id":
        return event.get("account_id")
    if key_kind == "customer.id":
        cust = event.get("customer")
        return cust.get("id") if isinstance(cust, dict) else None
    if key_kind == "card_id":
        return event.get("card_id")
    if key_kind == "device_id":
        return event.get("device_id")
    if key_kind == "counterparty.account_id":
        cp = event.get("counterparty")
        return cp.get("account_id") if isinstance(cp, dict) else None
    return None


def compute_builtin_fact(
    name: str,
    event: dict[str, Any],
    cur_ts: datetime,
    available_balance: int | None,
    confirmed_fraud_payees: set[str],
    history: list[tuple[dict[str, Any], datetime]],
) -> Any:
    """Compute one built-in fact for the current event."""
    etype = event.get("type")
    is_money_out = etype in MONEY_OUT_TYPES

    if name == "account.balance":
        return available_balance if is_money_out else None

    if name == "txn.hour":
        if not is_money_out:
            return None
        return cur_ts.astimezone(DHAKA_TZ).hour

    if name == "txn.geo_is_home":
        if not is_money_out or "geo" not in event or event["geo"] is None:
            return None
        cust = event.get("customer")
        if not isinstance(cust, dict) or "home_geo" not in cust:
            return None
        return event["geo"] == cust["home_geo"]

    if name == "txn.amount_pct_of_monthly_avg":
        if not is_money_out:
            return None
        amount = event.get("amount")
        cust = event.get("customer")
        if not is_strict_int(amount) or not isinstance(cust, dict):
            return None
        avg = cust.get("avg_monthly_out", 0)
        return (amount * 100) // max(1, avg)

    if etype != "TRANSFER":
        if name in (
            "counterparty.is_new",
            "counterparty.first_seen_days",
            "counterparty.confirmed_fraud",
            "counterparty.mins_since_beneficiary_add",
        ):
            return None

    cp = event.get("counterparty") if isinstance(event.get("counterparty"), dict) else {}

    if name == "counterparty.is_new":
        return cp.get("first_seen") is None

    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return None
        d = parse_date(fs)
        if d is None:
            return None
        return (cur_ts.astimezone(DHAKA_TZ).date() - d).days

    if name == "counterparty.confirmed_fraud":
        cp_acc = cp.get("account_id")
        return cp_acc in confirmed_fraud_payees if isinstance(cp_acc, str) else False

    if name == "counterparty.mins_since_beneficiary_add":
        cp_acc = cp.get("account_id")
        cust_id = _extract_key(event, "customer.id")
        if cp_acc is None or cust_id is None:
            return None
        for prev_ev, prev_ts in reversed(history):
            if prev_ev.get("type") != "BENEFICIARY_ADD":
                continue
            if _extract_key(prev_ev, "customer.id") != cust_id:
                continue
            ben = prev_ev.get("beneficiary")
            if isinstance(ben, dict) and ben.get("account_id") == cp_acc:
                return int((cur_ts - prev_ts).total_seconds()) // 60
        return None

    return None


# Feature specification table:
# name -> (event_types, key_kind, window_minutes | None, include_current, mode, default, extra)
_FEATURE_SPECS: dict[str, tuple[frozenset[str], str, int | None, bool, str, Any, Any]] = {
    "f.agents_90m": (frozenset({"MFS_CASHOUT"}), "account_id", 90, True, "distinct", 0, "event.agent_id"),
    "f.bills_20m": (frozenset({"BILL_PAY"}), "account_id", 20, False, "count", 0, None),
    "f.card_30m": (frozenset({"CARD_TXN"}), "card_id", 30, False, "count", 0, None),
    "f.card_cnt_5m": (frozenset({"CARD_TXN"}), "card_id", 5, False, "count", 0, None),
    "f.card_count_10m": (frozenset({"CARD_TXN"}), "card_id", 10, False, "count", 0, None),
    "f.card_max_120m": (frozenset({"CARD_TXN"}), "card_id", 120, True, "max_amount", None, None),
    "f.card_max_30m": (frozenset({"CARD_TXN"}), "card_id", 30, False, "max_amount", None, None),
    "f.card_txn_15m": (frozenset({"CARD_TXN"}), "card_id", 15, False, "count", 0, None),
    "f.cash_count_60m": (frozenset({"MFS_CASHOUT"}), "customer.id", 60, False, "count", 0, None),
    "f.cash_max_45m": (frozenset({"MFS_CASHOUT"}), "account_id", 45, False, "max_amount", None, None),
    "f.cashouts_10m": (frozenset({"MFS_CASHOUT"}), "account_id", 10, False, "count", 0, None),
    "f.cp_senders_30m": (frozenset({"TRANSFER"}), "counterparty.account_id", 30, True, "distinct", 0, "event.account_id"),
    "f.cust_amt_60m": (frozenset({"TRANSFER", "LOGIN"}), "customer.id", 60, False, "sum_amount", 0, None),
    "f.dev_big_60m": (frozenset({"TRANSFER", "MFS_CASHOUT"}), "device_id", 60, False, "count_big", 0, None),
    "f.dev_fail_30m": (frozenset({"LOGIN"}), "device_id", 30, False, "count_fail", 0, None),
    "f.dev_people_60m": (frozenset({"LOGIN", "TRANSFER"}), "device_id", 60, False, "distinct", 0, "event.customer.id"),
    "f.devices_60m": (frozenset({"LOGIN"}), "customer.id", 60, False, "distinct", 0, "event.device_id"),
    "f.failed_25m": (frozenset({"LOGIN"}), "customer.id", 25, False, "count_fail", 0, None),
    "f.failed_logins_20m": (frozenset({"LOGIN"}), "customer.id", 20, False, "count_fail", 0, None),
    "f.failed_logins_30m": (frozenset({"LOGIN"}), "customer.id", 30, False, "count_fail", 0, None),
    "f.failed_logins_45m": (frozenset({"LOGIN"}), "customer.id", 45, False, "count_fail", 0, None),
    "f.failed_logins_60m": (frozenset({"LOGIN"}), "customer.id", 60, False, "count_fail", 0, None),
    "f.last_memo": (frozenset({"TRANSFER"}), "account_id", None, False, "latest_field", None, "event.memo"),
    "f.last_out_memo": (frozenset({"TRANSFER", "MFS_CASHOUT"}), "account_id", None, False, "latest_field", None, "event.memo"),
    "f.last_reset_method": (frozenset({"PASSWORD_RESET"}), "customer.id", None, False, "latest_field", None, "event.method"),
    "f.mins_since_device_change": (frozenset({"DEVICE_CHANGE"}), "customer.id", None, False, "mins_since", None, None),
    "f.mins_since_fail": (frozenset({"LOGIN"}), "customer.id", None, False, "mins_since_fail", None, None),
    "f.mins_since_login": (frozenset({"LOGIN"}), "customer.id", None, False, "mins_since_login_ok", None, None),
    "f.mins_since_out": (MONEY_OUT_TYPES, "account_id", None, False, "mins_since", None, None),
    "f.mins_since_reset": (frozenset({"PASSWORD_RESET"}), "customer.id", None, False, "mins_since", None, None),
    "f.mins_since_sim_swap": (frozenset({"SIM_SWAP"}), "customer.id", None, False, "mins_since", None, None),
    "f.new_device": (frozenset({"DEVICE_CHANGE"}), "customer.id", None, False, "latest_field", None, "event.new_device_id"),
    "f.out_cnt_60m": (MONEY_OUT_TYPES, "account_id", 60, False, "count", 0, None),
    "f.out_count_10m": (MONEY_OUT_TYPES, "account_id", 10, False, "count", 0, None),
    "f.out_count_15m": (MONEY_OUT_TYPES, "account_id", 15, False, "count", 0, None),
    "f.out_count_20m": (MONEY_OUT_TYPES, "account_id", 20, False, "count", 0, None),
    "f.out_count_25m": (MONEY_OUT_TYPES, "account_id", 25, False, "count", 0, None),
    "f.out_count_30m": (MONEY_OUT_TYPES, "account_id", 30, False, "count", 0, None),
    "f.out_new_sum_90m": (frozenset({"TRANSFER"}), "account_id", 90, False, "sum_new_cp_amount", 0, None),
    "f.out_sum_30m_inc": (MONEY_OUT_TYPES, "account_id", 30, True, "sum_amount", 0, None),
    "f.out_sum_15m": (MONEY_OUT_TYPES, "account_id", 15, False, "sum_amount", 0, None),
    "f.out_sum_30m": (MONEY_OUT_TYPES, "account_id", 30, False, "sum_amount", 0, None),
    "f.out_sum_60m": (MONEY_OUT_TYPES, "account_id", 60, False, "sum_amount", 0, None),
    "f.out_sum_90m": (MONEY_OUT_TYPES, "account_id", 90, False, "sum_amount", 0, None),
    "f.payers_60m": (frozenset({"TRANSFER"}), "counterparty.account_id", 60, False, "distinct", 0, "event.account_id"),
    "f.senders_15m": (frozenset({"TRANSFER"}), "counterparty.account_id", 15, True, "distinct", 0, "event.account_id"),
    "f.senders_to_cp_60m": (frozenset({"TRANSFER"}), "counterparty.account_id", 60, True, "distinct", 0, "event.account_id"),
    "f.small_card_10m": (frozenset({"CARD_TXN"}), "card_id", 10, False, "count_small_card", 0, None),
    "f.tr_max_60m": (frozenset({"TRANSFER"}), "account_id", 60, False, "max_amount", None, None),
}


def compute_feature(
    name: str,
    event: dict[str, Any],
    cur_ts: datetime,
    history: list[tuple[dict[str, Any], datetime]],
) -> Any:
    """Compute one historical feature `f.<name>` for the current event."""
    spec = _FEATURE_SPECS.get(name)
    if spec is None:
        return None
    allowed_types, key_kind, window_mins, include_current, mode, default, extra = spec

    cur_key = _extract_key(event, key_kind)
    if cur_key is None:
        return None

    # Latest-only modes (walk backwards, stop at first qualifying event)
    if mode in ("latest_field", "mins_since", "mins_since_fail", "mins_since_login_ok"):
        for prev_ev, prev_ts in reversed(history):
            if prev_ev.get("type") not in allowed_types:
                continue
            prev_key = _extract_key(prev_ev, key_kind)
            if prev_key is None or not json_equal(prev_key, cur_key):
                continue
            if mode == "mins_since_fail" and prev_ev.get("success") is not False:
                continue
            if mode == "mins_since_login_ok" and prev_ev.get("success") is not True:
                continue
            if mode == "latest_field":
                return get_event_field(prev_ev, extra)
            return int((cur_ts - prev_ts).total_seconds()) // 60
        return None

    # Windowed modes
    window_sec = (window_mins or 0) * 60
    candidates: list[dict[str, Any]] = []
    for prev_ev, prev_ts in reversed(history):
        diff = (cur_ts - prev_ts).total_seconds()
        if diff > window_sec:
            # Because ts is strictly increasing with seq, earlier events are older.
            break
        if prev_ev.get("type") not in allowed_types:
            continue
        prev_key = _extract_key(prev_ev, key_kind)
        if prev_key is None or not json_equal(prev_key, cur_key):
            continue
        candidates.append(prev_ev)

    if include_current and event.get("type") in allowed_types:
        candidates.append(event)

    if mode == "count":
        return len(candidates)

    if mode == "count_big":
        return sum(1 for ev in candidates if is_strict_int(ev.get("amount")) and ev["amount"] >= 10000)

    if mode == "count_small_card":
        return sum(1 for ev in candidates if is_strict_int(ev.get("amount")) and ev["amount"] <= 100)

    if mode == "count_fail":
        return sum(1 for ev in candidates if ev.get("success") is False)

    if mode == "sum_amount":
        total = 0
        for ev in candidates:
            amt = ev.get("amount")
            if is_strict_int(amt):
                total += amt
        return total

    if mode == "sum_new_cp_amount":
        total = 0
        for ev in candidates:
            cp = ev.get("counterparty")
            if isinstance(cp, dict) and cp.get("first_seen") is None:
                amt = ev.get("amount")
                if is_strict_int(amt):
                    total += amt
        return total

    if mode == "max_amount":
        best: int | None = None
        for ev in candidates:
            amt = ev.get("amount")
            if is_strict_int(amt):
                if best is None or amt > best:
                    best = amt
        return best

    if mode == "distinct":
        seen: set[tuple[type, Any]] = set()
        for ev in candidates:
            val = get_event_field(ev, extra)
            if val is not None:
                seen.add(_strict_key(val))
        return len(seen)

    return default


def compute_facts_for_rules(
    fact_names: set[str],
    event: dict[str, Any],
    cur_ts: datetime,
    available_balance: int | None,
    confirmed_fraud_payees: set[str],
    history: list[tuple[dict[str, Any], datetime]],
) -> dict[str, Any]:
    """Compute all built-in facts and features needed by enabled rules."""
    result: dict[str, Any] = {}
    for name in sorted(fact_names):
        if name in BUILTIN_FACTS:
            result[name] = compute_builtin_fact(
                name, event, cur_ts, available_balance, confirmed_fraud_payees, history
            )
        elif name in FEATURES:
            result[name] = compute_feature(name, event, cur_ts, history)
    return result


def collect_fact_names(cond: dict[str, Any], out: set[str]) -> None:
    """Recursively collect all graded fact/feature names from a compiled condition AST."""
    if "fact" in cond:
        f = cond["fact"]
        if f in BUILTIN_FACTS or f in FEATURES:
            out.add(f)
    elif "all" in cond:
        for c in cond["all"]:
            collect_fact_names(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            collect_fact_names(c, out)
    elif "not" in cond:
        collect_fact_names(cond["not"], out)


def evaluate_condition(
    cond: dict[str, Any],
    event: dict[str, Any],
    facts_map: dict[str, Any],
) -> bool:
    """Evaluate a compiled condition AST against the current event and computed facts."""
    if "all" in cond:
        return all(evaluate_condition(c, event, facts_map) for c in cond["all"])
    if "any" in cond:
        return any(evaluate_condition(c, event, facts_map) for c in cond["any"])
    if "not" in cond:
        return not evaluate_condition(cond["not"], event, facts_map)

    fact_name = cond["fact"]
    op = cond["op"]
    target = cond["value"]

    if fact_name.startswith("event."):
        fact_val = get_event_field(event, fact_name)
    elif fact_name in facts_map:
        fact_val = facts_map[fact_name]
    else:
        fact_val = None

    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    if op == "eq":
        return json_equal(fact_val, target)

    if op == "neq":
        if type(fact_val) is not type(target):
            return False
        return not json_equal(fact_val, target)

    if op in ("gt", "gte", "lt", "lte"):
        if not is_strict_int(fact_val) or not is_strict_int(target):
            return False
        if op == "gt":
            return fact_val > target
        if op == "gte":
            return fact_val >= target
        if op == "lt":
            return fact_val < target
        return fact_val <= target

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(json_equal(fact_val, item) for item in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return all(not json_equal(fact_val, item) for item in target)

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target, list):
            return False
        norm_fact = unicodedata.normalize("NFC", fact_val).lower()
        for item in target:
            if not isinstance(item, str):
                continue
            norm_item = unicodedata.normalize("NFC", item).lower()
            if norm_item in norm_fact:
                return True
        return False

    return False
