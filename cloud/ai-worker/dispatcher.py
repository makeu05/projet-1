import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

QUEUE_DIR = Path(os.getenv("CLOUD_QUEUE_DIR", "/cloud_queue"))
WORK_SHARED = Path("/data/processed")
API_RESULT_URL = os.getenv("API_RESULT_URL", "http://api-aggregator:8000/internal/cloud_result")
INTERNAL_TOKEN = os.getenv("INTERNAL_TOKEN", "")
FFMPEG_TIMEOUT_S = float(os.getenv("FFMPEG_TIMEOUT_S", "60"))
MAX_TASK_ATTEMPTS = int(os.getenv("MAX_TASK_ATTEMPTS", "3"))
FAILED_DIR = QUEUE_DIR / "failed"

QUEUE_DIR.mkdir(parents=True, exist_ok=True)
WORK_SHARED.mkdir(parents=True, exist_ok=True)


def atomic_write_text(dest: Path, text: str):
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, dest)


def run_ffmpeg(args: list[str]):
    """FFmpeg borne dans le temps, limite aux fichiers locaux. Code retour non verifie :
    un clip sans piste audio est un cas normal."""
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-protocol_whitelist", "file", *args],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=FFMPEG_TIMEOUT_S)


def post_result(body: dict):
    req = urllib.request.Request(
        API_RESULT_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Internal-Token": INTERNAL_TOKEN},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
    except urllib.error.HTTPError as e:
        if e.code != 404:  # 404 : segment supprime entre-temps, la tache est abandonnee
            raise


def process_task(task_file: Path):
    t0 = time.monotonic()
    task = json.loads(task_file.read_text())
    seg_id = task["segment_id"]
    audio_only = bool(task.get("audio_only", False))

    out_wav = WORK_SHARED / f"{seg_id}.wav"
    frames_dir = WORK_SHARED / f"{seg_id}_frames"
    split_file = WORK_SHARED / f"{seg_id}.split.json"
    lang_f = WORK_SHARED / f"{seg_id}.lang.json"
    anim_f = WORK_SHARED / f"{seg_id}.anim.json"

    timed_out = False
    if audio_only:
        src_wav = Path(task["wav_path"])
        tmp_wav = out_wav.with_name(out_wav.name + ".tmp")
        shutil.copy2(src_wav, tmp_wav)
        os.replace(tmp_wav, out_wav)
        atomic_write_text(split_file, json.dumps({
            "segment_id": seg_id,
            "wav_path": str(out_wav),
            "frames_dir": "",
            "skip_animal": True,
        }))
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline and not lang_f.exists():
            time.sleep(0.25)
        timed_out = not lang_f.exists()
    else:
        vpath = Path(task["video_path"])
        if not vpath.exists():
            raise FileNotFoundError(vpath)
        frames_dir.mkdir(exist_ok=True)
        tmp_wav = out_wav.with_name(out_wav.name + ".tmp")
        run_ffmpeg(["-i", str(vpath), "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "-f", "wav", str(tmp_wav)])
        if tmp_wav.exists():
            os.replace(tmp_wav, out_wav)
        run_ffmpeg(["-i", str(vpath), "-vf", "fps=1", str(frames_dir / "f_%03d.jpg")])
        atomic_write_text(split_file, json.dumps({
            "segment_id": seg_id,
            "wav_path": str(out_wav),
            "frames_dir": str(frames_dir),
        }))
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline and not (lang_f.exists() and anim_f.exists()):
            time.sleep(0.25)
        timed_out = not (lang_f.exists() and anim_f.exists())

    lang_res = json.loads(lang_f.read_text()) if lang_f.exists() else {}
    anim_res = json.loads(anim_f.read_text()) if (not audio_only and anim_f.exists()) else {}

    animals = anim_res.get("animals_detected", [])
    has_speech = bool(lang_res.get("has_speech", False))
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    post_result({
        "segment_id": seg_id,
        "audio_only": audio_only,
        "analysis": "cloud_timeout" if timed_out else "ok",
        "language": lang_res.get("language", ""),
        "has_speech": has_speech,
        "subtitles_vtt": lang_res.get("subtitles_vtt", ""),
        "animals_detected": animals,
        "has_relevant_event": bool(has_speech or animals or timed_out),
        "cloud_ai_ms": elapsed_ms,
    })

    print(f"[cloud-dispatcher] {seg_id} (audio_only={audio_only}, timeout={timed_out}) -> lang={lang_res.get('language','')} animals={animals} ({elapsed_ms} ms)", flush=True)

    # Retirer split_file d'abord pour empecher tout worker de demarrer dessus avant nettoyage
    split_file.unlink(missing_ok=True)
    if not timed_out:
        for p in (out_wav, lang_f, anim_f):
            p.unlink(missing_ok=True)
        shutil.rmtree(frames_dir, ignore_errors=True)
    # La source n'est supprimee qu'apres l'accuse de reception du resultat.
    Path(task["wav_path" if audio_only else "video_path"]).unlink(missing_ok=True)
    task_file.unlink(missing_ok=True)


def handle_failure(task_file: Path, error: Exception):
    """API injoignable : reessai illimite. Tache illisible : echec declare apres N essais."""
    if isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError)) and not (
            isinstance(error, urllib.error.HTTPError) and error.code in (400, 422)):
        return
    task = json.loads(task_file.read_text())
    task["attempts"] = int(task.get("attempts", 0)) + 1
    if task["attempts"] < MAX_TASK_ATTEMPTS:
        atomic_write_text(task_file, json.dumps(task))
        return
    post_result({"segment_id": task["segment_id"], "audio_only": bool(task.get("audio_only")),
                 "analysis": "cloud_failed", "has_relevant_event": True})
    FAILED_DIR.mkdir(exist_ok=True)
    os.replace(task_file, FAILED_DIR / task_file.name)


def main_loop():
    while True:
        for tf in sorted(QUEUE_DIR.glob("*.task.json")):
            try:
                process_task(tf)
            except Exception as e:
                print(f"[cloud-dispatcher] Erreur {tf.name}: {e}", flush=True)
                try:
                    handle_failure(tf, e)
                except Exception as e2:
                    print(f"[cloud-dispatcher] Echec non enregistre {tf.name}: {e2}", flush=True)
                time.sleep(1)
        time.sleep(0.3)


if __name__ == "__main__":
    print("[cloud-dispatcher] Pret (atomique + gestion timeout).", flush=True)
    main_loop()
