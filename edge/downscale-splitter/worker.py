import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

INBOX = Path("/data/inbox")
PROCESSED = Path("/data/processed")
DONE = Path("/data/done")
FAILED = DONE / "failed"
POLICY_FILE = Path("/data/policy/target_height")
WAN_STATE_FILE = Path("/data/policy/wan_state.json")
DECISION_LOG = Path("/data/policy/policy_decisions.jsonl")
OFFLOAD_STATE_FILE = Path("/data/policy/offload_state")
OFFLOAD_LOW_MBPS = float(os.getenv("OFFLOAD_LOW_MBPS", "7.0"))
OFFLOAD_HIGH_MBPS = float(os.getenv("OFFLOAD_HIGH_MBPS", "9.0"))
OFFLOAD_MAX_BACKLOG = int(os.getenv("OFFLOAD_MAX_BACKLOG", "2"))

ALLOWED_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts"}
DEFAULT_HEIGHT = os.getenv("TARGET_HEIGHT", "360")
SEG_SECONDS = os.getenv("SEG_SECONDS", "10")
PIPELINE_MODE = os.getenv("PIPELINE_MODE", "adaptive-hybrid")
PIPELINE_VERSION = os.getenv("PIPELINE_VERSION", "1")
OFFLOAD_CPU_THRES = float(os.getenv("OFFLOAD_CPU_THRES", "80.0"))
WAN_STATE_MAX_AGE_S = float(os.getenv("WAN_STATE_MAX_AGE_S", "30"))
MAX_INPUT_MB = float(os.getenv("MAX_INPUT_MB", "500"))
FFMPEG_TIMEOUT_S = float(os.getenv("FFMPEG_TIMEOUT_S", "600"))
# Aucune lecture reseau, et pas de playlist/concat deguisee en video.
FFMPEG_INPUT_GUARD = ["-nostdin", "-protocol_whitelist", "file",
                      "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,image2,jpeg_pipe,wav"]

for d in (INBOX, PROCESSED, DONE, FAILED, POLICY_FILE.parent):
    d.mkdir(parents=True, exist_ok=True)

_cpu_prev = None


def read_cpu_pct() -> float:
    global _cpu_prev
    try:
        parts = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        vals = [int(x) for x in parts[:8]]
        curr = (sum(vals), vals[3] + vals[4])
        if _cpu_prev is None:
            _cpu_prev = curr
            time.sleep(0.15)
            parts2 = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
            vals2 = [int(x) for x in parts2[:8]]
            curr = (sum(vals2), vals2[3] + vals2[4])
        dt = max(1, curr[0] - _cpu_prev[0])
        di = curr[1] - _cpu_prev[1]
        _cpu_prev = curr
        return round((1.0 - di / dt) * 100.0, 1)
    except Exception:
        return 0.0


def read_wan_state() -> dict:
    if WAN_STATE_FILE.exists():
        try:
            return json.loads(WAN_STATE_FILE.read_text())
        except Exception:
            pass
    return {"wan_up": 1, "wan_bw_mbps": 50.0, "backlog": 0}


def should_offload_audio(
    cpu_pct: float,
    measured_mbps: float,
    bw_measured: bool,
    cloud_available: bool,
    backlog: int,
    prev_offload: bool,
) -> tuple[bool, str]:
    if not cloud_available:
        return False, "wan_down"
    if not bw_measured:
        return False, "bw_unmeasured"
    if backlog >= OFFLOAD_MAX_BACKLOG:
        return False, "backlog_high"
    if cpu_pct < OFFLOAD_CPU_THRES:
        return False, "cpu_below_thres"
    if measured_mbps >= OFFLOAD_HIGH_MBPS:
        return True, "bw_above_high"
    if measured_mbps <= OFFLOAD_LOW_MBPS:
        return False, "bw_below_low"
    return prev_offload, "hysteresis_hold"


def decide_offload_audio(has_wav: bool, cpu_pct: float) -> tuple[bool, dict]:
    if PIPELINE_MODE != "adaptive-hybrid" or not has_wav:
        return False, {"decision": "LOCAL", "reason": "mode_or_no_wav"}
    ws = read_wan_state()
    prev = OFFLOAD_STATE_FILE.exists() and OFFLOAD_STATE_FILE.read_text().strip() == "1"
    bw_measured = bool(ws.get("bw_measured", False))
    mbps = float(ws.get("wan_bw_mbps", 0.0))
    wan_up = int(ws.get("wan_up", 0)) == 1
    # Etat non rafraichi (sender arrete ou bloque) : traiter localement.
    if "ts" in ws and time.time() - float(ws["ts"]) > WAN_STATE_MAX_AGE_S:
        wan_up = False
    backlog = int(ws.get("backlog", 0))
    offload, reason = should_offload_audio(cpu_pct, mbps, bw_measured, wan_up, backlog, prev)
    atomic_write_text(OFFLOAD_STATE_FILE, "1" if offload else "0")
    return offload, {
        "ts": time.time(),
        "decision": "OFFLOAD_AUDIO" if offload else "LOCAL",
        "reason": reason,
        "prev_offload": prev,
        "cpu_pct": cpu_pct,
        **{k: v for k, v in ws.items() if k != "ts"},
    }

def is_h264_mp4(p: Path) -> bool:
    if p.suffix.lower() != ".mp4":
        return False
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(p)],
            text=True,
            timeout=5,
        ).strip().lower()
        return out == "h264"
    except Exception:
        return False


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def atomic_write_text(dest: Path, text: str):
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, dest)


def get_target_height() -> str:
    if PIPELINE_MODE == "adaptive-hybrid" and POLICY_FILE.exists():
        val = POLICY_FILE.read_text().strip()
        if val in ("360", "480"):
            return val
    return "480" if PIPELINE_MODE == "adaptive-hybrid" else DEFAULT_HEIGHT


def make_thumbnail(frames_dir: Path, out_thumb: Path) -> bool:
    frames = sorted(frames_dir.glob("f_*.jpg"))
    if not frames:
        return False
    mid = frames[len(frames) // 2]
    tmp_thumb = out_thumb.with_name(out_thumb.name + ".tmp.jpg")
    subprocess.run(
        ["ffmpeg", "-y", *FFMPEG_INPUT_GUARD, "-i", str(mid), "-vf", "scale='min(480,iw)':-2", "-q:v", "8", str(tmp_thumb)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=FFMPEG_TIMEOUT_S,
    )
    if tmp_thumb.exists() and tmp_thumb.stat().st_size > 0:
        os.replace(tmp_thumb, out_thumb)
        return True
    tmp_thumb.unlink(missing_ok=True)
    return False


def process_video(video_path: Path):
    # Verifier stabilite taille si copie non atomique
    s1 = video_path.stat().st_size
    time.sleep(0.3)
    if not video_path.exists() or video_path.stat().st_size != s1 or s1 == 0:
        return

    ingest_ts_ms = int(time.time() * 1000)
    if s1 > MAX_INPUT_MB * 1024 * 1024:
        shutil.move(str(video_path), str(FAILED / f"{ingest_ts_ms}_{video_path.name}"))
        raise RuntimeError(f"Fichier trop volumineux (> {MAX_INPUT_MB:.0f} Mo)")
    src_hash = sha256_file(video_path)
    work_dir = Path(f"/tmp/work_{src_hash}_{ingest_ts_ms}")
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_total_bytes = s1

    try:
        if PIPELINE_MODE == "cloud-only":
            res_label = "raw"
            codec_args = ["-c", "copy"] if is_h264_mp4(video_path) else ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "23", "-c:a", "aac"]
            cmd = [
                "ffmpeg", "-y", *FFMPEG_INPUT_GUARD, "-i", str(video_path),
                *codec_args, "-f", "segment", "-segment_time", SEG_SECONDS, "-reset_timestamps", "1",
                str(work_dir / "seg_%03d.mp4"),
            ]
        else:
            height = get_target_height()
            res_label = f"{height}p"
            cmd = [
                "ffmpeg", "-y", *FFMPEG_INPUT_GUARD, "-i", str(video_path),
                "-vf", f"scale=-2:{height}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "30", "-threads", "1",
                "-c:a", "aac", "-b:a", "64k",
                "-f", "segment", "-segment_time", SEG_SECONDS, "-reset_timestamps", "1",
                str(work_dir / "seg_%03d.mp4"),
            ]

        print(f"[splitter] {video_path.name} hash={src_hash} mode={PIPELINE_MODE} res={res_label}", flush=True)
        subprocess.run(cmd, check=True, timeout=FFMPEG_TIMEOUT_S)

        segs = sorted(work_dir.glob("seg_*.mp4"))
        if not segs:
            raise RuntimeError("Aucun segment produit par ffmpeg")
        raw_per_seg = raw_total_bytes // len(segs)

        for idx, seg in enumerate(segs):
            seg_id = f"{src_hash}-{PIPELINE_MODE}-v{PIPELINE_VERSION}-{idx:03d}"
            out_mp4 = PROCESSED / f"{seg_id}.mp4"
            out_wav = PROCESSED / f"{seg_id}.wav"
            out_thumb = PROCESSED / f"{seg_id}.thumb.jpg"
            frames_dir = PROCESSED / f"{seg_id}_frames"
            has_thumb = False
            skip_lang = False

            if PIPELINE_MODE != "cloud-only":
                frames_dir.mkdir(exist_ok=True)
                wav_tmp = PROCESSED / f"{seg_id}.tmp.wav"
                subprocess.run(
                    ["ffmpeg", "-y", *FFMPEG_INPUT_GUARD, "-i", str(seg), "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(wav_tmp)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=FFMPEG_TIMEOUT_S,
                )
                if wav_tmp.exists():
                    os.replace(wav_tmp, out_wav)

                subprocess.run(
                    ["ffmpeg", "-y", *FFMPEG_INPUT_GUARD, "-i", str(seg), "-vf", "fps=1", str(frames_dir / "f_%03d.jpg")],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=FFMPEG_TIMEOUT_S,
                )
                has_thumb = make_thumbnail(frames_dir, out_thumb)
                cpu_now = read_cpu_pct()
                skip_lang, dec_info = decide_offload_audio(out_wav.exists(), cpu_now)
                with open(DECISION_LOG, "a") as df:
                    df.write(json.dumps({"segment_id": seg_id, **dec_info}) + "\n")

            tmp_mp4 = PROCESSED / f"{seg_id}.tmp.mp4"
            shutil.move(str(seg), str(tmp_mp4))
            os.replace(tmp_mp4, out_mp4)

            manifest = {
                "segment_id": seg_id,
                "source_name": video_path.name,
                "resolution": res_label,
                "event_ts_ms": ingest_ts_ms,
                "raw_bytes": raw_per_seg,
                "skip_lang": skip_lang,
                "video_path": str(out_mp4),
                "thumb_path": str(out_thumb) if has_thumb else "",
                "wav_path": str(out_wav) if out_wav.exists() else "",
                "frames_dir": str(frames_dir) if frames_dir.exists() else "",
            }
            suffix = "ready.json" if PIPELINE_MODE == "cloud-only" else "split.json"
            atomic_write_text(PROCESSED / f"{seg_id}.{suffix}", json.dumps(manifest))

        shutil.move(str(video_path), str(DONE / f"{src_hash}_{ingest_ts_ms}_{video_path.name}"))
    except Exception:
        shutil.move(str(video_path), str(FAILED / f"{ingest_ts_ms}_{video_path.name}"))
        raise
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main_loop():
    while True:
        candidates = sorted(p for p in INBOX.iterdir() if p.is_file() and p.suffix.lower() in ALLOWED_EXTS)
        for f in candidates:
            try:
                process_video(f)
            except Exception as e:
                print(f"[splitter] Quarantaine {f.name} suite erreur: {e}", flush=True)
        time.sleep(0.5)


if __name__ == "__main__":
    main_loop()
