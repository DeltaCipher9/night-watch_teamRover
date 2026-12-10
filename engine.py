"""Night Watch session state, sequencing, ledger, and decision pipeline."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from features import DHAKA_TZ, collect_fact_names, compute_facts_for_rules, evaluate_condition
from keywords import MONEY_IN_TYPES, MONEY_OUT_TYPES, MONEY_TYPES
from rule_parser import CompilationError, compile_ruleset
from validation import json_equal, parse_ts, validate_event_envelope_and_fields


@dataclass
class OpenHold:
    account_id: str
    amount: int
    internal_credit_account: str | None


@dataclass
class PendingEntry:
    seq: int
    payload: dict[str, Any]
    arrived_at: float


@dataclass
class SessionState:
    session_id: str
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    balances: dict[str, int]
    compiled_rules: dict[str, Any]
    cond: threading.Condition = field(default_factory=threading.Condition)
    next_seq: int = 2
    payloads: dict[int, dict[str, Any]] = field(default_factory=dict)
    responses: dict[int, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    pending: dict[int, PendingEntry] = field(default_factory=dict)
    gap_started_at: dict[int, float] = field(default_factory=dict)
    history: list[tuple[dict[str, Any], datetime]] = field(default_factory=list)
    events_by_seq: dict[int, dict[str, Any]] = field(default_factory=dict)
    frozen_accounts: set[str] = field(default_factory=set)
    open_holds: dict[int, OpenHold] = field(default_factory=dict)
    holds_used_per_hour: dict[tuple[Any, int], int] = field(default_factory=dict)
    confirmed_fraud_payees: set[str] = field(default_factory=set)


_ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


class NightWatchEngine:
    """Thread-safe multi-session rule and ledger engine."""

    def __init__(self) -> None:
        self._sessions_lock = threading.Lock()
        self._sessions: dict[str, SessionState] = {}

    def handle_event(self, event: Any) -> tuple[int, dict[str, Any]]:
        """Validate, sequence, process, and return (http_status, json_body)."""
        err = validate_event_envelope_and_fields(event)
        if err is not None:
            code, status = err
            return status, {"error": code}

        session_id: str = event["session_id"]
        seq: int = event["seq"]
        etype: str = event["type"]

        if etype == "SESSION_START":
            return self._handle_session_start(event)

        with self._sessions_lock:
            session = self._sessions.get(session_id)
        if session is None:
            return 400, {"error": "UNKNOWN_SESSION"}

        # Account validation before acquiring seq turn (400 errors take no seq turn)
        if etype in MONEY_TYPES:
            if event["account_id"] not in session.balances:
                return 400, {"error": "UNKNOWN_ACCOUNT"}
            if etype == "TRANSFER" and event["rail"] == "INTERNAL":
                if event["counterparty"]["account_id"] not in session.balances:
                    return 400, {"error": "UNKNOWN_ACCOUNT"}

        return self._handle_session_event(session, event, seq)

    def _handle_session_start(self, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        session_id = event["session_id"]
        with self._sessions_lock:
            existing = self._sessions.get(session_id)
            if existing is not None:
                # Already started: handle idempotency / payload mismatch under session lock
                pass
            else:
                cfg = event["config"]
                balances = {acc["account_id"]: acc["balance"] for acc in cfg["accounts"]}
                rules_cfg = cfg["rules"]
                try:
                    compiled = compile_ruleset(rules_cfg)
                    resp = (200, dict(_ACK_BODY))
                except CompilationError:
                    compiled = {
                        "version": rules_cfg["version"],
                        "default": rules_cfg["default"],
                        "rules": [],
                    }
                    resp = (422, {"error": "COMPILATION_FAILED"})

                cur_ts = parse_ts(event["ts"])
                assert cur_ts is not None
                session = SessionState(
                    session_id=session_id,
                    hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                    gap_timeout_ms=cfg["gap_timeout_ms"],
                    balances=balances,
                    compiled_rules=compiled,
                )
                session.payloads[1] = event
                session.responses[1] = resp
                session.events_by_seq[1] = event
                session.history.append((event, cur_ts))
                self._sessions[session_id] = session
                return resp

        # Existing session idempotency check for seq=1
        with existing.cond:
            if 1 in existing.payloads:
                if json_equal(event, existing.payloads[1]):
                    return existing.responses[1]
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return 409, {"error": "STALE_SEQ"}

    def _handle_session_event(
        self, session: SessionState, event: dict[str, Any], seq: int
    ) -> tuple[int, dict[str, Any]]:
        timeout_sec = session.gap_timeout_ms / 1000.0

        with session.cond:
            # 1. Already processed -> idempotency or mismatch
            if seq in session.responses:
                if json_equal(event, session.payloads[seq]):
                    return session.responses[seq]
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Already skipped due to gap timeout
            if seq < session.next_seq:
                return 409, {"error": "STALE_SEQ"}

            # 3. Already waiting in buffer
            if seq in session.pending:
                if not json_equal(event, session.pending[seq].payload):
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                while seq not in session.responses:
                    session.cond.wait(timeout=0.5)
                return session.responses[seq]

            # 4. Register in pending buffer and notify waiters
            now = time.monotonic()
            session.pending[seq] = PendingEntry(seq=seq, payload=event, arrived_at=now)
            session.cond.notify_all()

            # Wait until it is our turn (seq == session.next_seq)
            while seq > session.next_seq:
                now = time.monotonic()
                # If the current next_seq is already in pending, let its thread process it
                if session.next_seq in session.pending:
                    session.cond.notify_all()
                    session.cond.wait(timeout=0.05)
                    continue

                # Ensure all missing slots before seq have a gap timer started
                for m in range(session.next_seq, seq):
                    if m not in session.pending and m not in session.responses:
                        session.gap_started_at.setdefault(m, now)

                started = session.gap_started_at[session.next_seq]
                deadline = started + timeout_sec
                remaining = deadline - now
                if remaining <= 0:
                    # Give up on missing session.next_seq
                    session.gap_started_at.pop(session.next_seq, None)
                    session.next_seq += 1
                    session.cond.notify_all()
                else:
                    session.cond.wait(timeout=remaining)

            # Defensive check (should never happen since seq stayed in pending)
            if seq < session.next_seq:
                session.pending.pop(seq, None)
                return 409, {"error": "STALE_SEQ"}

            # It is our turn!
            session.pending.pop(seq, None)
            session.gap_started_at.pop(seq, None)
            resp = self._process_in_order(session, event, seq)
            session.payloads[seq] = event
            session.responses[seq] = resp
            session.next_seq += 1
            session.cond.notify_all()
            return resp

    def _process_in_order(
        self, session: SessionState, event: dict[str, Any], seq: int
    ) -> tuple[int, dict[str, Any]]:
        etype = event["type"]
        cur_ts = parse_ts(event["ts"])
        assert cur_ts is not None

        if etype == "RULES_UPDATE":
            try:
                compiled = compile_ruleset(event["rules"])
                session.compiled_rules = compiled
                session.events_by_seq[seq] = event
                session.history.append((event, cur_ts))
                return 200, dict(_ACK_BODY)
            except CompilationError:
                session.events_by_seq[seq] = event
                session.history.append((event, cur_ts))
                return 422, {"error": "COMPILATION_FAILED"}

        if etype == "ANALYST_VERDICT":
            ref_seq = event["ref_seq"]
            verdict = event["verdict"]
            ref_ev = session.events_by_seq.get(ref_seq)
            if ref_ev is not None and ref_ev.get("type") == "TRANSFER" and verdict == "FRAUD":
                session.confirmed_fraud_payees.add(ref_ev["counterparty"]["account_id"])

            hold = session.open_holds.pop(ref_seq, None)
            if hold is not None:
                if verdict == "FRAUD":
                    session.balances[hold.account_id] += hold.amount
                elif verdict == "LEGIT":
                    if hold.internal_credit_account is not None:
                        session.balances[hold.internal_credit_account] += hold.amount

            session.events_by_seq[seq] = event
            session.history.append((event, cur_ts))
            return 200, dict(_ACK_BODY)

        if etype not in MONEY_TYPES:
            session.events_by_seq[seq] = event
            session.history.append((event, cur_ts))
            return 200, dict(_ACK_BODY)

        # --- Money events ---
        acc_id = event["account_id"]
        amt = event["amount"]

        # Step 1: Money coming in
        if etype in MONEY_IN_TYPES:
            session.balances[acc_id] += amt
            bal_after = session.balances[acc_id]
            session.events_by_seq[seq] = event
            session.history.append((event, cur_ts))
            return 200, {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "explanation": f"Credited {amt} Taka via {etype}.",
            }

        # --- Money-out events (Steps 2-7) ---
        assert etype in MONEY_OUT_TYPES

        # Step 2: Frozen account
        if acc_id in session.frozen_accounts:
            bal_after = session.balances[acc_id]
            session.events_by_seq[seq] = event
            session.history.append((event, cur_ts))
            return 200, {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "explanation": f"Declined {amt} Taka because account {acc_id} is frozen.",
            }

        # Step 3: Insufficient funds
        avail = session.balances[acc_id]
        if avail < amt:
            session.events_by_seq[seq] = event
            session.history.append((event, cur_ts))
            return 200, {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": avail,
                "explanation": f"Declined {amt} Taka due to insufficient available balance ({avail}).",
            }

        # Step 4: Rule engine
        ruleset = session.compiled_rules
        enabled_rules = [r for r in ruleset["rules"] if r["enabled"]]
        needed_facts: set[str] = set()
        for r in enabled_rules:
            collect_fact_names(r["when"], needed_facts)

        facts_map = compute_facts_for_rules(
            needed_facts,
            event,
            cur_ts,
            avail,
            session.confirmed_fraud_payees,
            session.history,
        )

        matched_rules: list[str] = []
        matched_reasons: list[str] = []
        matched_decisions: list[str] = []
        freeze_triggered = False

        for r in enabled_rules:
            if evaluate_condition(r["when"], event, facts_map):
                matched_rules.append(r["id"])
                dec = r["then"]["decision"]
                rc = r["then"]["reason"]
                matched_decisions.append(dec)
                if rc != "NONE" and rc not in matched_reasons:
                    matched_reasons.append(rc)
                if dec == "DECLINE" and r["then"].get("freeze"):
                    freeze_triggered = True
                if r["stop"]:
                    break

        if not matched_rules:
            decision = ruleset["default"]["decision"]
            reason_codes = [ruleset["default"]["reason"]]
        else:
            if "DECLINE" in matched_decisions:
                decision = "DECLINE"
            elif "HOLD" in matched_decisions:
                decision = "HOLD"
            else:
                decision = "APPROVE"
            reason_codes = matched_reasons if matched_reasons else ["NONE"]

        # Step 5: Hold capacity
        if decision == "HOLD":
            dhaka_dt = cur_ts.astimezone(DHAKA_TZ)
            hour_key = (dhaka_dt.date(), dhaka_dt.hour)
            used = session.holds_used_per_hour.get(hour_key, 0)
            if used >= session.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                session.holds_used_per_hour[hour_key] = used + 1

        # Step 6: Freeze
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and freeze_triggered:
            actions = [{"type": "FREEZE", "account_id": acc_id}]
            session.frozen_accounts.add(acc_id)

        # Step 7: Apply and store
        if decision == "APPROVE":
            session.balances[acc_id] -= amt
            if etype == "TRANSFER" and event["rail"] == "INTERNAL":
                session.balances[event["counterparty"]["account_id"]] += amt
        elif decision == "HOLD":
            session.balances[acc_id] -= amt
            internal_recv = (
                event["counterparty"]["account_id"]
                if (etype == "TRANSFER" and event["rail"] == "INTERNAL")
                else None
            )
            session.open_holds[seq] = OpenHold(
                account_id=acc_id,
                amount=amt,
                internal_credit_account=internal_recv,
            )

        bal_after = session.balances[acc_id]
        if matched_rules:
            explanation = (
                f"Decision {decision} (reasons: {', '.join(reason_codes)}) "
                f"after matching rules {', '.join(matched_rules)}."
            )
        else:
            explanation = f"Decision {decision} (reasons: {', '.join(reason_codes)}) by ruleset default."

        body: dict[str, Any] = {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": bal_after,
            "facts": facts_map,
            "explanation": explanation,
        }
        session.events_by_seq[seq] = event
        session.history.append((event, cur_ts))
        return 200, body
