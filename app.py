"""Receives attendance punches from ZKTeco-style ADMS devices and sends them to Frappe HR."""
import os
import sqlite3
import threading
import time
from contextlib import closing

import requests
from flask import Flask, Response, jsonify, request

app = Flask(__name__)

FRAPPE_BASE = os.environ.get("FRAPPE_BASE", "http://localhost:8000").rstrip("/")
API_KEY = os.environ.get("FRAPPE_API_KEY", "")
API_SECRET = os.environ.get("FRAPPE_API_SECRET", "")
DB_PATH = os.environ.get("QUEUE_DB", "queue.db")
PORT = int(os.environ.get("PORT", "8081"))
# Comma-separated serial numbers. Empty means any device may push.
ALLOWED_DEVICES = {s.strip() for s in os.environ.get("ALLOWED_DEVICES", "").split(",") if s.strip()}

CHECKIN_URL = (
    f"{FRAPPE_BASE}/api/method/hrms.hr.doctype.employee_checkin."
    "employee_checkin.add_log_based_on_employee_field"
)
# Errors that mean "Frappe is not ready" or "the config is wrong": keep the punch and retry.
RETRY_STATUS = {401, 403, 404, 408, 429}


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with closing(db()) as conn, conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS punches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sn TEXT NOT NULL,
                user_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                log_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(sn, user_id, ts)
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_status ON punches(status, ts)")


def parse_attlog(raw, sn):
    """Turn a tab-separated ATTLOG body into (sn, user_id, timestamp, log_type) rows."""
    rows = []
    for line in raw.splitlines():
        parts = line.strip().split("\t")
        if len(parts) < 2:
            continue
        # 0 = check-in, anything else = check-out (varies by device config)
        log_type = "IN" if len(parts) < 3 or parts[2].strip() == "0" else "OUT"
        rows.append((sn, parts[0].strip(), parts[1].strip(), log_type))
    return rows


def classify(resp):
    """Return (state, error), where state is done, retry or rejected."""
    if resp.status_code == 200:
        return "done", None
    text = resp.text[:500]
    if "already has a log" in text.lower():
        return "done", "duplicate in Frappe"
    err = f"{resp.status_code} {text}"
    if resp.status_code >= 500 or resp.status_code in RETRY_STATUS:
        return "retry", err
    return "rejected", err


def process_batch():
    """Send up to 50 pending punches. Return "idle", "ok" or "frappe_down"."""
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT id, sn, user_id, ts, log_type FROM punches "
            "WHERE status='pending' ORDER BY ts, id LIMIT 50"
        ).fetchall()
    if not rows:
        return "idle"

    for pid, sn, user_id, ts, log_type in rows:
        try:
            resp = requests.post(
                CHECKIN_URL,
                headers={"Authorization": f"token {API_KEY}:{API_SECRET}"},
                data={
                    "employee_field_value": user_id,
                    "timestamp": ts,
                    "device_id": sn,
                    "log_type": log_type,
                },
                timeout=10,
            )
            state, err = classify(resp)
        except requests.RequestException as e:
            state, err = "retry", str(e)

        new_status = "pending" if state == "retry" else state
        with closing(db()) as conn, conn:
            conn.execute(
                "UPDATE punches SET status=?, attempts=attempts+1, last_error=? WHERE id=?",
                (new_status, err, pid),
            )
        print(f"punch {pid} -> {new_status} {err or ''}", flush=True)
        if state == "retry":
            return "frappe_down"  # don't hammer a down server row by row
    return "ok"


def worker():
    while True:
        try:
            time.sleep({"idle": 5, "ok": 0, "frappe_down": 20}[process_batch()])
        except Exception as e:  # keep the worker alive no matter what
            print(f"worker error: {e}", flush=True)
            time.sleep(10)


def text(body, status=200):
    return Response(body, status=status, mimetype="text/plain")


@app.before_request
def check_device():
    if request.path.startswith("/iclock/") and ALLOWED_DEVICES:
        if request.args.get("SN") not in ALLOWED_DEVICES:
            return text("UNKNOWN DEVICE", 403)


@app.get("/iclock/cdata")
def handshake():
    return text(
        f"GET OPTION FROM: {request.args.get('SN')}\n"
        "Stamp=9999\nOpStamp=9999\nErrorDelay=60\nDelay=30\n"
        "TransFlag=1111000000\nRealtime=1\nEncrypt=0\n"
    )


@app.post("/iclock/cdata")
def receive_punches():
    sn = request.args.get("SN", "")
    if request.args.get("table") == "ATTLOG":
        raw = request.get_data(as_text=True)
        rows = parse_attlog(raw, sn)
        if raw.strip() and not rows:
            print("WARNING: ATTLOG body had no parseable rows", flush=True)
        try:
            with closing(db()) as conn, conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO punches (sn, user_id, ts, log_type) VALUES (?, ?, ?, ?)",
                    rows,
                )
        except sqlite3.Error as e:
            # Not saved, so do NOT acknowledge: the device keeps the punch and resends it.
            print(f"queue write failed: {e}", flush=True)
            return text("ERROR", 500)
    return text("OK")


@app.get("/iclock/getrequest")
def getrequest():
    return text("OK")


@app.post("/iclock/devicecmd")
def devicecmd():
    return text("OK")


@app.get("/status")
def status():
    with closing(db()) as conn:
        return jsonify(dict(conn.execute("SELECT status, COUNT(*) FROM punches GROUP BY status")))


if __name__ == "__main__":
    if not (API_KEY and API_SECRET):
        raise SystemExit("Set FRAPPE_API_KEY and FRAPPE_API_SECRET first. See .env.example.")
    init_db()
    threading.Thread(target=worker, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
