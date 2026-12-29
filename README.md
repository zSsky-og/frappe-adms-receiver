# Frappe ADMS Receiver

Connects a fingerprint or face attendance machine to **Frappe HR**. Staff scan in, and the check-in appears in Frappe without anyone exporting files.

It works with devices that push data using the ADMS protocol, which is common on ZKTeco-style machines. It was developed against a SenseFace device.

```mermaid
flowchart LR
  D[Attendance device] -->|ADMS push| R[Receiver]
  R --> Q[(SQLite queue)]
  Q -->|REST API| F[(Frappe HR<br/>Employee Checkin)]
```

## Why there is a queue

Attendance affects pay, so a punch should never disappear.

- **Frappe is down:** punches wait in the queue and are sent when it comes back.
- **The device resends a punch:** duplicates are ignored.
- **The queue cannot save a punch:** the receiver returns an error instead of "OK", so the device keeps it and tries again.
- **Frappe refuses a punch**, for example because the employee is unknown: it is marked `rejected` with the reason saved.

## Setup

1. In Frappe, create an API key and secret for a user who can add Employee Checkins.
2. On each Employee, set **Attendance Device ID** to their user ID on the device.
3. Install and run:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in your values
set -a; source .env; set +a
python app.py
```

4. On the device, open the cloud or ADMS server settings and enter this computer's IP address and port `8081`.

## Settings

| Variable | Default | Purpose |
|---|---|---|
| `FRAPPE_BASE` | `http://localhost:8000` | Your Frappe site address |
| `FRAPPE_API_KEY` / `FRAPPE_API_SECRET` | required | API login |
| `QUEUE_DB` | `queue.db` | Where the queue is stored |
| `PORT` | `8081` | Port the device connects to |
| `ALLOWED_DEVICES` | any | Comma-separated device serial numbers to accept |

`GET /status` returns how many punches are pending, done and rejected.

## Security

ADMS devices do not log in, and the traffic is plain HTTP. Run this on your local network only, not on the open internet, and set `ALLOWED_DEVICES`. A serial number is only a basic filter, because it can be copied.

## Tests

```bash
pip install pytest
pytest
```

Built with Python, Flask and SQLite by [zSsky-og](https://github.com/zSsky-og).
