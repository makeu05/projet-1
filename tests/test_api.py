import json
import time

from conftest import TOKENS

NODE = {"X-Node-Token": TOKENS["node"]}
INTERNAL = {"X-Internal-Token": TOKENS["internal"]}
READ = {"X-Read-Token": TOKENS["read"]}


def meta(seg="abc-000", **kw):
    m = {"segment_id": seg, "node_id": "edge-vm-01", "mode": "adaptive-hybrid",
         "payload_type": "FULL_EVENT", "resolution": "480p",
         "event_ts_ms": int(time.time() * 1000) - 2000, "analysis": "ok",
         "video_sent": True, "expect_media": True, "content_hash": "h1"}
    m.update(kw)
    return m


def post(api, m, headers=NODE, **files):
    return api.client.post("/api/segments", data={"metadata": json.dumps(m)}, files=files or None, headers=headers)


def item(api, seg):
    return api.mod.ddb_get_consistent(seg)


def mp4():
    return ("a.mp4", b"\x00" * 2000, "video/mp4")


def wav():
    return ("a.wav", b"RIFF" + b"\x00" * 100, "audio/wav")


def cloud_raw(seg="raw-000"):
    return meta(seg, mode="cloud-only", payload_type="CLOUD_RAW", resolution="raw",
                analysis="cloud-pending", expect_media=False)


def offload(seg="off-000"):
    return meta(seg, payload_type="OFFLOAD_AUDIO", offload_audio=True, analysis="cloud-audio-pending")


# --- Regressions : comportements qui doivent rester vrais ---------------------
def test_two_phase_full_event_completes(api):
    assert post(api, meta()).status_code == 200
    assert item(api, "abc-000")["status"] == "PROCESSING"
    r = api.client.post("/api/segments/abc-000/media", data={"content_hash": "h1"},
                        files={"video": mp4()}, headers=NODE)
    assert r.status_code == 200, r.text
    it = item(api, "abc-000")
    assert (it["status"], it["media_status"]) == ("COMPLETED", "COMPLETED")


def test_duplicate_and_conflict(api):
    post(api, meta())
    assert post(api, meta()).json()["status"] == "duplicate_ignored"
    assert post(api, meta(content_hash="other")).status_code == 409


def test_shed_completes_segment(api):
    post(api, meta())
    r = api.client.post("/api/segments/abc-000/shed", data={"content_hash": "h1"}, headers=NODE)
    assert r.status_code == 200
    it = item(api, "abc-000")
    assert (it["status"], it["media_status"], it["analysis"]) == ("COMPLETED", "SHED", "media_shed")


def test_cloud_raw_is_queued_then_completed(api):
    assert post(api, cloud_raw(), video=mp4()).json()["status"] == "queued_cloud"
    assert (api.queue / "raw-000.task.json").exists()
    api.client.post("/internal/cloud_result", json={"segment_id": "raw-000"}, headers=INTERNAL)
    assert item(api, "raw-000")["status"] == "COMPLETED"


def test_read_auth_and_media_key_validation(api):
    assert api.client.get("/api/segments").status_code == 401
    assert api.client.get("/api/segments", headers=READ).status_code == 200
    assert api.client.get("/api/media/videos/..%2F..%2Fx.mp4", headers=READ).status_code in (400, 404)
    assert api.client.delete("/api/segments", headers={"X-Admin-Token": "bad"}).status_code == 403


# --- Defauts ------------------------------------------------------------------
def test_lost_cloud_task_is_republished_on_edge_retry(api):
    """Crash entre l'ecriture DynamoDB et la tache : le rejeu Edge doit recreer la tache."""
    post(api, cloud_raw(), video=mp4())
    for f in api.queue.iterdir():
        f.unlink()
    assert post(api, cloud_raw(), video=mp4()).status_code == 200
    assert (api.queue / "raw-000.task.json").exists()


def test_cloud_result_is_idempotent(api):
    post(api, offload(), audio=wav())
    api.client.post("/api/segments/off-000/media", data={"content_hash": "h1"}, files={"video": mp4()}, headers=NODE)
    api.client.post("/internal/cloud_result", json={"segment_id": "off-000", "audio_only": True}, headers=INTERNAL)
    first = item(api, "off-000")["e2e_latency_ms"]
    time.sleep(0.05)
    r = api.client.post("/internal/cloud_result", json={"segment_id": "off-000", "audio_only": True}, headers=INTERNAL)
    assert r.json()["status"] == "duplicate_ignored"
    assert item(api, "off-000")["e2e_latency_ms"] == first


def test_result_arriving_during_media_upload_does_not_stick(api, monkeypatch):
    """Entrelacement resultat IA / upload media : le segment doit finir COMPLETED."""
    post(api, offload(), audio=wav())
    real = api.mod.s3.upload_file

    def upload_then_result(*a, **kw):
        real(*a, **kw)
        api.mod.submit_cloud_result(api.mod.CloudResultPayload(segment_id="off-000", audio_only=True),
                                    x_internal_token=TOKENS["internal"])

    monkeypatch.setattr(api.mod.s3, "upload_file", upload_then_result)
    api.client.post("/api/segments/off-000/media", data={"content_hash": "h1"}, files={"video": mp4()}, headers=NODE)
    assert item(api, "off-000")["status"] == "COMPLETED"


def test_offload_without_audio_is_not_stuck(api):
    post(api, meta("noa-000", payload_type="OFFLOAD_AUDIO", offload_audio=True,
                   analysis="cloud-audio-pending", video_sent=False, expect_media=False))
    assert item(api, "noa-000")["status"] == "COMPLETED"


def test_cloud_raw_without_video_is_refused(api):
    assert post(api, cloud_raw("nov-000")).status_code == 422


def test_batch_refuses_non_telemetry(api):
    r = api.client.post("/api/segments/batch", json={"items": [cloud_raw()]}, headers=NODE)
    assert r.status_code == 422


def test_batch_names_conflicting_items(api):
    tel = lambda s, h: meta(s, payload_type="TELEMETRY_ONLY", video_sent=False, expect_media=False, content_hash=h)
    api.client.post("/api/segments/batch", json={"items": [tel("t-0", "h1")]}, headers=NODE)
    r = api.client.post("/api/segments/batch", json={"items": [tel("t-0", "h2"), tel("t-1", "h1")]}, headers=NODE)
    assert r.json()["conflict_ids"] == ["t-0"]


def test_unauthenticated_upload_rejected_before_parsing(api):
    r = api.client.post("/api/segments", data={"metadata": "not-json"}, files={"video": mp4()})
    assert r.status_code == 401


def test_oversized_request_rejected_before_parsing(api):
    r = api.client.post("/api/segments", content=b"x", headers={**NODE, "Content-Length": str(10**10)})
    assert r.status_code == 413


def test_storage_error_does_not_leak_details(api, monkeypatch):
    from botocore.exceptions import ClientError

    def boom(**kw):
        raise ClientError({"Error": {"Code": "InternalError", "Message": "secret-arn-123"}}, "PutItem")

    monkeypatch.setattr(api.mod.table, "put_item", boom)
    r = post(api, meta())
    assert r.status_code == 500 and "secret-arn-123" not in r.text


def test_free_text_mode_refused(api):
    assert post(api, meta(mode="x" * 30)).status_code == 400


def test_admin_purge_removes_failed_task_folder(api):
    (api.queue / "failed").mkdir()
    (api.queue / "failed" / "x.task.json").write_text("{}")
    r = api.client.delete("/api/segments", headers={"X-Admin-Token": TOKENS["admin"]})
    assert r.status_code == 200 and not list(api.queue.iterdir())
