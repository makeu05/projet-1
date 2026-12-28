import hashlib
import json
import os
import random
import shutil
import sqlite3
import time
from pathlib import Path

import requests
from prometheus_client import Counter, Gauge, start_http_server

PROCESSED = Path("/data/processed")
DB_PATH = Path("/data/buffer/buffer.db")
CLIPS_DIR = Path("/data/buffer/clips")
POLICY_FILE = Path("/data/policy/target_height")
MOTION_FILE = Path("/data/policy/motion_thres")
WAN_STATE_FILE = Path("/data/policy/wan_state.json")
DECISION_LOG = Path("/data/policy/policy_decisions.jsonl")

CLOUD_API_URL = os.getenv("CLOUD_API_URL", "http://192.168.122.1:8082/api/segments")
CLOUD_CA_CERT = os.getenv("CLOUD_CA_CERT", "")
TLS_VERIFY = CLOUD_CA_CERT if CLOUD_CA_CERT else True
BASE_API_URL = CLOUD_API_URL.rsplit("/api/segments", 1)[0]
BATCH_API_URL = f"{BASE_API_URL}/api/segments/batch"

EDGE_NODE_TOKEN = os.getenv("EDGE_NODE_TOKEN", "")
if not EDGE_NODE_TOKEN:
    raise RuntimeError("EDGE_NODE_TOKEN manquant dans environnement")
NODE_ID = os.getenv("NODE_ID", "edge-vm-01")
MODE = os.getenv("PIPELINE_MODE", "adaptive-hybrid")
PACE_DELAY_S = float(os.getenv("PACE_DELAY_S", "0.3"))
SELECTIVE_TRANSFER = os.getenv("SELECTIVE_TRANSFER", "true").lower() == "true"
BATCH_MAX_SIZE = int(os.getenv("BATCH_MAX_SIZE", "5"))
BATCH_MAX_WAIT_S = float(os.getenv("BATCH_MAX_WAIT_S", "4.0"))
MAX_BUFFER_MB = float(os.getenv("MAX_BUFFER_MB", "500.0"))
MAX_ATTEMPTS = int(os.getenv("MAX_ATTEMPTS", "20"))
ANALYSIS_TIMEOUT_S = float(os.getenv("ANALYSIS_TIMEOUT_S", "45.0"))
CONF_THRES = float(os.getenv("CONF_THRES", "0.50"))

LOW_MBPS, HIGH_MBPS = 6.0, 9.0
# Reponses passageres : on reessaie sans jamais abandonner (jeton a corriger,
# limitation de debit, panne S3/DynamoDB cote Cloud...).
TRANSIENT_HTTP = {401, 403, 408, 425, 429}
MAX_SOURCE_NAME = 128  # limite de validation de l'API Cloud

for p in (DB_PATH.parent, CLIPS_DIR, PROCESSED, POLICY_FILE.parent):
    p.mkdir(parents=True, exist_ok=True)

BACKLOG_GAUGE = Gauge("vidp_edge_buffer_backlog", "Segments ayant meta ou media en attente")
META_BACKLOG_GAUGE = Gauge("vidp_edge_meta_backlog", "Segments en attente Voie 1 (JSON+thumb)")
MEDIA_BACKLOG_GAUGE = Gauge("vidp_edge_media_backlog", "Segments en attente Voie 2 (MP4)")
WAN_UP_GAUGE = Gauge("vidp_edge_wan_up", "1 si le Cloud est joignable, 0 sinon")
TARGET_RES_GAUGE = Gauge("vidp_edge_target_height", "Resolution cible active (360 ou 480)")
SENT_COUNTER = Counter("vidp_edge_sent_total", "Metadonnees Voie 1 envoyees")
MEDIA_SENT_COUNTER = Counter("vidp_edge_media_sent_total", "Clips MP4 Voie 2 envoyes")
BATCH_COUNTER = Counter("vidp_edge_batches_sent_total", "Micro-batches TELEMETRY_ONLY envoyes")
OFFLOAD_COUNTER = Counter("vidp_edge_offload_audio_total", "Segments avec audio deporte vers Cloud")
SHED_COUNTER = Counter("vidp_edge_shed_total", "Clips abandonnes par protection disque")
DISK_GAUGE = Gauge("vidp_edge_buffer_disk_bytes", "Occupation disque du buffer Edge")
REJECTED_COUNTER = Counter("vidp_edge_rejected_total", "Segments rejetes (4xx/409/MAX_ATTEMPTS)")
ERR_COUNTER = Counter("vidp_edge_send_errors_total", "Echecs reseau WAN")
BYTES_COUNTER = Counter("vidp_edge_bytes_sent_total", "Octets applicatifs envoyes")
BYTES_SAVED_COUNTER = Counter("vidp_edge_wan_bytes_saved_total", "Octets applicatifs evites")
SWITCHES_COUNTER = Counter("vidp_edge_policy_switches_total", "Changements de resolution", ["to"])

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.execute("PRAGMA journal_mode=WAL;")
conn.execute("PRAGMA synchronous=FULL;")
conn.execute(
    """CREATE TABLE IF NOT EXISTS queue (
        segment_id TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        payload_type TEXT NOT NULL DEFAULT 'FULL_EVENT',
        video_path TEXT DEFAULT '',
        thumb_path TEXT DEFAULT '',
        wav_path TEXT DEFAULT '',
        raw_bytes INTEGER DEFAULT 0,
        meta_status TEXT NOT NULL DEFAULT 'PENDING',
        media_status TEXT NOT NULL DEFAULT 'NONE',
        attempts INTEGER DEFAULT 0,
        next_retry_ts REAL DEFAULT 0,
        event_ts_ms INTEGER DEFAULT 0,
        created_at INTEGER NOT NULL
    )"""
)
for ddl in (
    "ALTER TABLE queue ADD COLUMN payload_type TEXT NOT NULL DEFAULT 'FULL_EVENT'",
    "ALTER TABLE queue ADD COLUMN thumb_path TEXT DEFAULT ''",
    "ALTER TABLE queue ADD COLUMN wav_path TEXT DEFAULT ''",
    "ALTER TABLE queue ADD COLUMN raw_bytes INTEGER DEFAULT 0",
    "ALTER TABLE queue ADD COLUMN meta_status TEXT NOT NULL DEFAULT 'PENDING'",
    "ALTER TABLE queue ADD COLUMN media_status TEXT NOT NULL DEFAULT 'NONE'",
    "ALTER TABLE queue ADD COLUMN attempts INTEGER DEFAULT 0",
    "ALTER TABLE queue ADD COLUMN next_retry_ts REAL DEFAULT 0",
    "ALTER TABLE queue ADD COLUMN event_ts_ms INTEGER DEFAULT 0",
    "ALTER TABLE queue ADD COLUMN shed_notify_status TEXT NOT NULL DEFAULT 'NONE'",
):
    try:
        conn.execute(ddl)
    except sqlite3.OperationalError:
        pass
conn.commit()

last_upload_mbps = 0.0
bw_measured = False
wan_is_up = 1
low_streak = 0
last_switch = 0.0
_cpu_prev = None


def is_transient(code: int) -> bool:
    return code >= 500 or code in TRANSIENT_HTTP


def is_permanent_reject(code: int) -> bool:
    return 400 <= code < 500 and code not in TRANSIENT_HTTP


def defer(seg_id: str, attempts: int):
    """Repousse un envoi (backoff plafonne) sans jamais le marquer FAILED."""
    delay = backoff_delay(min(attempts + 1, 6))
    conn.execute("UPDATE queue SET attempts=attempts+1, next_retry_ts=? WHERE segment_id=?",
                 (time.time() + delay, seg_id))
    conn.commit()


def backoff_delay(n: int) -> float:
    return min(60.0, float(2 ** min(n, 6))) * random.uniform(0.5, 1.5)


def atomic_write_text(dest: Path, text: str):
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, dest)


def read_cpu_pct() -> float:
    global _cpu_prev
    try:
        parts = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        vals = [int(x) for x in parts[:8]]
        curr = (sum(vals), vals[3] + vals[4])
        if _cpu_prev is None:
            _cpu_prev = curr
            return 0.0
        dt = max(1, curr[0] - _cpu_prev[0])
        di = curr[1] - _cpu_prev[1]
        _cpu_prev = curr
        return round((1.0 - di / dt) * 100.0, 1)
    except Exception:
        return 0.0


def persist_to_disk(src_path: str, dest_name: str) -> str:
    if not src_path:
        return ""
    dest = CLIPS_DIR / dest_name
    if not Path(src_path).exists():
        return str(dest) if dest.exists() else ""
    if str(Path(src_path)) == str(dest):
        return str(dest)
    tmp = CLIPS_DIR / (dest_name + ".tmp")
    shutil.copy2(src_path, tmp)
    os.replace(tmp, dest)
    Path(src_path).unlink(missing_ok=True)
    return str(dest)


def update_governor(total_backlog: int):
    global low_streak, last_switch
    atomic_write_text(WAN_STATE_FILE, json.dumps({
        "ts": time.time(),
        "wan_up": wan_is_up,
        "bw_measured": bw_measured,
        "wan_bw_mbps": round(last_upload_mbps, 2),
        "backlog": total_backlog,
    }))

    motion_val = "3.5" if (total_backlog >= 3 or read_cpu_pct() >= 80.0) else "2.0"
    atomic_write_text(MOTION_FILE, motion_val)

    if MODE != "adaptive-hybrid":
        return

    degraded = total_backlog >= 3 or wan_is_up == 0 or (bw_measured and last_upload_mbps < LOW_MBPS)
    healthy = total_backlog == 0 and wan_is_up == 1 and bw_measured and last_upload_mbps > HIGH_MBPS
    low_streak = (low_streak + 1) if degraded else 0

    current = POLICY_FILE.read_text().strip() if POLICY_FILE.exists() else "480"
    now = time.time()
    if current == "480" and low_streak >= 2:
        target = "360"
    elif current == "360" and healthy and (now - last_switch) > 30:
        target = "480"
    else:
        return

    atomic_write_text(POLICY_FILE, target)
    last_switch = now
    TARGET_RES_GAUGE.set(int(target))
    SWITCHES_COUNTER.labels(to=target).inc()
    with open(DECISION_LOG, "a") as df:
        df.write(json.dumps({
            "ts": now, "from": current, "to": target,
            "backlog": total_backlog, "wan_up": wan_is_up, "mbps": round(last_upload_mbps, 2),
        }) + "\n")


def compute_content_hash(payload: dict) -> str:
    canonical = {
        "resolution": payload.get("resolution"),
        "language": payload.get("language"),
        "has_speech": payload.get("has_speech"),
        "animals_detected": payload.get("animals_detected"),
        "payload_type": payload.get("payload_type"),
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()[:16]


def enqueue_segment(seg_id: str, payload: dict, video_path: str, thumb_path: str, wav_path: str, raw_bytes: int):
    # Verification SQLite AVANT copie disque pour eviter tout fichier orphelin en rejeu
    exists = conn.execute("SELECT 1 FROM queue WHERE segment_id=?", (seg_id,)).fetchone()
    if exists:
        for p in (video_path, thumb_path, wav_path):
            if p:
                Path(p).unlink(missing_ok=True)
        print(f"[sender] Segment deja en file locale (ignore sans fuite) : {seg_id}", flush=True)
        return

    ptype = payload["payload_type"]
    p_video = persist_to_disk(video_path, f"{seg_id}.mp4") if video_path else ""
    p_thumb = persist_to_disk(thumb_path, f"{seg_id}.thumb.jpg") if thumb_path else ""
    p_wav = persist_to_disk(wav_path, f"{seg_id}.wav") if wav_path else ""

    media_st = "PENDING" if (p_video and ptype != "CLOUD_RAW") else "NONE"
    payload["content_hash"] = compute_content_hash(payload)

    cur = conn.execute(
        "INSERT OR IGNORE INTO queue(segment_id, payload_json, payload_type, video_path, thumb_path, wav_path, raw_bytes, meta_status, media_status, attempts, next_retry_ts, event_ts_ms, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, 0, 0, ?, ?)",
        (seg_id, json.dumps(payload), ptype, p_video, p_thumb, p_wav, raw_bytes, media_st, int(payload["event_ts_ms"]), int(time.time())),
    )
    conn.commit()
    if cur.rowcount == 0:
        for p in (p_video, p_thumb, p_wav):
            if p:
                Path(p).unlink(missing_ok=True)


def buffer_disk_bytes() -> int:
    total = sum(f.stat().st_size for f in CLIPS_DIR.rglob("*") if f.is_file())
    for dbf in (DB_PATH, DB_PATH.with_name("buffer.db-wal"), DB_PATH.with_name("buffer.db-shm")):
        if dbf.exists():
            total += dbf.stat().st_size
    return total


def enforce_disk_budget():
    limit_b = MAX_BUFFER_MB * 1024 * 1024
    total_b = buffer_disk_bytes()
    if total_b <= limit_b:
        return
    rows = conn.execute(
        "SELECT segment_id, video_path, payload_json, meta_status FROM queue WHERE media_status='PENDING' ORDER BY created_at ASC"
    ).fetchall()
    for seg_id, vpath, pjson, meta_st in rows:
        if total_b <= limit_b:
            break
        sz = Path(vpath).stat().st_size if (vpath and Path(vpath).exists()) else 0
        new_pjson = pjson
        if meta_st == "PENDING":
            obj = json.loads(pjson)
            obj["video_sent"] = False
            obj["expect_media"] = False
            if obj.get("analysis") == "ok":
                obj["analysis"] = "media_shed"
            new_pjson = json.dumps(obj)
        # Outbox : toujours notifier. Si l'accuse de la Voie 1 a ete perdu, le Cloud
        # peut deja attendre ce clip ; l'endpoint /shed est idempotent.
        shed_notify = "PENDING"
        conn.execute(
            "UPDATE queue SET media_status='SHED', shed_notify_status=?, video_path='', payload_json=?, next_retry_ts=0 WHERE segment_id=?",
            (shed_notify, new_pjson, seg_id),
        )
        conn.commit()
        if vpath and Path(vpath).exists():
            Path(vpath).unlink(missing_ok=True)
            total_b -= sz
        SHED_COUNTER.inc()
        print(f"[sender] Disque plein : delestage clip {seg_id} (SHED, metadonnees conservees)", flush=True)


def ingest_ready_files():
    for ready in sorted(PROCESSED.glob("*.ready.json")):
        m = json.loads(ready.read_text())
        seg_id = m["segment_id"]
        payload = {
            "segment_id": seg_id,
            "source_name": m.get("source_name", "")[-MAX_SOURCE_NAME:],
            "node_id": NODE_ID,
            "mode": MODE,
            "payload_type": "CLOUD_RAW",
            "resolution": m["resolution"],
            "event_ts_ms": m["event_ts_ms"],
            "edge_done_ts_ms": int(time.time() * 1000),
            "analysis": "cloud-pending" if MODE == "cloud-only" else "skipped",
            "model_versions": {"whisper": "tiny-int8", "yolo": "yolov8n-onnx", "conf_thres": CONF_THRES},
            "language": "",
            "has_speech": False,
            "subtitles_vtt": "",
            "animals_detected": [],
            "has_relevant_event": True,
            "video_sent": True,
            "expect_media": False,
        }
        enqueue_segment(seg_id, payload, m["video_path"], "", "", m.get("raw_bytes", 0))
        ready.unlink(missing_ok=True)

    for split_f in sorted(PROCESSED.glob("*.split.json")):
        m = json.loads(split_f.read_text())
        seg_id = m["segment_id"]
        lang_f = PROCESSED / f"{seg_id}.lang.json"
        anim_f = PROCESSED / f"{seg_id}.anim.json"

        complete = lang_f.exists() and anim_f.exists()
        age = time.time() - split_f.stat().st_mtime
        if not complete and age < ANALYSIS_TIMEOUT_S:
            continue

        lang_res = json.loads(lang_f.read_text()) if lang_f.exists() else {}
        anim_res = json.loads(anim_f.read_text()) if anim_f.exists() else {}

        animals = anim_res.get("animals_detected", [])
        has_speech = bool(lang_res.get("has_speech", False))
        offload_audio = bool(lang_res.get("offload_audio", False))
        is_relevant = (len(animals) >= 1) or has_speech

        if offload_audio:
            ptype = "OFFLOAD_AUDIO"
            analysis = "cloud-audio-pending"
            keep_media = True
            OFFLOAD_COUNTER.inc()
        elif not complete:
            ptype = "FULL_EVENT"
            analysis = "timeout"
            keep_media = True
        elif not is_relevant and SELECTIVE_TRANSFER:
            ptype = "TELEMETRY_ONLY"
            analysis = "ok"
            keep_media = False
        else:
            ptype = "FULL_EVENT"
            analysis = "ok"
            keep_media = True

        payload = {
            "segment_id": seg_id,
            "source_name": m.get("source_name", "")[-MAX_SOURCE_NAME:],
            "node_id": NODE_ID,
            "mode": MODE,
            "payload_type": ptype,
            "offload_audio": offload_audio,
            "resolution": m["resolution"],
            "event_ts_ms": m["event_ts_ms"],
            "edge_done_ts_ms": int(time.time() * 1000),
            "analysis": analysis,
            "model_versions": {"whisper": "tiny-int8", "yolo": "yolov8n-onnx", "conf_thres": CONF_THRES},
            "language": lang_res.get("language", ""),
            "has_speech": has_speech,
            "subtitles_vtt": lang_res.get("subtitles_vtt", ""),
            "animals_detected": animals,
            "has_relevant_event": is_relevant or offload_audio,
            "video_sent": keep_media,
            "expect_media": keep_media,
        }

        vpath = m["video_path"] if keep_media else ""
        tpath = m.get("thumb_path", "") if keep_media else ""
        wpath = m.get("wav_path", "") if offload_audio else ""

        if not keep_media and Path(m["video_path"]).exists():
            Path(m["video_path"]).unlink(missing_ok=True)
        if not keep_media and m.get("thumb_path"):
            Path(m["thumb_path"]).unlink(missing_ok=True)
        if not offload_audio and m.get("wav_path"):
            Path(m["wav_path"]).unlink(missing_ok=True)

        enqueue_segment(seg_id, payload, vpath, tpath, wpath, m.get("raw_bytes", 0))

        if m.get("frames_dir"):
            shutil.rmtree(m["frames_dir"], ignore_errors=True)
        lang_f.unlink(missing_ok=True)
        anim_f.unlink(missing_ok=True)
        split_f.unlink(missing_ok=True)


def update_gauges(run_governor: bool = True):
    m_cnt = conn.execute("SELECT COUNT(*) FROM queue WHERE meta_status='PENDING'").fetchone()[0]
    v_cnt = conn.execute("SELECT COUNT(*) FROM queue WHERE media_status='PENDING'").fetchone()[0]
    tot = m_cnt + v_cnt
    META_BACKLOG_GAUGE.set(m_cnt)
    MEDIA_BACKLOG_GAUGE.set(v_cnt)
    BACKLOG_GAUGE.set(tot)
    DISK_GAUGE.set(buffer_disk_bytes())
    if run_governor:
        update_governor(tot)
    return m_cnt, v_cnt


def mark_meta_retry_or_fail(seg_id: str, attempts: int):
    if attempts + 1 >= MAX_ATTEMPTS:
        conn.execute("UPDATE queue SET meta_status='FAILED', attempts=attempts+1 WHERE segment_id=?", (seg_id,))
        REJECTED_COUNTER.inc()
    else:
        delay = backoff_delay(attempts + 1)
        conn.execute("UPDATE queue SET attempts=attempts+1, next_retry_ts=? WHERE segment_id=?", (time.time() + delay, seg_id))
    conn.commit()


def mark_media_retry_or_fail(seg_id: str, attempts: int, video_path: str):
    if attempts + 1 >= MAX_ATTEMPTS:
        conn.execute("UPDATE queue SET media_status='FAILED', attempts=attempts+1 WHERE segment_id=?", (seg_id,))
        print(f"[sender] Media {seg_id} en echec, fichier conserve : {video_path}", flush=True)
        REJECTED_COUNTER.inc()
    else:
        delay = backoff_delay(attempts + 1)
        conn.execute("UPDATE queue SET attempts=attempts+1, next_retry_ts=? WHERE segment_id=?", (time.time() + delay, seg_id))
    conn.commit()


def flush_telemetry_batch():
    global wan_is_up
    rows = conn.execute(
        "SELECT segment_id, payload_json, raw_bytes, attempts, created_at FROM queue "
        "WHERE meta_status='PENDING' AND payload_type='TELEMETRY_ONLY' AND next_retry_ts <= ? "
        "ORDER BY event_ts_ms ASC LIMIT ?",
        (time.time(), BATCH_MAX_SIZE),
    ).fetchall()
    if not rows:
        return False

    oldest_age = time.time() - min(r[4] for r in rows)
    urgent_waiting = conn.execute(
        "SELECT COUNT(*) FROM queue WHERE meta_status='PENDING' AND payload_type!='TELEMETRY_ONLY'"
    ).fetchone()[0]
    if len(rows) < BATCH_MAX_SIZE and oldest_age < BATCH_MAX_WAIT_S and urgent_waiting == 0:
        return False

    items = [json.loads(r[1]) for r in rows]
    body_bytes = len(json.dumps({"items": items}).encode("utf-8"))
    total_raw = sum(r[2] for r in rows)

    try:
        resp = requests.post(
            BATCH_API_URL,
            headers={"X-Node-Token": EDGE_NODE_TOKEN},
            json={"items": items},
            timeout=(10, 30),
            verify=TLS_VERIFY,
        )
        if is_permanent_reject(resp.status_code):
            if len(rows) == 1:
                st = "CONFLICT" if resp.status_code == 409 else "REJECTED"
                conn.execute("UPDATE queue SET meta_status=? WHERE segment_id=?", (st, rows[0][0]))
                conn.commit()
                REJECTED_COUNTER.inc()
            else:
                # Repli unitaire pour n'isoler que l'item invalide du lot
                for seg_id, pjson, rbytes, att, _ in rows:
                    r1 = requests.post(BATCH_API_URL, headers={"X-Node-Token": EDGE_NODE_TOKEN}, json={"items": [json.loads(pjson)]}, timeout=(10, 15), verify=TLS_VERIFY)
                    if r1.status_code == 409:
                        conn.execute("UPDATE queue SET meta_status='CONFLICT' WHERE segment_id=?", (seg_id,))
                        REJECTED_COUNTER.inc()
                    elif is_permanent_reject(r1.status_code):
                        conn.execute("UPDATE queue SET meta_status='REJECTED' WHERE segment_id=?", (seg_id,))
                        REJECTED_COUNTER.inc()
                    elif r1.ok:
                        conn.execute("UPDATE queue SET meta_status='SENT' WHERE segment_id=?", (seg_id,))
                        SENT_COUNTER.inc()
                    else:
                        defer(seg_id, att)
                conn.commit()
            return True

        resp.raise_for_status()
        wan_is_up = 1
        WAN_UP_GAUGE.set(1)
        BYTES_COUNTER.inc(body_bytes)
        if MODE != "cloud-only" and total_raw > body_bytes:
            BYTES_SAVED_COUNTER.inc(total_raw - body_bytes)
        conflict_ids = set(resp.json().get("conflict_ids", []))
        SENT_COUNTER.inc(len(rows) - len(conflict_ids))
        REJECTED_COUNTER.inc(len(conflict_ids))
        BATCH_COUNTER.inc()

        for seg_id, *_ in rows:
            status = "CONFLICT" if seg_id in conflict_ids else "SENT"
            conn.execute("UPDATE queue SET meta_status=? WHERE segment_id=?", (status, seg_id))
        conn.commit()
        print(f"[sender] Voie 1 BATCH TELEMETRY_ONLY ({len(rows)} segs, {body_bytes} B)", flush=True)
        return True
    except (requests.ConnectionError, requests.Timeout) as e:
        wan_is_up = 0
        WAN_UP_GAUGE.set(0)
        ERR_COUNTER.inc()
        print(f"[sender] WAN indispo sur batch: {e}", flush=True)
        return False
    except requests.HTTPError as e:
        for seg_id, _, _, att, _ in rows:
            defer(seg_id, att)
        ERR_COUNTER.inc()
        print(f"[sender] Cloud indisponible sur batch (reessai): {e}", flush=True)
        return False
    except Exception as e:
        for seg_id, _, _, att, _ in rows:
            mark_meta_retry_or_fail(seg_id, att)
        ERR_COUNTER.inc()
        print(f"[sender] Erreur batch: {e}", flush=True)
        return False


def flush_voie1_events():
    global last_upload_mbps, bw_measured, wan_is_up
    rows = conn.execute(
        "SELECT segment_id, payload_json, payload_type, video_path, thumb_path, wav_path, raw_bytes, attempts FROM queue "
        "WHERE meta_status='PENDING' AND payload_type!='TELEMETRY_ONLY' AND next_retry_ts <= ? "
        "ORDER BY event_ts_ms ASC LIMIT 5",
        (time.time(),),
    ).fetchall()

    for seg_id, payload_json, ptype, video_path, thumb_path, wav_path, raw_bytes, attempts in rows:
        files = {}
        opened = []
        try:
            t0 = time.monotonic()
            sent_bytes = len(payload_json.encode("utf-8"))

            if ptype == "CLOUD_RAW" and video_path and Path(video_path).exists():
                vp = Path(video_path)
                sent_bytes += vp.stat().st_size
                f = open(vp, "rb")
                opened.append(f)
                files["video"] = (vp.name, f, "video/mp4")

            if thumb_path and Path(thumb_path).exists():
                tp = Path(thumb_path)
                sent_bytes += tp.stat().st_size
                f = open(tp, "rb")
                opened.append(f)
                files["thumbnail"] = (tp.name, f, "image/jpeg")

            if ptype == "OFFLOAD_AUDIO" and wav_path and Path(wav_path).exists():
                wp = Path(wav_path)
                sent_bytes += wp.stat().st_size
                f = open(wp, "rb")
                opened.append(f)
                files["audio"] = (wp.name, f, "audio/wav")

            resp = requests.post(
                CLOUD_API_URL,
                headers={"X-Node-Token": EDGE_NODE_TOKEN},
                data={"metadata": payload_json},
                files=files if files else None,
                timeout=(10, 90),
                verify=TLS_VERIFY,
            )
            for f in opened:
                f.close()
            opened.clear()

            if resp.status_code == 409:
                conn.execute("UPDATE queue SET meta_status='CONFLICT' WHERE segment_id=?", (seg_id,))
                conn.commit()
                REJECTED_COUNTER.inc()
                print(f"[sender] Voie 1 Conflit 409 : {seg_id}", flush=True)
                continue

            if is_permanent_reject(resp.status_code):
                conn.execute("UPDATE queue SET meta_status='REJECTED' WHERE segment_id=?", (seg_id,))
                conn.commit()
                REJECTED_COUNTER.inc()
                print(f"[sender] Voie 1 Rejet HTTP {resp.status_code} : {seg_id}", flush=True)
                continue

            resp.raise_for_status()
            dt = max(0.01, time.monotonic() - t0)
            if ptype == "CLOUD_RAW" and sent_bytes > 100000:
                last_upload_mbps = (sent_bytes * 8) / (dt * 1_000_000)
                bw_measured = True

            wan_is_up = 1
            WAN_UP_GAUGE.set(1)
            BYTES_COUNTER.inc(sent_bytes)
            SENT_COUNTER.inc()

            conn.execute("UPDATE queue SET meta_status='SENT' WHERE segment_id=?", (seg_id,))
            conn.commit()

            if ptype == "CLOUD_RAW" and video_path:
                Path(video_path).unlink(missing_ok=True)
            if thumb_path:
                Path(thumb_path).unlink(missing_ok=True)
            if wav_path:
                Path(wav_path).unlink(missing_ok=True)

            print(f"[sender] Voie 1 ({ptype}) {seg_id} -> {resp.json().get('status')} ({sent_bytes} B)", flush=True)
            time.sleep(0.05)

        except requests.ReadTimeout as e:
            # Lien trop lent pour cet envoi : le differer pour ne pas bloquer les suivants.
            defer(seg_id, attempts)
            ERR_COUNTER.inc()
            print(f"[sender] Delai depasse Voie 1 ({seg_id}): {e}", flush=True)
            break
        except (requests.ConnectionError, requests.Timeout) as e:
            wan_is_up = 0
            WAN_UP_GAUGE.set(0)
            ERR_COUNTER.inc()
            print(f"[sender] WAN indisponible Voie 1 ({seg_id}): {e}", flush=True)
            break
        except requests.HTTPError as e:
            defer(seg_id, attempts)
            ERR_COUNTER.inc()
            print(f"[sender] Cloud indisponible Voie 1 ({seg_id}), reessai: {e}", flush=True)
            continue
        except Exception as e:
            mark_meta_retry_or_fail(seg_id, attempts)
            ERR_COUNTER.inc()
            print(f"[sender] Erreur Voie 1 {seg_id}: {e}", flush=True)
            continue
        finally:
            for f in opened:
                try:
                    f.close()
                except Exception:
                    pass


def flush_voie2_media():
    global last_upload_mbps, bw_measured, wan_is_up
    pending_meta = conn.execute(
        "SELECT COUNT(*) FROM queue WHERE meta_status='PENDING' AND next_retry_ts <= ?", (time.time(),)
    ).fetchone()[0]
    if pending_meta > 0:
        return

    row = conn.execute(
        "SELECT segment_id, payload_json, video_path, raw_bytes, attempts FROM queue "
        "WHERE media_status='PENDING' AND meta_status='SENT' AND next_retry_ts <= ? "
        "ORDER BY event_ts_ms ASC LIMIT 1",
        (time.time(),),
    ).fetchone()
    if not row:
        return

    seg_id, payload_json, video_path, raw_bytes, attempts = row
    if not video_path or not Path(video_path).exists():
        conn.execute("UPDATE queue SET media_status='REJECTED' WHERE segment_id=?", (seg_id,))
        conn.commit()
        return

    try:
        t0 = time.monotonic()
        vp = Path(video_path)
        sz = vp.stat().st_size
        chash = json.loads(payload_json).get("content_hash", "")

        with open(vp, "rb") as vf:
            resp = requests.post(
                f"{BASE_API_URL}/api/segments/{seg_id}/media",
                headers={"X-Node-Token": EDGE_NODE_TOKEN},
                data={"content_hash": chash},
                files={"video": (vp.name, vf, "video/mp4")},
                timeout=(10, 90),
                verify=TLS_VERIFY,
            )

        if resp.status_code == 409:
            conn.execute("UPDATE queue SET media_status='CONFLICT' WHERE segment_id=?", (seg_id,))
            conn.commit()
            REJECTED_COUNTER.inc()
            return

        if resp.status_code == 404 and attempts < MAX_ATTEMPTS:
            # Metadonnees perdues cote Cloud : renvoyer la Voie 1 puis le clip.
            conn.execute("UPDATE queue SET meta_status='PENDING' WHERE segment_id=?", (seg_id,))
            defer(seg_id, attempts)
            return

        if is_permanent_reject(resp.status_code):
            conn.execute("UPDATE queue SET media_status='REJECTED' WHERE segment_id=?", (seg_id,))
            conn.commit()
            REJECTED_COUNTER.inc()
            return

        resp.raise_for_status()
        dt = max(0.01, time.monotonic() - t0)
        if sz > 50000:
            last_upload_mbps = (sz * 8) / (dt * 1_000_000)
            bw_measured = True

        wan_is_up = 1
        WAN_UP_GAUGE.set(1)
        BYTES_COUNTER.inc(sz)
        if MODE != "cloud-only" and raw_bytes > sz:
            BYTES_SAVED_COUNTER.inc(raw_bytes - sz)
        MEDIA_SENT_COUNTER.inc()

        conn.execute("UPDATE queue SET media_status='SENT' WHERE segment_id=?", (seg_id,))
        conn.commit()
        vp.unlink(missing_ok=True)
        print(f"[sender] Voie 2 MP4 {seg_id} -> {resp.json().get('status')} ({sz} B, ~{last_upload_mbps:.1f} Mbit/s)", flush=True)
        time.sleep(PACE_DELAY_S)

    except (requests.ConnectionError, requests.Timeout) as e:
        wan_is_up = 0
        WAN_UP_GAUGE.set(0)
        ERR_COUNTER.inc()
        print(f"[sender] WAN indisponible Voie 2 ({seg_id}): {e}", flush=True)
        if isinstance(e, requests.ReadTimeout):
            defer(seg_id, attempts)
    except requests.HTTPError as e:
        defer(seg_id, attempts)
        ERR_COUNTER.inc()
        print(f"[sender] Cloud indisponible Voie 2 ({seg_id}), reessai: {e}", flush=True)
    except Exception as e:
        mark_media_retry_or_fail(seg_id, attempts, video_path)
        ERR_COUNTER.inc()
        print(f"[sender] Erreur Voie 2 {seg_id}: {e}", flush=True)


def flush_shed_notifications():
    global wan_is_up
    rows = conn.execute(
        "SELECT segment_id, payload_json, attempts FROM queue "
        "WHERE shed_notify_status='PENDING' AND meta_status='SENT' AND next_retry_ts <= ? ORDER BY event_ts_ms ASC LIMIT 5",
        (time.time(),),
    ).fetchall()
    for seg_id, pjson, attempts in rows:
        try:
            chash = json.loads(pjson).get("content_hash", "")
            resp = requests.post(
                f"{BASE_API_URL}/api/segments/{seg_id}/shed",
                headers={"X-Node-Token": EDGE_NODE_TOKEN},
                data={"content_hash": chash},
                timeout=(10, 15),
                verify=TLS_VERIFY,
            )
            if resp.status_code == 404 and attempts < MAX_ATTEMPTS:
                # Le Cloud a perdu les metadonnees : les renvoyer avant de notifier.
                conn.execute("UPDATE queue SET meta_status='PENDING' WHERE segment_id=?", (seg_id,))
                defer(seg_id, attempts)
                continue
            if resp.status_code in (200, 404, 409):
                conn.execute("UPDATE queue SET shed_notify_status='SENT' WHERE segment_id=?", (seg_id,))
                conn.commit()
                wan_is_up = 1
                WAN_UP_GAUGE.set(1)
                print(f"[sender] SHED notifie {seg_id} -> HTTP {resp.status_code}", flush=True)
                continue
            resp.raise_for_status()
        except (requests.ConnectionError, requests.Timeout) as e:
            wan_is_up = 0
            WAN_UP_GAUGE.set(0)
            ERR_COUNTER.inc()
            print(f"[sender] WAN indispo sur notif SHED {seg_id}: {e}", flush=True)
            break
        except Exception as e:
            delay = backoff_delay(attempts + 1)
            conn.execute("UPDATE queue SET attempts=attempts+1, next_retry_ts=? WHERE segment_id=?", (time.time() + delay, seg_id))
            conn.commit()
            print(f"[sender] Erreur notif SHED {seg_id}: {e}", flush=True)


def main_loop():
    while True:
        ingest_ready_files()
        enforce_disk_budget()
        update_gauges()
        flush_shed_notifications()
        flush_voie1_events()
        flush_telemetry_batch()
        flush_voie2_media()
        update_gauges(run_governor=False)
        time.sleep(0.5)


if __name__ == "__main__":
    WAN_UP_GAUGE.set(1)
    TARGET_RES_GAUGE.set(480 if MODE == "adaptive-hybrid" else 360)
    start_http_server(9105)
    print(f"[sender] Demarre V2 mode={MODE} selective={SELECTIVE_TRANSFER}", flush=True)
    main_loop()
