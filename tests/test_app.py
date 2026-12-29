from unittest.mock import Mock, patch

import pytest
import requests

import app as receiver

PUNCH = "7\t2026-01-05 09:00:00\t0\t1\n7\t2026-01-05 18:00:00\t1\t1\n"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver, "DB_PATH", str(tmp_path / "queue.db"))
    receiver.init_db()
    return receiver.app.test_client()


def push(client, sn="DEV1"):
    return client.post(f"/iclock/cdata?SN={sn}&table=ATTLOG", data=PUNCH)


def reply(code, body=""):
    return Mock(status_code=code, text=body)


def test_punches_are_queued_once(client):
    assert push(client).data == b"OK"
    push(client)  # the device resends the same punches
    assert client.get("/status").json == {"pending": 2}


def test_punches_reach_frappe(client):
    push(client)
    with patch.object(receiver.requests, "post", return_value=reply(200)) as post:
        assert receiver.process_batch() == "ok"
    assert [c.kwargs["data"]["log_type"] for c in post.call_args_list] == ["IN", "OUT"]
    assert client.get("/status").json == {"done": 2}


def test_nothing_is_lost_while_frappe_is_down(client):
    push(client)
    with patch.object(receiver.requests, "post", side_effect=requests.ConnectionError("down")):
        assert receiver.process_batch() == "frappe_down"
    assert client.get("/status").json == {"pending": 2}


def test_bad_punch_is_rejected_and_duplicate_is_done(client):
    push(client)
    replies = [reply(417, "No Employee found"), reply(417, "This employee already has a log")]
    with patch.object(receiver.requests, "post", side_effect=replies):
        receiver.process_batch()
    assert client.get("/status").json == {"done": 1, "rejected": 1}


def test_failed_save_is_not_acknowledged(client, monkeypatch, tmp_path):
    monkeypatch.setattr(receiver, "DB_PATH", str(tmp_path / "missing" / "queue.db"))
    assert push(client).status_code == 500


def test_unknown_device_is_blocked(client, monkeypatch):
    monkeypatch.setattr(receiver, "ALLOWED_DEVICES", {"DEV1"})
    assert push(client, "OTHER").status_code == 403
    assert push(client, "DEV1").status_code == 200
