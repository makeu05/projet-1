import json
import time
from pathlib import Path

import pytest
import requests

from conftest import load_module, TOKENS


class Resp:
    def __init__(self, code, body=None):
        self.status_code, self._body = code, body or {"status": "stored"}
        self.ok = code < 400

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


def add(s, seg="s-000", ptype="FULL_EVENT", video=True, **payload_kw):
    v = ""
    if video:
        p = s.PROCESSED / f"{seg}.mp4"
        p.write_bytes(b"\x01" * 60000)
        v = str(p)
    payload = {"segment_id": seg, "payload_type": ptype, "event_ts_ms": int(time.time() * 1000),
               "resolution": "360p", "analysis": "ok", "video_sent": video, "expect_media": video, **payload_kw}
    s.enqueue_segment(seg, payload, v, "", "", 100000)


def row(s, seg="s-000"):
    cur = s.conn.execute("SELECT * FROM queue WHERE segment_id=?", (seg,))
    return dict(zip([c[0] for c in cur.description], cur.fetchone()))


def due(s):
    s.conn.execute("UPDATE queue SET next_retry_ts=0")
    s.conn.commit()


def server(s, monkeypatch, fn):
    monkeypatch.setattr(s.requests, "post", lambda url, **kw: fn(url, kw))


def test_nominal_meta_then_media(sender, monkeypatch):
    add(sender)
    server(sender, monkeypatch, lambda u, k: Resp(200))
    sender.flush_voie1_events()
    sender.flush_voie2_media()
    assert (row(sender)["meta_status"], row(sender)["media_status"]) == ("SENT", "SENT")


def test_long_server_outage_never_drops_data(sender, monkeypatch):
    """API en 503 pendant plus de MAX_ATTEMPTS essais : rien ne doit etre abandonne."""
    add(sender)
    server(sender, monkeypatch, lambda u, k: Resp(503))
    for _ in range(sender.MAX_ATTEMPTS + 5):
        due(sender)
        sender.flush_voie1_events()
    assert row(sender)["meta_status"] == "PENDING"
    server(sender, monkeypatch, lambda u, k: Resp(200) if u.endswith("segments") else Resp(503))
    due(sender)
    sender.flush_voie1_events()
    server(sender, monkeypatch, lambda u, k: Resp(503))
    for _ in range(sender.MAX_ATTEMPTS + 5):
        due(sender)
        sender.flush_voie2_media()
    r = row(sender)
    assert r["media_status"] == "PENDING" and Path(r["video_path"]).exists()


@pytest.mark.parametrize("code", [401, 403, 429])
def test_auth_or_rate_errors_are_retried_not_rejected(sender, monkeypatch, code):
    add(sender)
    server(sender, monkeypatch, lambda u, k: Resp(code))
    due(sender)
    sender.flush_voie1_events()
    assert row(sender)["meta_status"] == "PENDING"


def test_shed_after_lost_ack_still_notifies_cloud(sender, monkeypatch):
    """Cloud a recu la Voie 1 mais l'accuse est perdu, puis le clip est delesté."""
    add(sender)
    calls = []

    def lost_ack(u, k):
        raise requests.ConnectionError("ack perdu")

    server(sender, monkeypatch, lost_ack)
    sender.flush_voie1_events()
    sender.MAX_BUFFER_MB = 0.0
    sender.enforce_disk_budget()
    server(sender, monkeypatch, lambda u, k: (calls.append(u), Resp(200))[1])
    due(sender)
    sender.flush_shed_notifications()      # trop tot : la Voie 1 n'est pas acquittee
    assert not any(u.endswith("/shed") for u in calls)
    sender.flush_voie1_events()
    due(sender)
    sender.flush_shed_notifications()
    assert any(u.endswith("/s-000/shed") for u in calls)


def test_crash_between_file_move_and_insert_keeps_media(sender):
    src = sender.PROCESSED / "c-000.mp4"
    src.write_bytes(b"x" * 10)
    sender.persist_to_disk(str(src), "c-000.mp4")          # deplace, puis "crash"
    sender.enqueue_segment("c-000", {"segment_id": "c-000", "payload_type": "FULL_EVENT", "event_ts_ms": 1},
                           str(src), "", "", 10)
    assert row(sender, "c-000")["media_status"] == "PENDING"


def test_batch_conflict_is_not_marked_sent(sender, monkeypatch):
    add(sender, "t-0", "TELEMETRY_ONLY", video=False)
    add(sender, "t-1", "TELEMETRY_ONLY", video=False)
    sender.BATCH_MAX_WAIT_S = 0
    server(sender, monkeypatch, lambda u, k: Resp(200, {"status": "batch_ok", "conflict_ids": ["t-0"]}))
    sender.flush_telemetry_batch()
    assert (row(sender, "t-0")["meta_status"], row(sender, "t-1")["meta_status"]) == ("CONFLICT", "SENT")


def test_cloud_lost_metadata_is_resent(sender, monkeypatch):
    add(sender)
    server(sender, monkeypatch, lambda u, k: Resp(200))
    sender.flush_voie1_events()
    server(sender, monkeypatch, lambda u, k: Resp(404))
    sender.flush_voie2_media()
    r = row(sender)
    assert (r["meta_status"], r["media_status"]) == ("PENDING", "PENDING")


def test_backed_off_metadata_does_not_block_other_media(sender, monkeypatch):
    add(sender, "ok-0")
    add(sender, "slow-0")
    sender.conn.execute("UPDATE queue SET meta_status='SENT' WHERE segment_id='ok-0'")
    sender.conn.execute("UPDATE queue SET next_retry_ts=? WHERE segment_id='slow-0'", (time.time() + 999,))
    server(sender, monkeypatch, lambda u, k: Resp(200))
    sender.flush_voie2_media()
    assert row(sender, "ok-0")["media_status"] == "SENT"


def test_long_source_name_is_truncated(sender):
    (sender.PROCESSED / "n-000.mp4").write_bytes(b"x")
    (sender.PROCESSED / "n-000.ready.json").write_text(json.dumps({
        "segment_id": "n-000", "source_name": "v" * 200 + ".mp4", "resolution": "raw",
        "event_ts_ms": 1, "video_path": str(sender.PROCESSED / "n-000.mp4")}))
    sender.ingest_ready_files()
    assert len(json.loads(row(sender, "n-000")["payload_json"])["source_name"]) <= 128


def test_one_loop_iteration_counts_once_for_hysteresis(tmp_path, monkeypatch):
    """L'hysteresis 480p -> 360p exige deux iterations degradees, pas deux appels dans une seule."""
    monkeypatch.setenv("EDGE_NODE_TOKEN", TOKENS["node"])
    monkeypatch.setenv("CLOUD_API_URL", "http://cloud.test/api/segments")
    monkeypatch.setenv("PIPELINE_MODE", "adaptive-hybrid")
    s = load_module("edge/buffer-sender/sender.py", tmp_path, "vidp_sender_loop")
    for i in range(3):
        add(s, f"q-{i}")
    s.conn.execute("UPDATE queue SET next_retry_ts=?", (time.time() + 999,))
    src = (Path(s.__file__)).read_text()
    body = src[src.index("\nwhile True:"):] if "\nwhile True:" in src else None

    class Stop(Exception):
        pass

    def stop(_):
        raise Stop

    monkeypatch.setattr(s.time, "sleep", stop)
    with pytest.raises(Stop):
        if "def main_loop" in src:
            s.main_loop()
        else:
            exec(body, s.__dict__)
    assert not s.POLICY_FILE.exists() or s.POLICY_FILE.read_text() != "360"
    s.conn.close()
