import base64
import hmac
import json
import os
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

AWS_ENDPOINT_URL = os.getenv("AWS_ENDPOINT_URL") or None
AWS_REGION = os.getenv("AWS_DEFAULT_REGION", "eu-west-3")
S3_BUCKET = os.getenv("S3_BUCKET", "vidp-videos")
DDB_TABLE = os.getenv("DDB_TABLE", "vidp-metadata")
EDGE_NODE_TOKEN = os.getenv("EDGE_NODE_TOKEN", "")
NODE_TOKENS_RAW = os.getenv("NODE_TOKENS_JSON", "")
NODE_TOKENS: dict[str, str] = json.loads(NODE_TOKENS_RAW) if NODE_TOKENS_RAW else {}
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
READ_TOKEN = os.getenv("READ_TOKEN", "")
INTERNAL_TOKEN = os.getenv("INTERNAL_TOKEN", "")
ENABLE_ADMIN = os.getenv("ENABLE_ADMIN", "true").lower() == "true"
ALLOWED_ORIGIN = os.getenv("ALLOWED_ORIGIN", "http://localhost:8082")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(100 * 1024 * 1024)))
CLOUD_QUEUE_DIR = Path(os.getenv("CLOUD_QUEUE_DIR", "/cloud_queue"))
CLOUD_QUEUE_DIR.mkdir(parents=True, exist_ok=True)

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ALLOWED_MEDIA_KEY_RE = re.compile(r"^(videos|thumbs|subtitles)/[A-Za-z0-9._-]+\.(mp4|jpg|vtt)$")

s3 = boto3.client(
    "s3",
    endpoint_url=AWS_ENDPOINT_URL,
    region_name=AWS_REGION,
    config=Config(s3={"addressing_style": "path"}),
)
dynamodb = boto3.resource("dynamodb", endpoint_url=AWS_ENDPOINT_URL, region_name=AWS_REGION)
table = dynamodb.Table(DDB_TABLE)


def ensure_local_resources(max_tries: int = 25):
    if not AWS_ENDPOINT_URL:
        return
    for _ in range(max_tries):
        try:
            try:
                s3.head_bucket(Bucket=S3_BUCKET)
            except ClientError:
                if AWS_REGION == "us-east-1":
                    s3.create_bucket(Bucket=S3_BUCKET)
                else:
                    s3.create_bucket(Bucket=S3_BUCKET, CreateBucketConfiguration={"LocationConstraint": AWS_REGION})
            existing = dynamodb.meta.client.list_tables().get("TableNames", [])
            if DDB_TABLE not in existing:
                dynamodb.create_table(
                    TableName=DDB_TABLE,
                    AttributeDefinitions=[{"AttributeName": "segment_id", "AttributeType": "S"}],
                    KeySchema=[{"AttributeName": "segment_id", "KeyType": "HASH"}],
                    BillingMode="PAY_PER_REQUEST",
                )
            print("[api] S3 et DynamoDB prets.", flush=True)
            return
        except Exception as e:
            print(f"[api] Attente Floci ({e})...", flush=True)
            time.sleep(1)


ensure_local_resources()

SEGMENTS_RECEIVED = Counter("vidp_segments_received_total", "Segments recus par l'API Cloud", ["mode", "resolution"])
MEDIA_UPLOADED = Counter("vidp_media_uploaded_total", "Clips MP4 recus en Voie 2", ["mode"])
BATCH_RECEIVED = Counter("vidp_batches_received_total", "Micro-batches telemetrie recus")
SEGMENTS_DEDUP = Counter("vidp_segments_deduplicated_total", "Doublons identiques absorbes")
SEGMENTS_CONFLICT = Counter("vidp_api_conflicts_total", "Conflits 409 (meme id, contenu different)")
E2E_LATENCY = Histogram(
    "vidp_e2e_latency_seconds",
    "Latence evenement -> visibilite finale Cloud",
    ["mode"],
    buckets=[0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 40.0, 60.0, 120.0, 180.0],
)

app = FastAPI(title="VidP-Edge Cloud Aggregator")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[ALLOWED_ORIGIN] if ALLOWED_ORIGIN != "*" else [],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["X-Node-Token", "X-Admin-Token", "X-Read-Token", "Authorization", "Content-Type"],
)


def same_token(a: Optional[str], b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def verify_node_auth(x_node_token: Optional[str], node_id: Optional[str] = None):
    if NODE_TOKENS:
        if not node_id or node_id not in NODE_TOKENS:
            raise HTTPException(status_code=401, detail="Unknown node_id")
        if not same_token(x_node_token, NODE_TOKENS[node_id]):
            raise HTTPException(status_code=401, detail="Invalid node token for node_id")
        return
    if not same_token(x_node_token, EDGE_NODE_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid node token")


def _clean_decimals(obj):
    if isinstance(obj, list):
        return [_clean_decimals(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _clean_decimals(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    return obj


class AnimalDetection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=32)
    confidence: float = Field(ge=0.0, le=1.0)


class SegmentMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    source_name: str = Field(default="", max_length=128)
    node_id: str = Field(default="edge-vm-01", pattern=r"^[A-Za-z0-9._-]{1,64}$")
    mode: str = Field(default="unknown", max_length=32)
    payload_type: Literal["CLOUD_RAW", "FULL_EVENT", "OFFLOAD_AUDIO", "TELEMETRY_ONLY"] = "FULL_EVENT"
    offload_audio: bool = False
    resolution: str = Field(default="unknown", max_length=16)
    event_ts_ms: Optional[int] = Field(default=None, ge=0)
    edge_done_ts_ms: Optional[int] = Field(default=None, ge=0)
    analysis: str = Field(default="ok", max_length=32)
    model_versions: Optional[dict[str, Any]] = None
    language: str = Field(default="", max_length=16)
    has_speech: bool = False
    subtitles_vtt: str = Field(default="", max_length=65536)
    animals_detected: list[AnimalDetection] = Field(default_factory=list, max_length=32)
    has_relevant_event: bool = False
    video_sent: bool = False
    expect_media: Optional[bool] = None
    content_hash: str = Field(default="", max_length=64)


class CloudResultPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    audio_only: bool = False
    analysis: str = Field(default="ok", max_length=32)
    language: str = Field(default="", max_length=16)
    has_speech: bool = False
    subtitles_vtt: str = Field(default="", max_length=65536)
    animals_detected: list[AnimalDetection] = Field(default_factory=list, max_length=32)
    has_relevant_event: bool = False
    cloud_ai_ms: int = Field(default=0, ge=0)


class TelemetryBatchPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[SegmentMetadata] = Field(min_length=1, max_length=25)


async def save_upload_bounded(upload: UploadFile, dest: Path, max_bytes: int = MAX_UPLOAD_BYTES) -> int:
    total = 0
    try:
        with open(dest, "wb") as out_f:
            while True:
                chunk = await upload.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(status_code=413, detail=f"Upload exceeds limit ({max_bytes} bytes)")
                out_f.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return total


def to_ddb_map(model: BaseModel) -> dict:
    return json.loads(model.model_dump_json(), parse_float=Decimal)


def ddb_get_consistent(segment_id: str):
    try:
        return table.get_item(Key={"segment_id": segment_id}, ConsistentRead=True).get("Item")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException" and AWS_ENDPOINT_URL:
            ensure_local_resources(max_tries=3)
            return table.get_item(Key={"segment_id": segment_id}, ConsistentRead=True).get("Item")
        raise


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/segments")
async def ingest_segment(
    metadata: str = Form(...),
    video: Optional[UploadFile] = File(None),
    thumbnail: Optional[UploadFile] = File(None),
    audio: Optional[UploadFile] = File(None),
    subtitles: Optional[UploadFile] = File(None),
    x_node_token: Optional[str] = Header(None),
):
    try:
        raw_meta = json.loads(metadata)
        validated = SegmentMetadata(**raw_meta)
    except (json.JSONDecodeError, ValidationError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid metadata: {e}")

    verify_node_auth(x_node_token, validated.node_id)

    segment_id = validated.segment_id
    now_ms = int(time.time() * 1000)
    event_ts_ms = validated.event_ts_ms if validated.event_ts_ms is not None else now_ms
    meta = to_ddb_map(validated)
    meta["event_ts_ms"] = event_ts_ms

    mode = validated.mode
    resolution = validated.resolution
    payload_type = validated.payload_type
    needs_cloud_full = (validated.analysis == "cloud-pending")
    needs_cloud_audio = validated.offload_audio or (payload_type == "OFFLOAD_AUDIO")

    existing = ddb_get_consistent(segment_id)
    if existing:
        if existing.get("content_hash") == meta.get("content_hash"):
            SEGMENTS_DEDUP.inc()
            return {"status": "duplicate_ignored", "segment_id": segment_id}
        SEGMENTS_CONFLICT.inc()
        raise HTTPException(status_code=409, detail="Content conflict for existing segment_id")

    local_tmp_thumb = None
    local_tmp_mp4 = None
    local_tmp_wav = None
    local_tmp_vtt = None
    uploaded_s3_keys: list[str] = []

    try:
        thumb_key = ""
        if thumbnail is not None:
            local_tmp_thumb = CLOUD_QUEUE_DIR / f"{segment_id}.thumb.part"
            await save_upload_bounded(thumbnail, local_tmp_thumb, max_bytes=2 * 1024 * 1024)
            thumb_key = f"thumbs/{segment_id}.jpg"
            s3.upload_file(str(local_tmp_thumb), S3_BUCKET, thumb_key, ExtraArgs={"ContentType": "image/jpeg"})
            uploaded_s3_keys.append(thumb_key)
            local_tmp_thumb.unlink(missing_ok=True)

        video_key = ""
        if video is not None:
            local_tmp_mp4 = CLOUD_QUEUE_DIR / f"{segment_id}.mp4.part"
            await save_upload_bounded(video, local_tmp_mp4, max_bytes=MAX_UPLOAD_BYTES)
            video_key = f"videos/{segment_id}.mp4"
            s3.upload_file(str(local_tmp_mp4), S3_BUCKET, video_key, ExtraArgs={"ContentType": "video/mp4"})
            uploaded_s3_keys.append(video_key)
            if not needs_cloud_full:
                local_tmp_mp4.unlink(missing_ok=True)
                local_tmp_mp4 = None

        if audio is not None and needs_cloud_audio:
            local_tmp_wav = CLOUD_QUEUE_DIR / f"{segment_id}.wav.part"
            await save_upload_bounded(audio, local_tmp_wav, max_bytes=16 * 1024 * 1024)

        sub_key = ""
        if subtitles is not None:
            local_tmp_vtt = CLOUD_QUEUE_DIR / f"{segment_id}.vtt.part"
            await save_upload_bounded(subtitles, local_tmp_vtt, max_bytes=1024 * 1024)
            sub_key = f"subtitles/{segment_id}.vtt"
            s3.upload_file(str(local_tmp_vtt), S3_BUCKET, sub_key, ExtraArgs={"ContentType": "text/vtt"})
            uploaded_s3_keys.append(sub_key)
            local_tmp_vtt.unlink(missing_ok=True)
        elif validated.subtitles_vtt:
            sub_key = f"subtitles/{segment_id}.vtt"
            s3.put_object(
                Bucket=S3_BUCKET,
                Key=sub_key,
                Body=validated.subtitles_vtt.encode("utf-8"),
                ContentType="text/vtt",
            )
            uploaded_s3_keys.append(sub_key)

        expect_media = (video is None) and bool(
            validated.expect_media if validated.expect_media is not None else (payload_type in ("FULL_EVENT", "OFFLOAD_AUDIO") and validated.video_sent)
        )
        if needs_cloud_full or needs_cloud_audio or expect_media:
            init_status = "PROCESSING"
            init_media_status = "COMPLETED" if video is not None else ("PENDING" if expect_media else "NONE")
        else:
            init_status = "COMPLETED"
            init_media_status = "COMPLETED" if video is not None else "NONE"

        # Horodatage de reception Cloud et debut chronometre monotone interne.
        received_ms = now_ms
        req_start_ns = time.monotonic_ns()

        event_to_cloud_ms = max(0, received_ms - event_ts_ms)

        edge_done_ts_ms = validated.edge_done_ts_ms
        edge_to_cloud_ms = (
            received_ms - edge_done_ts_ms
            if edge_done_ts_ms is not None
            else None
        )

        first_seen_ms = int(time.time() * 1000)
        latency_ms = max(0, first_seen_ms - event_ts_ms)

        item = {
            **meta,
            "status": init_status,
            "media_status": init_media_status,
            "s3_video_key": video_key,
            "s3_thumb_key": thumb_key,
            "s3_subtitles_key": sub_key,

            "cloud_received_ts_ms": received_ms,
            "cloud_first_seen_ts_ms": first_seen_ms,
            "cloud_visible_ts_ms": first_seen_ms,

            "event_to_cloud_latency_ms": event_to_cloud_ms,
            "edge_to_cloud_latency_ms": edge_to_cloud_ms,

            # Compatibilite avec les anciens consommateurs.
            "e2e_latency_ms": latency_ms,
        }
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(segment_id)")

    except ClientError as e:
        for tmp_f in (local_tmp_thumb, local_tmp_mp4, local_tmp_wav, local_tmp_vtt):
            if tmp_f and tmp_f.exists():
                tmp_f.unlink(missing_ok=True)
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            existing = ddb_get_consistent(segment_id)
            if existing and existing.get("content_hash") == meta.get("content_hash"):
                SEGMENTS_DEDUP.inc()
                return {"status": "duplicate_ignored", "segment_id": segment_id}
            SEGMENTS_CONFLICT.inc()
            raise HTTPException(status_code=409, detail="Content conflict for existing segment_id")
        for sk in uploaded_s3_keys:
            try:
                s3.delete_object(Bucket=S3_BUCKET, Key=sk)
            except Exception:
                pass
        raise HTTPException(status_code=500, detail=str(e))
    except Exception:
        for tmp_f in (local_tmp_thumb, local_tmp_mp4, local_tmp_wav, local_tmp_vtt):
            if tmp_f and tmp_f.exists():
                tmp_f.unlink(missing_ok=True)
        for sk in uploaded_s3_keys:
            try:
                s3.delete_object(Bucket=S3_BUCKET, Key=sk)
            except Exception:
                pass
        raise

    if needs_cloud_full and local_tmp_mp4 and local_tmp_mp4.exists():
        final_mp4 = CLOUD_QUEUE_DIR / f"{segment_id}.mp4"
        local_tmp_mp4.replace(final_mp4)
        task_tmp = CLOUD_QUEUE_DIR / f"{segment_id}.task.json.tmp"
        task_tmp.write_text(json.dumps({"segment_id": segment_id, "audio_only": False, "video_path": str(final_mp4), "event_ts_ms": event_ts_ms, "mode": mode}))
        task_tmp.replace(CLOUD_QUEUE_DIR / f"{segment_id}.task.json")
        SEGMENTS_RECEIVED.labels(mode=mode, resolution=resolution).inc()
        return {"status": "queued_cloud", "segment_id": segment_id}

    if needs_cloud_audio and local_tmp_wav and local_tmp_wav.exists():
        final_wav = CLOUD_QUEUE_DIR / f"{segment_id}.wav"
        local_tmp_wav.replace(final_wav)
        task_tmp = CLOUD_QUEUE_DIR / f"{segment_id}.task.json.tmp"
        task_tmp.write_text(json.dumps({"segment_id": segment_id, "audio_only": True, "wav_path": str(final_wav), "event_ts_ms": event_ts_ms, "mode": mode}))
        task_tmp.replace(CLOUD_QUEUE_DIR / f"{segment_id}.task.json")
        SEGMENTS_RECEIVED.labels(mode=mode, resolution=resolution).inc()
        return {"status": "queued_cloud_audio", "segment_id": segment_id}

    durable_ms = int(time.time() * 1000)
    cloud_processing_ms = (time.monotonic_ns() - req_start_ns) // 1_000_000
    final_latency_ms = max(0, durable_ms - event_ts_ms)
    table.update_item(
        Key={"segment_id": segment_id},
        UpdateExpression="SET cloud_first_seen_ts_ms=:d, cloud_visible_ts_ms=:d, cloud_processing_ms=:cp, e2e_latency_ms=:el",
        ExpressionAttributeValues={
            ":d": durable_ms,
            ":cp": cloud_processing_ms,
            ":el": final_latency_ms,
        },
    )
    SEGMENTS_RECEIVED.labels(mode=mode, resolution=resolution).inc()
    if init_status == "COMPLETED":
        E2E_LATENCY.labels(mode=mode).observe(final_latency_ms / 1000.0)
    return {
        "status": "stored_meta" if init_status == "PROCESSING" else "stored",
        "segment_id": segment_id,
        "event_to_cloud_latency_ms": event_to_cloud_ms,
        "cloud_processing_ms": cloud_processing_ms,
        "e2e_latency_ms": final_latency_ms,
    }


@app.post("/api/segments/{segment_id}/media")
async def upload_segment_media(
    segment_id: str,
    video: UploadFile = File(...),
    content_hash: Optional[str] = Form(None),
    x_node_token: Optional[str] = Header(None),
):
    if not SAFE_ID_RE.match(segment_id):
        raise HTTPException(status_code=400, detail="Invalid segment_id")

    existing = ddb_get_consistent(segment_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Segment metadata not found")

    verify_node_auth(x_node_token, existing.get("node_id"))

    if content_hash and existing.get("content_hash") and existing.get("content_hash") != content_hash:
        SEGMENTS_CONFLICT.inc()
        raise HTTPException(status_code=409, detail="Content hash mismatch on media upload")

    mstatus = existing.get("media_status", "NONE")
    if mstatus == "COMPLETED":
        SEGMENTS_DEDUP.inc()
        return {"status": "duplicate_ignored", "segment_id": segment_id}
    if mstatus != "PENDING":
        raise HTTPException(status_code=409, detail=f"Media upload not expected for media_status={mstatus}")

    local_tmp_mp4 = CLOUD_QUEUE_DIR / f"{segment_id}.media.mp4.part"
    try:
        await save_upload_bounded(video, local_tmp_mp4, max_bytes=MAX_UPLOAD_BYTES)
        video_key = f"videos/{segment_id}.mp4"
        s3.upload_file(str(local_tmp_mp4), S3_BUCKET, video_key, ExtraArgs={"ContentType": "video/mp4"})
    finally:
        local_tmp_mp4.unlink(missing_ok=True)

    now_ms = int(time.time() * 1000)
    event_ts_ms = int(existing.get("event_ts_ms", now_ms))
    latency_ms = max(0, now_ms - event_ts_ms)
    mode = str(existing.get("mode", "unknown"))

    still_waiting_ai = existing.get("analysis") in ("cloud-pending", "cloud-audio-pending")
    new_status = "PROCESSING" if still_waiting_ai else "COMPLETED"

    table.update_item(
        Key={"segment_id": segment_id},
        UpdateExpression="SET s3_video_key=:vk, media_status=:ms, #st=:st, video_sent=:vs, cloud_visible_ts_ms=:cv, e2e_latency_ms=:el",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={
            ":vk": video_key,
            ":ms": "COMPLETED",
            ":st": new_status,
            ":vs": True,
            ":cv": now_ms,
            ":el": latency_ms,
        },
    )
    MEDIA_UPLOADED.labels(mode=mode).inc()
    if new_status == "COMPLETED":
        E2E_LATENCY.labels(mode=mode).observe(latency_ms / 1000.0)
    return {"status": "media_stored", "segment_id": segment_id, "e2e_latency_ms": latency_ms}


@app.post("/api/segments/{segment_id}/shed")
def notify_segment_shed(
    segment_id: str,
    content_hash: Optional[str] = Form(None),
    x_node_token: Optional[str] = Header(None),
):
    if not SAFE_ID_RE.match(segment_id):
        raise HTTPException(status_code=400, detail="Invalid segment_id")

    existing = ddb_get_consistent(segment_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Segment metadata not found")

    verify_node_auth(x_node_token, existing.get("node_id"))

    if content_hash and existing.get("content_hash") and existing.get("content_hash") != content_hash:
        SEGMENTS_CONFLICT.inc()
        raise HTTPException(status_code=409, detail="Content hash mismatch on shed notification")

    mstatus = existing.get("media_status", "NONE")
    if mstatus == "SHED":
        SEGMENTS_DEDUP.inc()
        return {"status": "duplicate_ignored", "segment_id": segment_id}
    if mstatus == "COMPLETED":
        SEGMENTS_CONFLICT.inc()
        raise HTTPException(status_code=409, detail="Cannot shed already completed media")

    now_ms = int(time.time() * 1000)
    still_waiting_ai = existing.get("analysis") in ("cloud-pending", "cloud-audio-pending")
    new_status = "PROCESSING" if still_waiting_ai else "COMPLETED"
    new_analysis = existing.get("analysis", "ok") if still_waiting_ai else "media_shed"

    table.update_item(
        Key={"segment_id": segment_id},
        UpdateExpression="SET media_status=:ms, #st=:st, analysis=:a, video_sent=:vs, shed_ts_ms=:ts",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={
            ":ms": "SHED",
            ":st": new_status,
            ":a": new_analysis,
            ":vs": False,
            ":ts": now_ms,
        },
    )
    return {"status": "shed_recorded", "segment_id": segment_id, "final_status": new_status}


@app.post("/api/segments/batch")
def ingest_telemetry_batch(
    batch: TelemetryBatchPayload,
    x_node_token: Optional[str] = Header(None),
):
    first_node = batch.items[0].node_id
    verify_node_auth(x_node_token, first_node)
    for item_model in batch.items:
        if item_model.node_id != first_node:
            raise HTTPException(status_code=403, detail="Mixed node_id in single batch")

    stored, duplicates, conflicts = 0, 0, 0
    for validated in batch.items:
        seg_id = validated.segment_id

        # Horodatage individuel de réception Cloud.
        received_ms = int(time.time() * 1000)

        event_ts_ms = (
            validated.event_ts_ms
            if validated.event_ts_ms is not None
            else received_ms
        )

        # Temps total entre l'événement et sa réception Cloud.
        event_to_cloud_ms = max(0, received_ms - event_ts_ms)

        # Temps entre la fin du traitement Edge et la réception Cloud.
        edge_done_ts_ms = validated.edge_done_ts_ms

        edge_to_cloud_ms = (
            received_ms - edge_done_ts_ms
            if edge_done_ts_ms is not None
            else None
        )

        mode = validated.mode
        resolution = validated.resolution
        meta = to_ddb_map(validated)
        meta["event_ts_ms"] = event_ts_ms

        item = {
            **meta,
            "status": "COMPLETED",
            "media_status": "NONE",
            "s3_video_key": "",
            "s3_thumb_key": "",
            "s3_subtitles_key": "",
            "cloud_received_ts_ms": received_ms,
            "cloud_first_seen_ts_ms": received_ms,
            "cloud_visible_ts_ms": received_ms,

            # Mesures distinctes.
            "event_to_cloud_latency_ms": event_to_cloud_ms,
            "edge_to_cloud_latency_ms": edge_to_cloud_ms,

            # Compatibilité avec les anciens consommateurs.
            "e2e_latency_ms": event_to_cloud_ms,
        }
        try:
            table.put_item(Item=item, ConditionExpression="attribute_not_exists(segment_id)")
            stored += 1
            SEGMENTS_RECEIVED.labels(mode=mode, resolution=resolution).inc()
            E2E_LATENCY.labels(mode=mode).observe(event_to_cloud_ms / 1000.0)
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                existing = ddb_get_consistent(seg_id)
                if existing and existing.get("content_hash") == meta.get("content_hash"):
                    duplicates += 1
                    SEGMENTS_DEDUP.inc()
                else:
                    conflicts += 1
                    SEGMENTS_CONFLICT.inc()
            else:
                raise HTTPException(status_code=500, detail=str(e))

    BATCH_RECEIVED.inc()
    if conflicts > 0 and stored == 0:
        raise HTTPException(status_code=409, detail=f"Batch content conflicts ({conflicts})")
    return {"status": "batch_ok", "stored": stored, "duplicates": duplicates, "conflicts": conflicts}


@app.post("/internal/cloud_result")
def submit_cloud_result(
    res: CloudResultPayload,
    x_internal_token: Optional[str] = Header(None),
):
    if not same_token(x_internal_token, INTERNAL_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid internal token")

    existing = ddb_get_consistent(res.segment_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Segment not found")

    sub_key = existing.get("s3_subtitles_key", "")
    if res.subtitles_vtt:
        sub_key = f"subtitles/{res.segment_id}.vtt"
        s3.put_object(
            Bucket=S3_BUCKET,
            Key=sub_key,
            Body=res.subtitles_vtt.encode("utf-8"),
            ContentType="text/vtt",
        )

    visible_ms = int(time.time() * 1000)
    event_ts_ms = int(existing.get("event_ts_ms", visible_ms))
    latency_ms = max(0, visible_ms - event_ts_ms)
    mode = str(existing.get("mode", "cloud-only"))

    if res.audio_only:
        animals_dec = existing.get("animals_detected", [])
        relevant = bool(res.has_speech or len(animals_dec) > 0)
    else:
        animals_dec = json.loads(json.dumps([a.model_dump() for a in res.animals_detected]), parse_float=Decimal)
        relevant = res.has_relevant_event

    media_pending = (existing.get("media_status") == "PENDING")
    final_status = "PROCESSING" if media_pending else "COMPLETED"

    table.update_item(
        Key={"segment_id": res.segment_id},
        UpdateExpression=(
            "SET analysis=:a, #st=:st, #lang=:lg, has_speech=:hs, subtitles_vtt=:sv, "
            "s3_subtitles_key=:sk, animals_detected=:ad, has_relevant_event=:hr, "
            "cloud_ai_ms=:cm, cloud_visible_ts_ms=:cv, e2e_latency_ms=:el"
        ),
        ExpressionAttributeNames={"#lang": "language", "#st": "status"},
        ExpressionAttributeValues={
            ":a": res.analysis,
            ":st": final_status,
            ":lg": res.language,
            ":hs": res.has_speech,
            ":sv": res.subtitles_vtt,
            ":sk": sub_key,
            ":ad": animals_dec,
            ":hr": relevant,
            ":cm": res.cloud_ai_ms,
            ":cv": visible_ms,
            ":el": latency_ms,
        },
    )
    if final_status == "COMPLETED":
        E2E_LATENCY.labels(mode=mode).observe(latency_ms / 1000.0)
    return {"status": "updated", "segment_id": res.segment_id, "e2e_latency_ms": latency_ms}


def verify_read_auth(
    x_read_token: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    authorization: Optional[str] = Header(None),
):
    if same_token(x_read_token, READ_TOKEN) or same_token(x_admin_token, ADMIN_TOKEN):
        return
    if authorization and authorization.lower().startswith("basic "):
        try:
            password = base64.b64decode(authorization[6:], validate=True).decode("utf-8").partition(":")[2]
        except ValueError:
            password = ""
        if same_token(password, READ_TOKEN):
            return
    raise HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": 'Basic realm="VidP-Edge"'},
    )


@app.get("/api/segments", dependencies=[Depends(verify_read_auth)])
def list_segments():
    raw_items = []
    try:
        resp = table.scan()
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException" and AWS_ENDPOINT_URL:
            ensure_local_resources(max_tries=3)
            resp = table.scan()
        else:
            raise
    raw_items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        raw_items.extend(resp.get("Items", []))
    items = [_clean_decimals(i) for i in raw_items]
    items.sort(key=lambda x: x.get("cloud_visible_ts_ms", x.get("cloud_received_ts_ms", 0)), reverse=True)
    return {"items": items}


@app.delete("/api/segments")
def delete_all_segments(x_admin_token: Optional[str] = Header(None)):
    if not ENABLE_ADMIN or not same_token(x_admin_token, ADMIN_TOKEN):
        raise HTTPException(status_code=403, detail="Admin disabled or invalid admin token")
    resp = table.scan(ProjectionExpression="segment_id, s3_video_key, s3_thumb_key, s3_subtitles_key")
    items = list(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = table.scan(
            ProjectionExpression="segment_id, s3_video_key, s3_thumb_key, s3_subtitles_key",
            ExclusiveStartKey=resp["LastEvaluatedKey"],
        )
        items.extend(resp.get("Items", []))
    deleted = 0
    for item in items:
        for kfield in ("s3_video_key", "s3_thumb_key", "s3_subtitles_key"):
            skey = item.get(kfield)
            if skey:
                try:
                    s3.delete_object(Bucket=S3_BUCKET, Key=skey)
                except Exception:
                    pass
        table.delete_item(Key={"segment_id": item["segment_id"]})
        deleted += 1
    for p in CLOUD_QUEUE_DIR.iterdir():
        p.unlink(missing_ok=True)
    return {"deleted": deleted}


@app.get("/api/media/{key:path}", dependencies=[Depends(verify_read_auth)])
def get_media(key: str):
    if ".." in key or not ALLOWED_MEDIA_KEY_RE.match(key):
        raise HTTPException(status_code=400, detail="Invalid media key")
    try:
        obj = s3.get_object(Bucket=S3_BUCKET, Key=key)
    except ClientError:
        raise HTTPException(status_code=404, detail="Media not found")
    return StreamingResponse(
        obj["Body"],
        media_type=obj.get("ContentType", "application/octet-stream"),
        headers={"X-Content-Type-Options": "nosniff"},
    )
