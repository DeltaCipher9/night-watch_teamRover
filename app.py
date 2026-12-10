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


@app.get("/")
def home():
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Night Watch | Byte City Bank</title>
        <style>
            * { box-sizing: border-box; }
            body {
                margin: 0;
                min-height: 100vh;
                display: flex;
                align-items: center;
                justify-content: center;
                padding: 24px;
                background: #0b1220;
                color: #e8eef8;
                font-family: Arial, sans-serif;
            }
            .container {
                width: 100%;
                max-width: 760px;
                padding: 42px;
                border: 1px solid #26354d;
                border-radius: 18px;
                background: #121e30;
            }
            .tag {
                color: #55d6a2;
                font-size: 13px;
                letter-spacing: 2px;
                font-weight: bold;
            }
            h1 {
                font-size: 48px;
                margin: 18px 0 10px;
            }
            .subtitle {
                color: #aabbd1;
                font-size: 18px;
                line-height: 1.6;
            }
            .status {
                margin: 28px 0;
                padding: 16px;
                border-radius: 10px;
                background: #18372f;
                color: #70e5b4;
            }
            .endpoints {
                padding: 20px;
                border-radius: 10px;
                background: #0b1525;
                line-height: 2;
            }
            code { color: #71c9ff; }
            a {
                display: inline-block;
                margin: 22px 12px 0 0;
                padding: 12px 18px;
                border-radius: 8px;
                background: #2563eb;
                color: white;
                text-decoration: none;
            }
            a.secondary { background: #26354d; }
            footer {
                margin-top: 30px;
                color: #8294aa;
                font-size: 13px;
            }
            @media (max-width: 500px) {
                .container { padding: 25px; }
                h1 { font-size: 38px; }
            }
        </style>
    </head>
    <body>
        <main class="container">
            <div class="tag">BYTE CITY BANK · FRAUD PROTECTION</div>
            <h1>Night Watch</h1>
            <p class="subtitle">
                A real-time fraud rule engine designed to detect suspicious
                banking activity and make intelligent transaction decisions.
            </p>

            <div class="status">
                ● Server is online — Night Watch is running.
            </div>

            <h2>API Endpoints</h2>
            <div class="endpoints">
                <div><code>GET /health</code> — Server health check</div>
                <div><code>POST /decide</code> — Fraud event decision engine</div>
            </div>

            <a href="https://github.com/DeltaCipher9/night-watch_teamRover"
               target="_blank">View GitHub Repository</a>
            <a class="secondary" href="/health">Check Server Health</a>

            <footer>
                RUET CSE Fest 2K27 · Team Rover
            </footer>
        </main>
    </body>
    </html>
    """



if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
