"""Deterministic natural-language rule compiler for Night Watch.

Follows the conventions in Night Watch Rule Language §1.7 and §2.
"""

from __future__ import annotations

import re
from typing import Any

from keywords import ALL_FACT_KEYWORDS, BUILTIN_FACTS, FEATURES


class CompilationError(Exception):
    """Raised when a rule text cannot be parsed."""


# --- Quoted string protection ---

_STR_PLACEHOLDER_RE = re.compile(r"__STR_(\d+)__")
_PAREN_PLACEHOLDER_RE = re.compile(r"__PAREN_(\d+)__")


def _extract_quoted_strings(text: str) -> tuple[str, list[str]]:
    """Replace double-quoted strings with __STR_i__ placeholders."""
    strings: list[str] = []
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == '"':
            j = i + 1
            buf: list[str] = []
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif text[j] == '"':
                    break
                else:
                    buf.append(text[j])
                    j += 1
            if j >= n:
                # Unclosed quote
                raise CompilationError("Unclosed quoted string")
            idx = len(strings)
            strings.append("".join(buf))
            out.append(f"__STR_{idx}__")
            i = j + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out), strings


def _extract_parens(text: str) -> tuple[str, list[str]]:
    """Replace top-level parentheticals (...) with __PAREN_i__ placeholders."""
    parens: list[str] = []
    out: list[str] = []
    depth = 0
    start = -1
    for i, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
                if depth == 0:
                    idx = len(parens)
                    parens.append(text[start : i + 1])
                    out.append(f"__PAREN_{idx}__")
        elif depth == 0:
            out.append(ch)
    if depth != 0:
        out.append(text[start:])
    return "".join(out), parens


def _restore_parens(text: str, parens: list[str]) -> str:
    return _PAREN_PLACEHOLDER_RE.sub(lambda m: parens[int(m.group(1))], text)


def _restore_strings_text(text: str, strings: list[str]) -> str:
    return _STR_PLACEHOLDER_RE.sub(lambda m: f'"{strings[int(m.group(1))]}"', text)


# --- Outcome Extraction ---

_REASON_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\baccount\s+takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bmule\s+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bsocial\s+engineering\s+scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bcard\s+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bdormant\s+reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bno\s+fraud\s+reason\b", re.I), "NONE"),
]

_STOP_TRUE_RE = re.compile(
    r"\b(?:don['’]t|do\s+not)\s+check\s+(?:any\s+)?(?:further|more)\s+rules\b", re.I
)
_STOP_FALSE_RE = re.compile(
    r"\b(?:keep\s+checking\s+(?:the\s+rest|further\s+rules)|continue\s+checking\s+(?:the\s+rest|further\s+rules))\b",
    re.I,
)
_FREEZE_RE = re.compile(r"\bfreeze\s+the\s+account\b", re.I)
_DECISION_RE = re.compile(r"\b(approve|hold|decline)\b", re.I)


def _parse_outcome_and_split(text_no_str: str) -> tuple[dict[str, Any], bool, str]:
    """Extract (then_dict, stop_bool, condition_text) from rule text (with __STR_i__ placeholders)."""
    # Extract stop flag anywhere in unquoted text
    if _STOP_TRUE_RE.search(text_no_str):
        stop = True
    elif _STOP_FALSE_RE.search(text_no_str):
        stop = False
    else:
        raise CompilationError("Missing stop flag in rule text")

    # Extract reason
    reason = None
    for pat, code in _REASON_PATTERNS:
        if pat.search(text_no_str):
            reason = code
            break
    if reason is None:
        raise CompilationError("Missing reason code in rule text")

    freeze = bool(_FREEZE_RE.search(text_no_str))

    # Strip trailing outcome-only sentence like "Once that matches, don't check any further rules."
    # Split on sentence boundary `. ` or trailing `.`
    working = text_no_str.strip()
    if working.endswith("."):
        working = working[:-1].strip()

    # Split into sentences on `. `
    sentences = [s.strip() for s in re.split(r"\.\s+", working) if s.strip()]
    kept_sentences: list[str] = []
    outcome_sentences: list[str] = []

    for idx, sent in enumerate(sentences):
        # Check if sentence is purely an outcome/stop sentence
        is_pure_outcome = False
        if idx > 0:
            # Remove known outcome phrases and check if nothing condition-like remains
            cleaned = sent
            cleaned = _STOP_TRUE_RE.sub("", cleaned)
            cleaned = _STOP_FALSE_RE.sub("", cleaned)
            cleaned = _FREEZE_RE.sub("", cleaned)
            for pat, _ in _REASON_PATTERNS:
                cleaned = pat.sub("", cleaned)
            cleaned = re.sub(
                r"\b(?:once|when|if)\s+(?:that|it|this)\s+matches\b", "", cleaned, flags=re.I
            )
            cleaned = re.sub(
                r"\b(?:also|then|and|as\s+(?:a|an)?|it|for\s+the\s+analysts|approve|hold|decline|with)\b",
                "",
                cleaned,
                flags=re.I,
            )
            cleaned = re.sub(r"[,.;:\s]+", "", cleaned)
            if cleaned == "":
                is_pure_outcome = True
        if is_pure_outcome:
            outcome_sentences.append(sent)
        else:
            kept_sentences.append(sent)

    main_text = ". ".join(kept_sentences).strip()
    if not main_text:
        raise CompilationError("Empty condition after removing outcome sentence")

    # Determine decision from outcome clauses (check main_text and outcome_sentences)
    # Check if outcome is at the start: "<Outcome> when/if <Condition>"
    # or at the end: "If/When <Condition>, then <Outcome>"
    decision: str | None = None
    cond_text: str | None = None

    # Pattern 1: Outcome-first: starts with (approve|hold|decline) ... (when|if|whenever) <cond>
    m_first = re.match(
        r"^(approve|hold|decline)\b(.*?)\b(?:when|if|whenever|provided\s+that)\b\s*(.+)$",
        main_text,
        re.I | re.S,
    )
    if m_first:
        # Verify the prefix between decision and when/if contains outcome parts (reason/freeze/for the analysts)
        prefix = m_first.group(1) + m_first.group(2)
        if any(p.search(prefix) for p, _ in _REASON_PATTERNS) or _FREEZE_RE.search(prefix):
            decision = m_first.group(1).upper()
            cond_text = m_first.group(3).strip()

    # Pattern 2: Condition-first with ", then <outcome>" or ", <decision> it ..."
    if cond_text is None:
        # Find last occurrence of `, then <decision>` or `then <decision>` or `, <decision> it`
        m_then = re.search(
            r"(?:,\s*|\s+)then\s+(approve|hold|decline)\b(.*)$", main_text, re.I | re.S
        )
        if m_then:
            decision = m_then.group(1).upper()
            cond_text = main_text[: m_then.start()].strip()
        else:
            m_comma = re.search(
                r",\s*(approve|hold|decline)\s+(?:it\b|for\s+the\s+analysts\b)(.*)$",
                main_text,
                re.I | re.S,
            )
            if m_comma and (
                any(p.search(m_comma.group(2)) for p, _ in _REASON_PATTERNS)
                or _STOP_TRUE_RE.search(m_comma.group(2))
                or _STOP_FALSE_RE.search(m_comma.group(2))
            ):
                decision = m_comma.group(1).upper()
                cond_text = main_text[: m_comma.start()].strip()

    # Pattern 3: Outcome was in a separate trailing sentence!
    if cond_text is None and outcome_sentences:
        joined_out = " ".join(outcome_sentences)
        m_dec = _DECISION_RE.search(joined_out)
        if m_dec:
            decision = m_dec.group(1).upper()
            cond_text = main_text

    if decision is None or cond_text is None:
        raise CompilationError("Could not separate condition and outcome")

    # Strip trailing outcome stop phrase if any leaked into cond_text
    cond_text = re.sub(r"[,.;\s]+$", "", cond_text).strip()
    # Strip leading "if ", "when ", "whenever "
    cond_text = re.sub(r"^(?:if|when|whenever)\s+", "", cond_text, flags=re.I).strip()
    # Strip trailing "are met" / "hold" / "apply" if from "when <cond>": no, keep intact.

    then_obj: dict[str, Any] = {
        "decision": decision,
        "reason": reason,
    }
    if decision == "DECLINE" and freeze:
        then_obj["freeze"] = True
    elif freeze:
        # Spec says freeze only on DECLINE rules
        then_obj["freeze"] = True

    return then_obj, stop, cond_text


# --- Value Parsing ---

_NUM_RE = re.compile(r"^-?\d+$")


def _parse_single_value(raw: str, strings: list[str], expected_hint: str | None = None) -> Any:
    s = raw.strip()
    # Strip trailing unit words
    s = re.sub(r"\s+(?:Taka|minutes?\s+ago|minutes?|days?\s+ago|days?|times?|percent)\b\.?$", "", s, flags=re.I).strip()
    s = re.sub(r"^the\s+", "", s, flags=re.I).strip()

    # Explicit type overrides: "number 1", "string __STR_0__", "boolean true"
    m_num = re.match(r"^number\s+(-?\d+)$", s, re.I)
    if m_num:
        return int(m_num.group(1))
    m_str = re.match(r"^string\s+__STR_(\d+)__$", s, re.I)
    if m_str:
        return strings[int(m_str.group(1))]
    m_bool = re.match(r"^boolean\s+(true|false)$", s, re.I)
    if m_bool:
        return m_bool.group(1).lower() == "true"

    m_ph = re.fullmatch(r"__STR_(\d+)__", s)
    if m_ph:
        return strings[int(m_ph.group(1))]

    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    if s.lower() == "null":
        return None
    if _NUM_RE.match(s):
        return int(s)

    # Enum plain-English mappings (Rule Language §1.7)
    low = s.lower()
    enum_map = {
        # Rails
        "npsb": "NPSB",
        "beftn": "BEFTN",
        "rtgs": "RTGS",
        "internal": "INTERNAL",
        "internal transfer": "INTERNAL",
        # Segments
        "student": "STUDENT",
        "students": "STUDENT",
        "salaried": "SALARIED",
        "business": "BUSINESS",
        "elderly": "ELDERLY",
        "elderly customer": "ELDERLY",
        "elderly customers": "ELDERLY",
        "expat family": "EXPAT_FAMILY",
        "expat_family": "EXPAT_FAMILY",
        "general": "GENERAL",
        # Age bands
        "18-25": "18-25",
        "18 to 25": "18-25",
        "26-35": "26-35",
        "26 to 35": "26-35",
        "36-45": "36-45",
        "36 to 45": "36-45",
        "46-59": "46-59",
        "46 to 59": "46-59",
        "60+": "60+",
        "60 or more": "60+",
        "60 or older": "60+",
        # Entry modes
        "online": "ONLINE",
        "pos": "POS",
        "point of sale": "POS",
        "point-of-sale": "POS",
        # Verdicts
        "fraud": "FRAUD",
        "legit": "LEGIT",
        "legitimate": "LEGIT",
        # Event types
        "login": "LOGIN",
        "device change": "DEVICE_CHANGE",
        "sim swap": "SIM_SWAP",
        "password reset": "PASSWORD_RESET",
        "beneficiary add": "BENEFICIARY_ADD",
        "transfer": "TRANSFER",
        "mfs cash-out": "MFS_CASHOUT",
        "mfs cashout": "MFS_CASHOUT",
        "card payment": "CARD_TXN",
        "bill payment": "BILL_PAY",
        "salary credit": "SALARY_CREDIT",
        "incoming remittance": "REMITTANCE_IN",
        "analyst verdict": "ANALYST_VERDICT",
    }
    if low in enum_map:
        return enum_map[low]

    # Fallback: if uppercase identifier
    if re.fullmatch(r"[A-Z0-9_+-]+", s):
        return s
    return s


def _parse_value_list(raw: str, strings: list[str]) -> list[Any]:
    s = raw.strip()
    if re.search(r"\bempty\s+list\b", s, re.I):
        return []
    # Remove optional leading "these:" or "the following:"
    s = re.sub(r"^(?:these|the\s+following)\s*:?\s*", "", s, flags=re.I).strip()
    # Split on commas and/or "and"/"or"
    parts = re.split(r"\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+", s)
    vals: list[Any] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        vals.append(_parse_single_value(p, strings))
    return vals


# --- Fact / Feature Phrase Linker ---

_WINDOW_RE = re.compile(
    r"\b(?:in\s+the\s+(?:last|past)?\s*|within\s+(?:the\s+(?:last|past))?\s*|over\s+the\s+(?:last|past)\s*|during\s+the\s+(?:last|past)\s*)?(\d+)\s+minutes?\b",
    re.I,
)


def _match_feature_or_fact(subject: str) -> str:
    """Link an English fact/feature description to its exact keyword (or '__unknown__')."""
    s = subject.lower().strip()
    # Clean fillers
    s_clean = re.sub(r"^(?:the|this|a|an)\s+", "", s).strip()

    # Check if window N minutes is mentioned
    m_win = _WINDOW_RE.search(s_clean)
    win = int(m_win.group(1)) if m_win else None

    # --- 1. Time-since features ---
    if (
        (
            re.search(
                r"(?:\bminutes?\b.*\bsince\b|\bsince\b|\bago\b|\bpassed\s+since\b|\bwas\s+(?:swapped|changed|reset)\b|\blatest\b|\blast\b|\bswapped\b)",
                s_clean,
            )
            and "memo" not in s_clean
            and "method" not in s_clean
            and "new device" not in s_clean
        )
        and "account was opened" not in s_clean
        and "last active" not in s_clean
        and "first paid" not in s_clean
        and "days" not in s_clean
    ):
        if "beneficiar" in s_clean or ("added" in s_clean and "payee" in s_clean):
            return "counterparty.mins_since_beneficiary_add"
        if "sim" in s_clean:
            return "f.mins_since_sim_swap"
        if "device" in s_clean and ("change" in s_clean or "moved" in s_clean):
            return "f.mins_since_device_change"
        if "password" in s_clean or "reset" in s_clean:
            return "f.mins_since_reset"
        if ("fail" in s_clean or "unsuccessful" in s_clean) and "log" in s_clean:
            return "f.mins_since_fail"
        if "log" in s_clean:
            return "f.mins_since_login"
        if "outgoing" in s_clean or ("transfer" in s_clean and "card payment" in s_clean):
            return "f.mins_since_out"
        return "__unknown__"

    # --- 2. Latest-value features ---
    if ("latest" in s_clean or "most recent" in s_clean or "last" in s_clean) and "memo" in s_clean:
        if "cash-out" in s_clean or "cashout" in s_clean or "outgoing" in s_clean:
            return "f.last_out_memo"
        if "transfer" in s_clean:
            return "f.last_memo"
    if ("latest" in s_clean or "most recent" in s_clean or "last" in s_clean) and ("method" in s_clean or "reset" in s_clean):
        return "f.last_reset_method"
    if ("new device" in s_clean or "moved to" in s_clean) and ("device change" in s_clean or "latest" in s_clean):
        return "f.new_device"

    # --- 3. Windowed features ---
    if win is not None:
        # Distinct values
        if "different" in s_clean or "distinct" in s_clean or "unique" in s_clean:
            if "agent" in s_clean:
                return "f.agents_90m" if win == 90 else "__unknown__"
            if "device" in s_clean and ("customer" in s_clean or "they" in s_clean or "their" in s_clean):
                return "f.devices_60m" if win == 60 else "__unknown__"
            if ("customer" in s_clean or "people" in s_clean or "users" in s_clean) and "device" in s_clean:
                return "f.dev_people_60m" if win == 60 else "__unknown__"
            if "payee" in s_clean or "recipient" in s_clean or "counterparty" in s_clean or "sender" in s_clean or "payer" in s_clean:
                if win == 15:
                    return "f.senders_15m"
                if win == 30:
                    return "f.cp_senders_30m"
                if win == 60:
                    if "does not count" in s_clean or "excluding" in s_clean or ("earlier" in s_clean and "also count" not in s_clean and "includ" not in s_clean):
                        return "f.payers_60m"
                    return "f.senders_to_cp_60m"
                return "__unknown__"
            return "__unknown__"

        # Card features
        if "card" in s_clean and "outgoing" not in s_clean and "bill payment" not in s_clean:
            if "largest" in s_clean or "highest" in s_clean or "maximum" in s_clean or "biggest" in s_clean or re.search(r"\bmax\b", s_clean):
                if win == 120:
                    return "f.card_max_120m"
                if win == 30:
                    return "f.card_max_30m"
                return "__unknown__"
            if "100" in s_clean or "small" in s_clean:
                return "f.small_card_10m" if win == 10 else "__unknown__"
            card_cnt_map = {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}
            return card_cnt_map.get(win, "__unknown__")

        # Bill payments
        if "bill payment" in s_clean and "outgoing" not in s_clean and "transfer" not in s_clean:
            return "f.bills_20m" if win == 20 else "__unknown__"

        # MFS cash-out features (not combined with transfers/outgoing)
        if ("mfs" in s_clean or "cash-out" in s_clean or "cashout" in s_clean) and "outgoing" not in s_clean and "transfer" not in s_clean:
            if "largest" in s_clean or "highest" in s_clean or "maximum" in s_clean:
                return "f.cash_max_45m" if win == 45 else "__unknown__"
            if "customer" in s_clean and win == 60:
                return "f.cash_count_60m"
            if win == 10:
                return "f.cashouts_10m"
            return "__unknown__"

        # Device big / device fail
        if ("same device" in s_clean or "from this device" in s_clean or "on this device" in s_clean or "device" in s_clean) and ("transfer" in s_clean or "cash-out" in s_clean or "log" in s_clean):
            if "fail" in s_clean and "log" in s_clean:
                return "f.dev_fail_30m" if win == 30 else "__unknown__"
            if ("10000" in s_clean or "big" in s_clean or "large" in s_clean) and ("transfer" in s_clean or "cash-out" in s_clean):
                return "f.dev_big_60m" if win == 60 else "__unknown__"

        # Customer failed logins
        if ("fail" in s_clean or "unsuccessful" in s_clean) and "log" in s_clean:
            fail_map = {
                20: "f.failed_logins_20m",
                25: "f.failed_25m",
                30: "f.failed_logins_30m",
                45: "f.failed_logins_45m",
                60: "f.failed_logins_60m",
            }
            return fail_map.get(win, "__unknown__")

        # Customer transfers or logins sum
        if ("sum" in s_clean or "total" in s_clean) and ("transfer" in s_clean and "log" in s_clean):
            return "f.cust_amt_60m" if win == 60 else "__unknown__"

        # Outgoing payments (transfers, MFS cash-outs, card payments, bill payments)
        if "outgoing" in s_clean or ("transfer" in s_clean and "card" in s_clean and "bill" in s_clean):
            if "sum" in s_clean or "total amount" in s_clean or "total spent" in s_clean or "total value" in s_clean or "total of" in s_clean:
                if win == 30 and ("including" in s_clean or "also counts" in s_clean or "current" in s_clean):
                    return "f.out_sum_30m_inc"
                sum_map = {15: "f.out_sum_15m", 30: "f.out_sum_30m", 60: "f.out_sum_60m", 90: "f.out_sum_90m"}
                return sum_map.get(win, "__unknown__")
            cnt_map = {
                10: "f.out_count_10m",
                15: "f.out_count_15m",
                20: "f.out_count_20m",
                25: "f.out_count_25m",
                30: "f.out_count_30m",
                60: "f.out_cnt_60m",
            }
            return cnt_map.get(win, "__unknown__")

        # Transfers only
        if "transfer" in s_clean:
            if "largest" in s_clean or "highest" in s_clean or "maximum" in s_clean:
                return "f.tr_max_60m" if win == 60 else "__unknown__"
            if ("sum" in s_clean or "total" in s_clean) and ("new" in s_clean or "never paid" in s_clean or "missing" in s_clean):
                return "f.out_new_sum_90m" if win == 90 else "__unknown__"

        return "__unknown__"

    # --- 4. Built-in facts ---
    if "available balance" in s_clean or "spend from" in s_clean or s_clean in ("balance", "account balance"):
        return "account.balance"
    if ("hour" in s_clean and "dhaka" in s_clean) or s_clean in ("hour", "hour of day", "transaction hour", "hour of the day"):
        return "txn.hour"
    if "home" in s_clean and ("city" in s_clean or "district" in s_clean or "place" in s_clean or "location" in s_clean or "geo" in s_clean or "usual" in s_clean):
        if "whether" in s_clean or "matches" in s_clean or "same as" in s_clean or "from" in s_clean or "happened" in s_clean or "geo_is_home" in s_clean:
            return "txn.geo_is_home"
        return "event.customer.home_geo"
    if ("percentage" in s_clean or "percent" in s_clean or "pct" in s_clean) and "monthly" in s_clean:
        return "txn.amount_pct_of_monthly_avg"
    if "confirmed" in s_clean and "fraud" in s_clean:
        return "counterparty.confirmed_fraud"
    if ("payee" in s_clean or "recipient" in s_clean) and ("is new" in s_clean or "never paid" in s_clean or "first time" in s_clean):
        return "counterparty.is_new"
    if ("days ago" in s_clean or "how many days" in s_clean) and ("first paid" in s_clean or "payee" in s_clean):
        return "counterparty.first_seen_days"

    # --- 5. Event fields ---
    if "event type" in s_clean or "type of event" in s_clean or s_clean == "type":
        return "event.type"
    if "amount" in s_clean and "monthly" not in s_clean:
        return "event.amount"
    if "account age" in s_clean or "days since the account was opened" in s_clean or "days since account was opened" in s_clean:
        return "event.customer.account_age_days"
    if "last active" in s_clean or "inactive" in s_clean or "days since the customer was last active" in s_clean:
        return "event.customer.last_active_days"
    if "average monthly" in s_clean or "monthly outgoing" in s_clean:
        return "event.customer.avg_monthly_out"
    if "segment" in s_clean:
        return "event.customer.segment"
    if "age band" in s_clean or "age group" in s_clean:
        return "event.customer.age_band"
    if "usual city" in s_clean or "home city" in s_clean or "home district" in s_clean:
        return "event.customer.home_geo"
    if "customer" in s_clean and "id" in s_clean:
        return "event.customer.id"
    if "account" in s_clean and "payee" not in s_clean and "beneficiary" not in s_clean and "age" not in s_clean:
        return "event.account_id"
    if "rail" in s_clean:
        return "event.rail"
    if "memo" in s_clean:
        return "event.memo"
    if "payee" in s_clean or "counterparty" in s_clean:
        if "first" in s_clean and ("date" in s_clean or "paid" in s_clean):
            return "event.counterparty.first_seen"
        if "bank" in s_clean:
            return "event.counterparty.bank"
        if "name" in s_clean:
            return "event.counterparty.name"
        if "account" in s_clean:
            return "event.counterparty.account_id"
    if "beneficiary" in s_clean:
        if "bank" in s_clean:
            return "event.beneficiary.bank"
        if "name" in s_clean:
            return "event.beneficiary.name"
        if "account" in s_clean:
            return "event.beneficiary.account_id"
    if "merchant" in s_clean:
        if "category" in s_clean or "sells" in s_clean:
            return "event.merchant.category"
        if "country" in s_clean:
            return "event.merchant.country"
        return "event.merchant.id"
    if "entry mode" in s_clean or "how the card was used" in s_clean:
        return "event.entry_mode"
    if "card" in s_clean:
        return "event.card_id"
    if "agent" in s_clean:
        return "event.agent_id"
    if "biller" in s_clean or "kind of bill" in s_clean:
        return "event.biller_category"
    if "source country" in s_clean or ("remittance" in s_clean and "came from" in s_clean):
        return "event.source_country"
    if "salary" in s_clean and ("paid" in s_clean or "source" in s_clean):
        return "event.source"
    if "old device" in s_clean or "device before" in s_clean:
        return "event.old_device_id"
    if "new device" in s_clean or "device after" in s_clean:
        return "event.new_device_id"
    if "device" in s_clean:
        return "event.device_id"
    if "reset method" in s_clean or ("password" in s_clean and "method" in s_clean) or s_clean == "method":
        return "event.method"
    if "verdict" in s_clean:
        return "event.verdict"
    if "ref_seq" in s_clean or "referred seq" in s_clean:
        return "event.ref_seq"
    if "success" in s_clean or "whether the login worked" in s_clean:
        return "event.success"
    if "city" in s_clean or "district" in s_clean or "location" in s_clean or "where this event was made" in s_clean or "place" in s_clean:
        return "event.geo"

    return "__unknown__"


# --- Atomic Leaf Parser ---


def _parse_leaf(clause: str, strings: list[str], parens: list[str]) -> dict[str, Any]:
    """Parse a single atomic condition clause into {"fact": ..., "op": ..., "value": ...}."""
    s = _restore_parens(clause, parens).strip()
    s = re.sub(r"^(?:the\s+fact\s+that\s+|that\s+)", "", s, flags=re.I).strip()
    low = s.lower()

    # 1. Special empty-list literal phrasing
    if re.search(r"\bempty\s+list\s+of\s+conditions\b", low):
        if "all" in low or "always true" in low:
            return {"all": []}
        return {"any": []}

    # 2. Shorthand event/fact idioms (from Rule Language §1.7 & §2)
    # e.g., "it's a transfer to a payee they have never paid before"
    m_tr_new = re.match(
        r"^(?:it(?:'s|\s+is)\s+(?:a\s+)?transfer\s+to\s+(?:a\s+)?payee\s+.*never\s+paid\s+before)$",
        low,
    )
    if m_tr_new:
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    # "it's a transfer" / "this event is a transfer" / "it is a card payment"
    m_etype = re.match(
        r"^(?:(?:it|this(?:\s+event)?|the\s+event)(?:'s|\s+is)\s+(?:a|an)?\s*)(login|device change|sim swap|password reset|beneficiary add|transfer|mfs cash-out|mfs cashout|card payment|bill payment|salary credit|incoming remittance|analyst verdict)$",
        low,
    )
    if m_etype:
        return {"fact": "event.type", "op": "eq", "value": _parse_single_value(m_etype.group(1), strings)}

    # "sent by RTGS" / "via NPSB" / "rail is RTGS"
    m_rail = re.match(r"^(?:(?:it(?:'s|\s+is)\s+)?sent\s+(?:by|via|over)\s+|via\s+)(npsb|beftn|rtgs|internal(?:\s+transfer)?)$", low)
    if m_rail:
        return {"fact": "event.rail", "op": "eq", "value": _parse_single_value(m_rail.group(1), strings)}

    # "the customer is an elderly customer" / "elderly customers"
    m_seg = re.match(r"^(?:the\s+)?customers?\s+(?:is|are)\s+(?:an?\s+)?(student|students|salaried|business|elderly(?:\s+customers?)?|expat\s+family|general)$", low)
    if m_seg:
        return {"fact": "event.customer.segment", "op": "eq", "value": _parse_single_value(m_seg.group(1), strings)}

    # "customer is aged 60 or more"
    m_age = re.match(r"^(?:the\s+)?customer\s+is\s+aged\s+(18-25|26-35|36-45|46-59|60\+|60\s+or\s+more|60\s+or\s+older)$", low)
    if m_age:
        return {"fact": "event.customer.age_band", "op": "eq", "value": _parse_single_value(m_age.group(1), strings)}

    # "card used online" / "paid online" / "at a point of sale"
    if re.fullmatch(r"(?:the\s+)?(?:card\s+(?:was\s+)?used\s+|paid\s+|it\s+is\s+)?online", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.fullmatch(r"(?:the\s+)?(?:card\s+(?:was\s+)?used\s+)?at\s+a\s+point\s+of\s+sale", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}

    # "the payee is new" / "never paid this payee before"
    if re.search(r"^(?:the\s+)?(?:payee|counterparty|recipient)\s+is\s+new$|never\s+paid\s+(?:this\s+)?(?:payee|recipient)\s+before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    # "the payee is confirmed fraud" / "confirmed as a fraudster"
    if re.search(r"(?:payee|counterparty|recipient).*(?:confirmed\s+(?:as\s+)?(?:a\s+)?fraud(?:ster)?|known\s+fraudster)", low):
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}

    # "the login succeeded" / "the login failed"
    if re.fullmatch(r"(?:the\s+)?login\s+(?:succeeded|worked)", low):
        return {"fact": "event.success", "op": "eq", "value": True}
    if re.fullmatch(r"(?:the\s+)?login\s+failed", low):
        return {"fact": "event.success", "op": "eq", "value": False}

    # "from the customer's home city" / "the event happened in the customer's home city"
    if re.fullmatch(
        r"(?:the\s+)?(?:event|transaction|payment|transfer)\s+(?:is|was|happened)\s+(?:from|at|in)\s+(?:the\s+)?(?:customer['’]s|their)\s+(?:home|usual)\s+(?:city|district|geo)",
        low,
    ):
        return {"fact": "txn.geo_is_home", "op": "eq", "value": True}

    # 3. General pattern: <subject> <operator_phrase> <value>
    # Check is_missing first
    m_miss = re.match(r"^(.+?)\s+is\s+(?:missing(?:\s+or\s+null)?|null\s+or\s+missing)$", s, re.I)
    if m_miss:
        return {"fact": _match_feature_or_fact(m_miss.group(1)), "op": "is_missing", "value": None}

    # contains_any: "<subject> contains any of these, ignoring case: <list>"
    m_ca = re.match(
        r"^(.+?)\s+contains\s+any\s+of(?:\s+these)?(?:,\s*ignoring\s+case)?\s*:?\s*(.+)$",
        s,
        re.I,
    )
    if m_ca:
        fact = _match_feature_or_fact(m_ca.group(1))
        vals = _parse_value_list(m_ca.group(2), strings)
        return {"fact": fact, "op": "contains_any", "value": [str(v) if v is not None else "" for v in vals]}

    # in / not_in
    m_notin = re.match(
        r"^(.+?)\s+(?:is\s+none\s+of(?:\s+these)?|is\s+not\s+one\s+of(?:\s+these)?)\s*:?\s*(.+)$",
        s,
        re.I,
    )
    if m_notin:
        return {
            "fact": _match_feature_or_fact(m_notin.group(1)),
            "op": "not_in",
            "value": _parse_value_list(m_notin.group(2), strings),
        }

    m_in = re.match(
        r"^(.+?)\s+(?:is\s+one\s+of(?:\s+these)?|is\s+in)\s*:?\s*(.+)$",
        s,
        re.I,
    )
    if m_in:
        return {
            "fact": _match_feature_or_fact(m_in.group(1)),
            "op": "in",
            "value": _parse_value_list(m_in.group(2), strings),
        }

    # Numeric comparisons: gte, lte, gt, lt (must check multi-word before single-word!)
    # Pattern A: "<subject> <verb> <N> [units] or more" / "at least <N> [units]"
    # Watch out for SIM swap / time-since / count phrases like:
    # "the customer's SIM was swapped 60 minutes ago or less"
    # "the customer has failed to log in 2 or more times in the 45 minutes before this event"
    # "this account already made at least 1 outgoing payment (...) in the 10 minutes before this one"
    op_num_patterns: list[tuple[re.Pattern[str], str]] = [
        (re.compile(r"^(.+)\s+(-?\d+)\s*(?:Taka|minutes?(?:\s+ago)?|days?(?:\s+ago)?|times?|%|percent)?\s+or\s+more(.*)$", re.I), "gte"),
        (re.compile(r"^(.+)\s+(-?\d+)\s*(?:Taka|minutes?(?:\s+ago)?|days?(?:\s+ago)?|times?|%|percent)?\s+or\s+less(.*)$", re.I), "lte"),
        (re.compile(r"^(.+)\s+at\s+least\s+(-?\d+)\s*(?:Taka|minutes?(?:\s+ago)?|days?(?:\s+ago)?|times?|%|percent)?(.*)$", re.I), "gte"),
        (re.compile(r"^(.+)\s+(?:no\s+more\s+than|at\s+most)\s+(-?\d+)\s*(?:Taka|minutes?(?:\s+ago)?|days?(?:\s+ago)?|times?|%|percent)?(.*)$", re.I), "lte"),
        (re.compile(r"^(.+)\s+more\s+than\s+(-?\d+)\s*(?:Taka|minutes?(?:\s+ago)?|days?(?:\s+ago)?|times?|%|percent)?(.*)$", re.I), "gt"),
        (re.compile(r"^(.+)\s+(?:less|fewer)\s+than\s+(-?\d+)\s*(?:Taka|minutes?(?:\s+ago)?|days?(?:\s+ago)?|times?|%|percent)?(.*)$", re.I), "lt"),
    ]
    best_num_match: tuple[int, re.Match[str], str] | None = None
    for pat, op in op_num_patterns:
        m = pat.match(s)
        if m:
            pos = m.start(2)
            if best_num_match is None or pos > best_num_match[0]:
                best_num_match = (pos, m, op)
    if best_num_match is not None:
        _, m, op = best_num_match
        subj = (m.group(1) + " " + m.group(3)).strip()
        # Clean trailing linking verbs from subj
        subj = re.sub(r"\s+(?:is|are|was|were|equals)$", "", subj, flags=re.I).strip()
        val = int(m.group(2))
        fact = _match_feature_or_fact(subj)
        return {"fact": fact, "op": op, "value": val}

    # neq: explicit multi-word first, then "is not"
    m_neq = re.match(
        r"^(.+?)\s+(?:is\s+not\s+equal\s+to|does\s+not\s+equal|is\s+something\s+other\s+than)\s+(.+)$",
        s,
        re.I,
    ) or re.match(r"^(.+?)\s+is\s+not\s+(.+)$", s, re.I)
    if m_neq:
        fact = _match_feature_or_fact(m_neq.group(1))
        val = _parse_single_value(m_neq.group(2), strings)
        return {"fact": fact, "op": "neq", "value": val}

    # eq: explicit "is equal to" / "equals" first, then "is" / "was" (preferring the rightmost split for value tail)
    m_eq = re.match(
        r"^(.+?)\s+(?:is\s+equal\s+to|equals)\s+(.+)$",
        s,
        re.I,
    )
    if not m_eq:
        m_eq = re.match(
            r"^(.+)\s+(?:is|was)\s+((?:the\s+(?:number|string|boolean)\s+.+|true|false|null|-?\d+|__STR_\d+__|[A-Z0-9_+-]+))$",
            s,
            re.I,
        ) or re.match(r"^(.+)\s+(?:is|was)\s+(.+)$", s, re.I)
    if m_eq:
        fact = _match_feature_or_fact(m_eq.group(1))
        val = _parse_single_value(m_eq.group(2), strings)
        return {"fact": fact, "op": "eq", "value": val}

    raise CompilationError(f"Cannot parse leaf condition: {s}")


# --- Grouping / Recursive Condition Parser ---


def _split_top_level_list(body: str) -> list[str]:
    """Split a spoken list body (e.g. 'A, B, and C' or 'A, B, or C') respecting nested structures."""
    # Protect sub-phrases like "both ... and ...", "either ... or ...", "or more", "or less", "missing or null"
    items: list[str] = []
    # Tokenize by commas and conjunctions carefully
    # First split by `;` if present
    if ";" in body:
        raw_parts = [p.strip() for p in body.split(";") if p.strip()]
    else:
        raw_parts = _smart_split_clauses(body, sep_kind="both")
    for p in raw_parts:
        p = re.sub(r"^(?:and|or)\s+", "", p.strip(), flags=re.I).strip()
        if p:
            items.append(p)
    return items


def _smart_split_clauses(text: str, sep_kind: str) -> list[str]:
    """Split text at top-level conjunctions ('and', 'or', ',') without breaking inside
    'both...and', 'either...or', 'or more', 'or less', 'missing or null', 'none of ...', 'one of ...', or colons.
    """
    # Use a scanner over tokens
    n = len(text)
    clauses: list[str] = []
    cur_start = 0
    i = 0
    both_depth = 0
    either_depth = 0
    in_list_tail = False  # After "one of", "none of", "contains any of"
    in_paren_phrase = False  # After ", including ...", ", excluding ...", ", counted ...", ", ignoring ..."

    # Helper to check word boundary
    def word_at(pos: int, word: str) -> bool:
        end = pos + len(word)
        if text[pos:end].lower() != word:
            return False
        if pos > 0 and (text[pos - 1].isalnum() or text[pos - 1] == "_"):
            return False
        if end < n and (text[end].isalnum() or text[end] == "_"):
            return False
        return True

    while i < n:
        ch = text[i]
        # Track list tail keywords so commas inside value lists aren't split
        if word_at(i, "one of") or word_at(i, "none of") or word_at(i, "contains any of"):
            in_list_tail = True
        if word_at(i, "both"):
            both_depth += 1
            in_list_tail = False
            i += 4
            continue
        if word_at(i, "either"):
            either_depth += 1
            in_list_tail = False
            i += 6
            continue

        # Check ", and " / ", or " / ", " / " and " / " or "
        # At depth 0 (outside both/either pairs)
        if both_depth == 0 and either_depth == 0:
            # Comma followed by and/or
            m_cand = re.match(r"^,\s+and\s+", text[i:], re.I)
            m_cor = re.match(r"^,\s+or\s+", text[i:], re.I)
            if m_cand and sep_kind in ("and", "both"):
                in_list_tail = False
                clauses.append(text[cur_start:i].strip())
                i += m_cand.end()
                cur_start = i
                continue
            if m_cor and sep_kind in ("or", "both"):
                in_list_tail = False
                clauses.append(text[cur_start:i].strip())
                i += m_cor.end()
                cur_start = i
                continue
            if ch == "," and not in_list_tail and sep_kind == "both":
                if in_paren_phrase:
                    in_paren_phrase = False
                    i += 1
                    continue
                # Check if next text starts a participial/parenthetical modifier or continuation
                rest = text[i + 1 :].lstrip()
                if re.match(r"^(?:including|excluding|counted|ignoring)\b", rest, re.I):
                    in_paren_phrase = True
                    i += 1
                    continue
                if re.match(r"^(?:which\s+is)\b", rest, re.I):
                    i += 1
                    continue
                clauses.append(text[cur_start:i].strip())
                i += 1
                while i < n and text[i].isspace():
                    i += 1
                cur_start = i
                continue

            # Bare " and " / " or "
            if re.match(r"^\s+and\s+", text[i:], re.I) and sep_kind in ("and", "both"):
                # Don't split "and" inside "and on top of..."? Actually splitting before "on top of" is handled,
                # don't split inside "transfers and MFS cash-outs" or "A and B" value lists
                before = text[cur_start:i].lower()
                after = text[i:].lstrip()[3:].lstrip().lower()
                # Only split if 'before' looks like a complete clause (has verb/comparator) and 'after' doesn't start with unit/number
                if _looks_like_clause(before) and _looks_like_clause_start(after):
                    in_list_tail = False
                    clauses.append(text[cur_start:i].strip())
                    m_sp = re.match(r"^\s+and\s+", text[i:], re.I)
                    i += m_sp.end()
                    cur_start = i
                    continue

            if re.match(r"^\s+or\s+", text[i:], re.I) and sep_kind in ("or", "both"):
                after = text[i:].lstrip()[2:].lstrip().lower()
                before = text[cur_start:i].lower()
                if not re.match(r"^(?:more|less|null|missing|older)\b", after) and _looks_like_clause(before) and _looks_like_clause_start(after):
                    in_list_tail = False
                    clauses.append(text[cur_start:i].strip())
                    m_sp = re.match(r"^\s+or\s+", text[i:], re.I)
                    i += m_sp.end()
                    cur_start = i
                    continue
        else:
            # Consume matching 'and' for both_depth, 'or' for either_depth
            if both_depth > 0 and re.match(r"^\s+and\s+", text[i:], re.I):
                before = text[cur_start:i].lower()
                if _looks_like_clause(before):
                    both_depth -= 1
                    m_sp = re.match(r"^\s+and\s+", text[i:], re.I)
                    i += m_sp.end()
                    continue
            if either_depth > 0 and re.match(r"^\s+or\s+", text[i:], re.I):
                after = text[i:].lstrip()[2:].lstrip().lower()
                if not re.match(r"^(?:more|less|null|missing|older)\b", after):
                    either_depth -= 1
                    m_sp = re.match(r"^\s+or\s+", text[i:], re.I)
                    i += m_sp.end()
                    continue

        i += 1

    tail = text[cur_start:].strip()
    if tail:
        clauses.append(tail)
    return [c for c in clauses if c]


def _looks_like_clause(s: str) -> bool:
    return bool(
        re.search(
            r"\b(?:is|are|was|were|has|have|had|equals|contains|made|sent|paid|failed|logged|swapped|changed|reset|used|it's|on\s+top\s+of)\b|__STR_\d+__",
            s,
            re.I,
        )
    )


def _looks_like_clause_start(s: str) -> bool:
    # Avoid splitting inside "both X and Y" or "transfers and MFS cash-outs"
    return not re.match(r"^(?:more|less|null|missing|older|mfs|card|bill|login|transfer)\b", s, re.I) or bool(
        re.match(r"^(?:the|this|a|an|it|both|either|all|any|on\s+top|one|two|three|four|five|their|customer|account|payee|counterparty)\b", s, re.I)
    )


def _find_matching_conjunction(text: str, kind: str) -> int:
    """Find the top-level 'and' (for both) or 'or' (for either) balancing nested both/either."""
    n = len(text)
    i = 0
    both_d = 0
    either_d = 0
    while i < n:
        if re.match(r"^both\b", text[i:], re.I) and (i == 0 or not text[i - 1].isalnum()):
            both_d += 1
            i += 4
            continue
        if re.match(r"^either\b", text[i:], re.I) and (i == 0 or not text[i - 1].isalnum()):
            either_d += 1
            i += 6
            continue
        if kind == "and" and both_d == 0 and either_d == 0:
            m = re.match(r"^,?\s+and\s+", text[i:], re.I)
            if m and _looks_like_clause(text[:i]) and _looks_like_clause_start(text[i + m.end() :]):
                return i
        if kind == "or" and both_d == 0 and either_d == 0:
            m = re.match(r"^,?\s+or\s+", text[i:], re.I)
            if m:
                after = text[i + m.end() :].lstrip().lower()
                if not re.match(r"^(?:more|less|null|missing|older)\b", after) and _looks_like_clause(text[:i]):
                    return i
        if both_d > 0 and re.match(r"^\s+and\s+", text[i:], re.I) and _looks_like_clause(text[:i]):
            both_d -= 1
            i += 4
            continue
        if either_d > 0 and re.match(r"^\s+or\s+", text[i:], re.I):
            after = text[i:].lstrip()[2:].lstrip().lower()
            if not re.match(r"^(?:more|less|null|missing|older)\b", after):
                either_d -= 1
                i += 3
                continue
        i += 1
    return -1


def _parse_condition(expr: str, strings: list[str], parens: list[str]) -> dict[str, Any]:
    """Recursively parse a condition expression into a condition AST."""
    s = expr.strip()
    # Strip trailing comma/period
    s = re.sub(r"[,;\s]+$", "", s).strip()
    # Strip leading "on top of both of those" / "on top of that" if leftover inside a branch
    s = re.sub(r"^(?:on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s*,?\s*)", "", s, flags=re.I).strip()

    # Check empty list of conditions
    if re.search(r"\bempty\s+list\s+of\s+conditions\b", s, re.I):
        if "all" in s.lower() or "always true" in s.lower():
            return {"all": []}
        return {"any": []}

    # 1. Check top-level "it is not the case that ..." when it covers a group or the whole expr
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, re.I | re.S)
    if m_not:
        inner = m_not.group(1).strip()
        starts_group = bool(
            re.match(
                r"^(?:both\b|either\b|all\s+of\b|any(?:\s+one)?\s+of\b|at\s+least\s+one\s+of\b|(?:two|three|four|five|six|\d+)\s+things\b)",
                inner,
                re.I,
            )
        )
        if starts_group:
            return {"not": _parse_condition(inner, strings, parens)}
        # Otherwise check if there are outer top-level splits outside this not-clause
        and_parts_chk = _smart_split_clauses(s, "and")
        or_parts_chk = _smart_split_clauses(s, "or")
        if len(and_parts_chk) == 1 and len(or_parts_chk) == 1:
            return {"not": _parse_condition(inner, strings, parens)}

    # 2. Check prefix list forms: "all of these:", "any one of these:", "three things come together:", etc.
    m_all_list = re.match(
        r"^(?:all\s+of\s+(?:these|the\s+following)(?:\s+hold)?|(?:two|three|four|five|six|\d+)\s+things(?:\s+come\s+together|\s+hold|\s+are\s+true)?)\s*:\s*(.+)$",
        s,
        re.I | re.S,
    )
    if m_all_list:
        parts = _split_top_level_list(m_all_list.group(1))
        return {"all": [_parse_condition(p, strings, parens) for p in parts]}

    m_any_list = re.match(
        r"^(?:any(?:\s+one)?\s+of\s+(?:these|the\s+following)|at\s+least\s+one\s+of\s+(?:these|the\s+following)|either\s+of\s+these)\s*:\s*(.+)$",
        s,
        re.I | re.S,
    )
    if m_any_list:
        parts = _split_top_level_list(m_any_list.group(1))
        return {"any": [_parse_condition(p, strings, parens) for p in parts]}

    # 3. Check top-level splits (e.g., "A, and B, and on top of both of those C")
    and_parts = _smart_split_clauses(s, "and")
    if len(and_parts) > 1:
        return {"all": [_parse_condition(p, strings, parens) for p in and_parts]}

    or_parts = _smart_split_clauses(s, "or")
    if len(or_parts) > 1:
        return {"any": [_parse_condition(p, strings, parens) for p in or_parts]}

    # 4. Check "both X and Y" / "either X or Y"
    if re.match(r"^both\s+", s, re.I):
        inner = s[4:].strip()
        idx = _find_matching_conjunction(inner, "and")
        if idx != -1:
            left = inner[:idx].strip()
            m_sep = re.match(r"^,?\s+and\s+", inner[idx:], re.I)
            right = inner[idx + (m_sep.end() if m_sep else 4) :].strip()
            return {"all": [_parse_condition(left, strings, parens), _parse_condition(right, strings, parens)]}

    if re.match(r"^either\s+", s, re.I):
        inner = s[6:].strip()
        idx = _find_matching_conjunction(inner, "or")
        if idx != -1:
            left = inner[:idx].strip()
            m_sep = re.match(r"^,?\s+or\s+", inner[idx:], re.I)
            right = inner[idx + (m_sep.end() if m_sep else 3) :].strip()
            return {"any": [_parse_condition(left, strings, parens), _parse_condition(right, strings, parens)]}

    # 5. Atomic leaf
    return _parse_leaf(s, strings, parens)


def compile_rule(rule_obj: dict[str, Any]) -> dict[str, Any]:
    """Compile a single JSON rule {id, priority, enabled, text} into its AST."""
    text = rule_obj["text"]
    no_str, strings = _extract_quoted_strings(text)
    no_paren, parens = _extract_parens(no_str)

    then_obj, stop, cond_text = _parse_outcome_and_split(no_paren)
    when_ast = _parse_condition(cond_text, strings, parens)

    return {
        "id": rule_obj["id"],
        "priority": rule_obj["priority"],
        "enabled": rule_obj["enabled"],
        "when": when_ast,
        "then": then_obj,
        "stop": stop,
    }


def compile_ruleset(ruleset: dict[str, Any]) -> dict[str, Any]:
    """Compile an entire ruleset dict; raises CompilationError on failure."""
    compiled_rules: list[dict[str, Any]] = []
    for r in ruleset["rules"]:
        if not r["enabled"]:
            # Disabled rules don't execute, though we can still compile or skip;
            # Rule Language §1.8: "If you cannot compile a ruleset, answer 422".
            # Compiling enabled rules (and trying disabled ones if valid) is safe;
            # let's compile all rules so 422 is caught consistently.
            compiled_rules.append(compile_rule(r))
        else:
            compiled_rules.append(compile_rule(r))

    # Sort by (priority, id) ascending Unicode code-point order
    compiled_rules.sort(key=lambda r: (r["priority"], r["id"]))

    return {
        "version": ruleset["version"],
        "default": ruleset["default"],
        "rules": compiled_rules,
    }
