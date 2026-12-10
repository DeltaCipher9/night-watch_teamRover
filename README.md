## Live Deployment

**Public API:** https://night-watch-teamrover.onrender.com

**Health Check:** https://night-watch-teamrover.onrender.com/health

**GitHub Repository:** https://github.com/DeltaCipher9/night-watch_teamRover
# Night Watch — Byte City Bank Real-Time Fraud Rule Engine

Solution for **RUET CSE Fest 2K27 AI Hackathon (Preliminary: Night Watch)**.

## Architecture
- `app.py` — Flask HTTP service exposing `GET /health` and `POST /decide`.
- `engine.py` — Per-`session_id` isolated state machine with `threading.Condition` out-of-order `seq` sequencing, `gap_timeout_ms` skip handling, idempotency cache, strict 7-step money pipeline, Dhaka-hour `HOLD` capacity tracking, `ANALYST_VERDICT` hold resolution & confirmed-fraud payee tracking, and account freezes.
- `rule_parser.py` — Deterministic natural-language rule compiler implementing *Night Watch Rule Language* (§1.7 & §2), compiling English rule texts into condition ASTs and outcomes in sub-millisecond time.
- `features.py` — Exact implementations of all 8 built-in facts, all 49 `f.*` historical features, `event.*` dotted lookup, strict JSON type comparisons, and Unicode NFC + lower-case `contains_any` matching.
- `validation.py` — Strict schema validation (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) and strict JSON equality.
- `keywords.py` — Authoritative keyword, enum, and schema constants.

## Local Setup & Testing
```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python run_night0.py Night_Watch_Night_0.json
```

## Production Run
Run with a single worker and multiple threads so all concurrent requests share the in-memory session state:
```bash
gunicorn -w 1 --threads 128 --timeout 30 -b 0.0.0.0:$PORT app:app
```

## AI Coding Assistants Used
- Google Antigravity (Gemini) — used for architecture design, rule-compiler/engine implementation, and test generation.

# night-watch_teamRover
Byte City Night Watch fraud detection API

