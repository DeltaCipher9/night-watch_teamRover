"""Flask HTTP entrypoint for Night Watch."""

from __future__ import annotations

import json
import os
from flask import Flask, jsonify, request

from engine import NightWatchEngine

app = Flask(__name__)
app.json.sort_keys = False

engine = NightWatchEngine()


@app.get("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.post("/decide")
def decide():
    raw = request.get_data(cache=False, as_text=True)
    if not raw:
        return jsonify({"error": "MALFORMED_JSON"}), 400
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return jsonify({"error": "MALFORMED_JSON"}), 400

    if not isinstance(payload, dict):
        return jsonify({"error": "MALFORMED_JSON"}), 400

    status, body = engine.handle_event(payload)
    return jsonify(body), status


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
