"""Practice runner for Night_Watch_Night_0.json.

Handles both sequential deliveries and concurrent out-of-order/burst waves.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

from engine import NightWatchEngine
from validation import json_equal


def _check_delivery(idx: int, item: dict[str, Any], got_status: int, got_body: dict[str, Any]) -> tuple[int, int, list[str]]:
    ev = item["event"]
    exp_status = item["status"]
    exp_body = item["body"]
    seq = ev.get("seq")
    total = 0
    passed = 0
    fails: list[str] = []

    total += 1
    if got_status == exp_status:
        passed += 1
    else:
        fails.append(f"[delivery {idx} seq={seq}] status: expected {exp_status}, got {got_status} ({got_body})")
        return total, passed, fails

    if exp_status != 200:
        total += 1
        if json_equal(got_body, exp_body):
            passed += 1
        else:
            fails.append(f"[delivery {idx} seq={seq}] error body: expected {exp_body}, got {got_body}")
        return total, passed, fails

    for field in ("decision", "reason_codes", "matched_rules", "actions"):
        total += 1
        if json_equal(got_body.get(field), exp_body.get(field)):
            passed += 1
        else:
            fails.append(
                f"[delivery {idx} seq={seq}] {field}: expected {exp_body.get(field)!r}, got {got_body.get(field)!r}"
            )

    if "balance_after" in exp_body and exp_body["balance_after"] is not None:
        total += 1
        if json_equal(got_body.get("balance_after"), exp_body.get("balance_after")):
            passed += 1
        else:
            fails.append(
                f"[delivery {idx} seq={seq}] balance_after: expected {exp_body.get('balance_after')!r}, got {got_body.get('balance_after')!r}"
            )

    if "facts" in exp_body and exp_body["facts"]:
        exp_facts = exp_body["facts"]
        got_facts = got_body.get("facts", {})
        for k, v in exp_facts.items():
            total += 1
            if k in got_facts and json_equal(got_facts[k], v):
                passed += 1
            else:
                fails.append(
                    f"[delivery {idx} seq={seq}] facts[{k!r}]: expected {v!r}, got {got_facts.get(k, '<MISSING>')!r}"
                )

    return total, passed, fails


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("Night_Watch_Night_0.json")
    if not path.exists():
        print(f"File not found: {path}")
        return 1

    data = json.loads(path.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]
    eng = NightWatchEngine()

    # Honor waves order if present (e.g. waves: [{"kind": "ooo", "order": [4, 3]}])
    waves_meta = data.get("waves", [])
    ooo_orders = [w["order"] for w in waves_meta if isinstance(w, dict) and w.get("kind") == "ooo" and "order" in w]
    ooo_block_idx = 0

    results: dict[int, tuple[int, dict[str, Any]]] = {}
    i = 0
    n = len(deliveries)
    while i < n:
        wave = deliveries[i].get("wave", "seq")
        if wave == "seq":
            results[i] = eng.handle_event(deliveries[i]["event"])
            i += 1
        else:
            # Group consecutive deliveries of the same non-seq wave and block
            block_val = deliveries[i].get("block")
            j = i
            while j < n and deliveries[j].get("wave") == wave and deliveries[j].get("block") == block_val:
                j += 1
            indices = list(range(i, j))
            if wave == "ooo" and ooo_block_idx < len(ooo_orders):
                order_seqs = ooo_orders[ooo_block_idx]
                ooo_block_idx += 1
                seq_to_idx = {deliveries[k]["event"].get("seq"): k for k in indices}
                ordered = [seq_to_idx[s] for s in order_seqs if s in seq_to_idx]
                for k in indices:
                    if k not in ordered:
                        ordered.append(k)
                indices = ordered

            threads: list[threading.Thread] = []

            def run_one(k: int) -> None:
                results[k] = eng.handle_event(deliveries[k]["event"])

            for k in indices:
                t = threading.Thread(target=run_one, args=(k,))
                t.start()
                threads.append(t)
                time.sleep(0.02)
            for t in threads:
                t.join(timeout=10)
            i = j

    total_checks = 0
    passed_checks = 0
    failures: list[str] = []
    for idx, item in enumerate(deliveries):
        got_status, got_body = results[idx]
        t, p, f = _check_delivery(idx, item, got_status, got_body)
        total_checks += t
        passed_checks += p
        failures.extend(f)

    print(f"Night {data.get('night')}: {passed_checks}/{total_checks} checks passed across {len(deliveries)} deliveries.")
    if failures:
        print("Failures:")
        for f in failures[:30]:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
