"""Comprehensive test suite for Night Watch."""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import app
from engine import NightWatchEngine
from rule_parser import compile_rule


def base_customer(cid="C-101", home_geo="Dhaka", avg_out=30000):
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 2,
        "avg_monthly_out": avg_out,
        "home_geo": home_geo,
    }


def session_start_event(
    session_id="S-1",
    accounts=None,
    rules=None,
    hold_cap=2,
    gap_ms=150,
    ts="2026-12-10T23:00:00+06:00",
):
    if accounts is None:
        accounts = [
            {"account_id": "A-101", "customer_id": "C-101", "balance": 100000},
            {"account_id": "A-102", "customer_id": "C-102", "balance": 50000},
        ]
    if rules is None:
        rules = {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        }
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T06:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": gap_ms,
            "accounts": accounts,
            "rules": rules,
        },
    }


class TestRuleParser(unittest.TestCase):
    def test_night0_examples_from_spec(self):
        r1 = {
            "id": "R-ATO-02",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the customer's SIM was swapped 60 minutes ago or less, "
                "and it's a transfer to a payee they have never paid before, "
                "and on top of both of those either the amount is 50000 Taka or more "
                "or the account has already sent 1 or more outgoing payments "
                "(transfers, MFS cash-outs, card payments or bill payments) "
                "in the 10 minutes before this one, then decline it as an account takeover, "
                "freeze the account, and don't check any further rules."
            ),
        }
        c1 = compile_rule(r1)
        self.assertEqual(
            c1["when"],
            {
                "all": [
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    {
                        "any": [
                            {"fact": "event.amount", "op": "gte", "value": 50000},
                            {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                        ]
                    },
                ]
            },
        )
        self.assertEqual(
            c1["then"],
            {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        )
        self.assertTrue(c1["stop"])

        r2 = {
            "id": "R-ATO-02",
            "priority": 10,
            "enabled": True,
            "text": (
                "Decline it as an account takeover and freeze the account when three things "
                "come together: the customer's latest SIM swap was 60 minutes ago or less, "
                "it's a transfer to a payee this customer has never paid before, "
                "and either the amount is at least 50000 Taka or this account already made "
                "at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) "
                "in the 10 minutes before this one. Once that matches, don't check any further rules."
            ),
        }
        c2 = compile_rule(r2)
        self.assertEqual(c2["when"], c1["when"])
        self.assertEqual(c2["then"], c1["then"])
        self.assertTrue(c2["stop"])

        r3 = {
            "id": "R-ATO-03",
            "priority": 20,
            "enabled": True,
            "text": (
                "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
                "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, "
                "and keep checking the rest."
            ),
        }
        c3 = compile_rule(r3)
        self.assertEqual(
            c3["when"],
            {
                "all": [
                    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                ]
            },
        )
        self.assertEqual(c3["then"], {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"})
        self.assertFalse(c3["stop"])

    def test_contains_any_bangla_and_not_and_unknown_window(self):
        r = {
            "id": "R-SCAM-1",
            "priority": 5,
            "enabled": True,
            "text": (
                'If the memo contains any of these, ignoring case: "invest", "ক্যাশ", '
                'and it is not the case that the event happened in the customer\'s home city, '
                "and the number of failed logins in the 15 minutes before this event is 3 or more, "
                "then hold it for the analysts as a social engineering scam, and keep checking the rest."
            ),
        }
        c = compile_rule(r)
        # Note: 15m failed logins is NOT in keyword table -> __unknown__!
        self.assertEqual(
            c["when"],
            {
                "all": [
                    {"fact": "event.memo", "op": "contains_any", "value": ["invest", "ক্যাশ"]},
                    {"not": {"fact": "txn.geo_is_home", "op": "eq", "value": True}},
                    {"fact": "__unknown__", "op": "gte", "value": 3},
                ]
            },
        )

    def test_type_mismatch_and_lists(self):
        r = {
            "id": "R-TYPE",
            "priority": 1,
            "enabled": True,
            "text": (
                'If whether the payee is new is equal to the number 1, '
                'or the merchant\'s country is none of these: "BD", "SG", '
                'then approve it with no fraud reason, and don\'t check any further rules.'
            ),
        }
        c = compile_rule(r)
        self.assertEqual(
            c["when"],
            {
                "any": [
                    {"fact": "counterparty.is_new", "op": "eq", "value": 1},
                    {"fact": "event.merchant.country", "op": "not_in", "value": ["BD", "SG"]},
                ]
            },
        )

    def test_tricky_inner_threshold_features_and_home_geo(self):
        r = {
            "id": "R-TRICKY",
            "priority": 1,
            "enabled": True,
            "text": (
                "If all of these: "
                "the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 Taka in the 60 minutes before this event is less than 2, "
                "the number of earlier card payments of the same card of 100 Taka or less in the 10 minutes before this event is 3 or more, "
                'and the customer\'s home city is "Dhaka", '
                "then hold it for the analysts as card testing, and keep checking the rest."
            ),
        }
        c = compile_rule(r)
        self.assertEqual(
            c["when"],
            {
                "all": [
                    {"fact": "f.dev_big_60m", "op": "lt", "value": 2},
                    {"fact": "f.small_card_10m", "op": "gte", "value": 3},
                    {"fact": "event.customer.home_geo", "op": "eq", "value": "Dhaka"},
                ]
            },
        )


class TestEngineAndPipeline(unittest.TestCase):
    def test_full_pipeline_holds_verdicts_freeze_and_idempotency(self):
        eng = NightWatchEngine()
        rules = {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-HOLD-1",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If the amount is 20000 Taka or more, and the payee is new, "
                        "then hold it for the analysts as mule activity, and keep checking the rest."
                    ),
                },
                {
                    "id": "R-FRAUD-PAYEE",
                    "priority": 5,
                    "enabled": True,
                    "text": (
                        "If the payee is confirmed fraud, then decline it as mule activity, "
                        "freeze the account, and don't check any further rules."
                    ),
                },
            ],
        }
        st, body = eng.handle_event(session_start_event("S-A", rules=rules, hold_cap=1))
        self.assertEqual(st, 200)
        self.assertEqual(body["decision"], "ACK")

        # seq 2: INTERNAL transfer 25000 to new payee A-102 -> HOLD
        tr2 = {
            "session_id": "S-A",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:05:00+06:00",
            "received_at": "2026-12-10T23:05:01+06:00",
            "customer": base_customer(),
            "account_id": "A-101",
            "amount": 25000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "A-102",
                "bank": "Byte City Bank",
                "name": "Bob",
                "first_seen": None,
            },
        }
        st, b2 = eng.handle_event(tr2)
        self.assertEqual(st, 200)
        self.assertEqual(b2["decision"], "HOLD")
        self.assertEqual(b2["balance_after"], 75000)
        self.assertEqual(b2["matched_rules"], ["R-HOLD-1"])
        self.assertEqual(b2["facts"], {"counterparty.confirmed_fraud": False, "counterparty.is_new": True})

        # seq 3: another HOLD in same hour -> HOLD_CAPACITY_EXCEEDED -> APPROVE!
        tr3 = dict(tr2, seq=3, ts="2026-12-10T23:10:00+06:00", received_at="2026-12-10T23:10:00+06:00", amount=20000)
        st, b3 = eng.handle_event(tr3)
        self.assertEqual(st, 200)
        self.assertEqual(b3["decision"], "APPROVE")
        self.assertEqual(b3["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(b3["matched_rules"], ["R-HOLD-1"])
        self.assertEqual(b3["balance_after"], 55000)

        # seq 4: ANALYST_VERDICT FRAUD on seq 2 -> releases 25000 AND marks A-102 confirmed_fraud
        av4 = {
            "session_id": "S-A",
            "seq": 4,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T23:12:00+06:00",
            "received_at": "2026-12-10T23:12:00+06:00",
            "ref_seq": 2,
            "verdict": "FRAUD",
        }
        st, b4 = eng.handle_event(av4)
        self.assertEqual((st, b4["decision"]), (200, "ACK"))

        # seq 5: transfer to A-102 -> R-FRAUD-PAYEE matches -> DECLINE + FREEZE, balance restored to 80000!
        tr5 = dict(tr2, seq=5, ts="2026-12-10T23:15:00+06:00", received_at="2026-12-10T23:15:00+06:00", amount=5000)
        st, b5 = eng.handle_event(tr5)
        self.assertEqual(b5["decision"], "DECLINE")
        self.assertEqual(b5["actions"], [{"type": "FREEZE", "account_id": "A-101"}])
        self.assertEqual(b5["balance_after"], 80000)

        # seq 6: subsequent money-out on frozen account -> ACCOUNT_FROZEN
        bp6 = {
            "session_id": "S-A",
            "seq": 6,
            "type": "BILL_PAY",
            "ts": "2026-12-10T23:16:00+06:00",
            "received_at": "2026-12-10T23:16:00+06:00",
            "customer": base_customer(),
            "account_id": "A-101",
            "amount": 500,
            "biller_category": "ELECTRICITY",
        }
        st, b6 = eng.handle_event(bp6)
        self.assertEqual(b6["decision"], "DECLINE")
        self.assertEqual(b6["reason_codes"], ["ACCOUNT_FROZEN"])

        # seq 7: SALARY_CREDIT into frozen account still credits!
        sc7 = {
            "session_id": "S-A",
            "seq": 7,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T23:17:00+06:00",
            "received_at": "2026-12-10T23:17:00+06:00",
            "customer": base_customer(),
            "account_id": "A-101",
            "amount": 10000,
            "source": "Acme Corp",
        }
        st, b7 = eng.handle_event(sc7)
        self.assertEqual(b7["decision"], "APPROVE")
        self.assertEqual(b7["balance_after"], 90000)

        # Duplicate of seq 2 must return exact same response b2
        st_dup, b2_dup = eng.handle_event(tr2)
        self.assertEqual((st_dup, b2_dup), (200, b2))

        # Payload mismatch on seq 2 -> 409 PAYLOAD_MISMATCH
        st_mm, b_mm = eng.handle_event(dict(tr2, amount=25001))
        self.assertEqual((st_mm, b_mm), (409, {"error": "PAYLOAD_MISMATCH"}))

    def test_out_of_order_and_gap_timeout_and_stale_seq(self):
        eng = NightWatchEngine()
        eng.handle_event(session_start_event("S-OOO", gap_ms=120))

        ev2 = {
            "session_id": "S-OOO",
            "seq": 2,
            "type": "SIM_SWAP",
            "ts": "2026-12-10T23:01:00+06:00",
            "received_at": "2026-12-10T23:01:00+06:00",
            "customer": base_customer(),
        }
        ev3 = dict(ev2, seq=3, ts="2026-12-10T23:02:00+06:00")
        ev5 = dict(ev2, seq=5, ts="2026-12-10T23:04:00+06:00")
        ev4 = dict(ev2, seq=4, ts="2026-12-10T23:03:00+06:00")

        results = {}

        def send(k, ev):
            results[k] = eng.handle_event(ev)

        # Send seq 3 before seq 2
        t3 = threading.Thread(target=send, args=(3, ev3))
        t3.start()
        time.sleep(0.03)
        send(2, ev2)
        t3.join(timeout=2)
        self.assertEqual(results[2][0], 200)
        self.assertEqual(results[3][0], 200)

        # Skip seq 4 (drop it), send seq 5 -> waits ~120ms then succeeds
        t0 = time.monotonic()
        send(5, ev5)
        elapsed = time.monotonic() - t0
        self.assertEqual(results[5][0], 200)
        self.assertGreaterEqual(elapsed, 0.10)

        # Now late seq 4 arrives -> 409 STALE_SEQ
        st4, b4 = eng.handle_event(ev4)
        self.assertEqual((st4, b4), (409, {"error": "STALE_SEQ"}))

    def test_concurrent_rush_hour_no_double_spend(self):
        eng = NightWatchEngine()
        # Balance 50000, 30 concurrent 5000 Taka bill payments -> exactly 10 APPROVE, 20 INSUFFICIENT_FUNDS
        eng.handle_event(
            session_start_event(
                "S-RUSH",
                accounts=[{"account_id": "A-101", "customer_id": "C-101", "balance": 50000}],
                gap_ms=500,
            )
        )
        results: list[tuple[int, dict]] = [None] * 30  # type: ignore

        def worker(i: int):
            seq = i + 2
            sec = seq % 60
            ev = {
                "session_id": "S-RUSH",
                "seq": seq,
                "type": "BILL_PAY",
                "ts": f"2026-12-10T23:05:{sec:02d}+06:00",
                "received_at": f"2026-12-10T23:05:{sec:02d}+06:00",
                "customer": base_customer(),
                "account_id": "A-101",
                "amount": 5000,
                "biller_category": "ELECTRICITY",
            }
            results[i] = eng.handle_event(ev)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(30)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        approved = sum(1 for st, b in results if st == 200 and b["decision"] == "APPROVE")
        declined = sum(1 for st, b in results if st == 200 and b["decision"] == "DECLINE" and b["reason_codes"] == ["INSUFFICIENT_FUNDS"])
        self.assertEqual(approved, 10)
        self.assertEqual(declined, 20)
        self.assertEqual(results[-1][1]["balance_after"], 0)

    def test_flask_http_endpoints_and_400_errors(self):
        client = app.test_client()
        r = client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"status": "ok"})

        r = client.post("/decide", data="{bad json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json(), {"error": "MALFORMED_JSON"})

        r = client.post("/decide", data=json.dumps({"session_id": "NOPE", "seq": 2, "type": "SIM_SWAP", "ts": "2026-12-10T23:00:00+06:00", "received_at": "2026-12-10T23:00:00+06:00", "customer": base_customer()}), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json(), {"error": "UNKNOWN_SESSION"})

    def test_400_takes_no_seq_turn_and_422_takes_seq_turn(self):
        eng = NightWatchEngine()
        bad_rules = {
            "version": "R-BAD",
            "default": {"decision": "HOLD", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-UNPARSEABLE",
                    "priority": 1,
                    "enabled": True,
                    "text": "gibberish text without outcome or stop",
                }
            ],
        }
        st, body = eng.handle_event(session_start_event("S-422", rules=bad_rules, hold_cap=5))
        self.assertEqual((st, body), (422, {"error": "COMPILATION_FAILED"}))
        # Duplicate of seq 1 gets 422
        st2, body2 = eng.handle_event(session_start_event("S-422", rules=bad_rules, hold_cap=5))
        self.assertEqual((st2, body2), (422, {"error": "COMPILATION_FAILED"}))

        # Send invalid seq=2 (negative amount -> 400 INVALID_FIELD)
        bad_ev2 = {
            "session_id": "S-422",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T23:05:00+06:00",
            "received_at": "2026-12-10T23:05:00+06:00",
            "customer": base_customer(),
            "account_id": "A-101",
            "amount": -5,
            "biller_category": "ELECTRICITY",
        }
        self.assertEqual(eng.handle_event(bad_ev2), (400, {"error": "INVALID_FIELD"}))

        # Valid seq=2 still takes seq 2 and hits ruleset default (HOLD)
        good_ev2 = dict(bad_ev2, amount=1000)
        st_g, b_g = eng.handle_event(good_ev2)
        self.assertEqual(st_g, 200)
        self.assertEqual(b_g["decision"], "HOLD")
        self.assertEqual(b_g["balance_after"], 99000)

        # RULES_UPDATE with bad rules returns 422 and takes seq 3
        ru3 = {
            "session_id": "S-422",
            "seq": 3,
            "type": "RULES_UPDATE",
            "ts": "2026-12-10T23:06:00+06:00",
            "received_at": "2026-12-10T23:06:00+06:00",
            "rules": bad_rules,
        }
        self.assertEqual(eng.handle_event(ru3), (422, {"error": "COMPILATION_FAILED"}))

        # UNKNOWN_ACCOUNT check
        bad_acc = dict(good_ev2, seq=4, account_id="A-999")
        self.assertEqual(eng.handle_event(bad_acc), (400, {"error": "UNKNOWN_ACCOUNT"}))

    def test_builtin_facts_and_windowed_features(self):
        eng = NightWatchEngine()
        rules = {
            "version": "R-FEAT",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-1",
                    "priority": 1,
                    "enabled": True,
                    "text": (
                        "If all of these: "
                        "the hour in Dhaka is 23 or more, "
                        "whether the event happened in the customer's home city is false, "
                        "the amount as a percentage of the customer's average monthly outgoing is 50 or more, "
                        "the number of days ago the customer first paid this payee is 10 or less, "
                        "full minutes since this customer last added this payee as a beneficiary is 30 or less, "
                        "the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, including this payment, is 20000 or more, "
                        "and the number of different senders among transfers to the same payee in the 60 minutes before this one, including this one, is 1 or more, "
                        "then hold it for the analysts as mule activity, and don't check any further rules."
                    ),
                },
                {
                    "id": "R-DISABLED",
                    "priority": 2,
                    "enabled": False,
                    "text": "If the available balance is 0 or more, approve it with no fraud reason, and keep checking the rest.",
                },
            ],
        }
        eng.handle_event(session_start_event("S-FEAT", rules=rules, hold_cap=5))

        # seq 2: BENEFICIARY_ADD at 23:00
        eng.handle_event({
            "session_id": "S-FEAT",
            "seq": 2,
            "type": "BENEFICIARY_ADD",
            "ts": "2026-12-10T23:00:00+06:00",
            "received_at": "2026-12-10T23:00:00+06:00",
            "customer": base_customer(avg_out=30000, home_geo="Dhaka"),
            "beneficiary": {"account_id": "X-500", "bank": "EBL", "name": "Mule"},
        })

        # seq 3: TRANSFER at 23:10:30 from Chattogram, amount 20000, first_seen 2026-12-05 (5 days ago)
        st, b3 = eng.handle_event({
            "session_id": "S-FEAT",
            "seq": 3,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:10:30+06:00",
            "received_at": "2026-12-10T23:10:30+06:00",
            "customer": base_customer(avg_out=30000, home_geo="Dhaka"),
            "account_id": "A-101",
            "amount": 20000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Chattogram",
            "counterparty": {
                "account_id": "X-500",
                "bank": "EBL",
                "name": "Mule",
                "first_seen": "2026-12-05",
            },
        })
        self.assertEqual(st, 200)
        self.assertEqual(b3["decision"], "HOLD")
        self.assertEqual(b3["matched_rules"], ["R-1"])
        # Note: R-DISABLED's account.balance MUST NOT be echoed!
        self.assertEqual(
            b3["facts"],
            {
                "counterparty.first_seen_days": 5,
                "counterparty.mins_since_beneficiary_add": 10,
                "f.out_sum_30m_inc": 20000,
                "f.senders_to_cp_60m": 1,
                "txn.amount_pct_of_monthly_avg": 66,
                "txn.geo_is_home": False,
                "txn.hour": 23,
            },
        )


if __name__ == "__main__":
    unittest.main()
