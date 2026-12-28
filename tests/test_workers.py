"""Dispatcher Cloud, splitter Edge, scripts reseau."""
import io
import json
import os
import subprocess
import time
import urllib.error
from pathlib import Path

import pytest

from conftest import ROOT, load_module


@pytest.fixture
def dispatcher(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_QUEUE_DIR", str(tmp_path / "q"))
    d = load_module("cloud/ai-worker/dispatcher.py", tmp_path, "vidp_dispatcher")
    real_sleep = time.sleep

    def fake_workers(_):
        for split in d.WORK_SHARED.glob("*.split.json"):
            seg = split.name.split(".")[0]
            (d.WORK_SHARED / f"{seg}.lang.json").write_text("{}")
            (d.WORK_SHARED / f"{seg}.anim.json").write_text("{}")
        real_sleep(0)

    monkeypatch.setattr(d.time, "sleep", fake_workers)
    return d


def api_down_then_up(monkeypatch, d):
    state = {"n": 0}

    def urlopen(req, timeout):
        state["n"] += 1
        if state["n"] == 1:
            raise urllib.error.URLError("API indisponible")
        return io.BytesIO(b"{}")

    monkeypatch.setattr(d.urllib.request, "urlopen", urlopen)
    return state


@pytest.mark.parametrize("audio_only", [True, False])
def test_dispatcher_retry_keeps_source_until_ack(dispatcher, monkeypatch, audio_only):
    d = dispatcher
    src = d.QUEUE_DIR / ("s.wav" if audio_only else "s.mp4")
    if audio_only:
        src.write_bytes(b"RIFF")
    else:
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64",
                        "-pix_fmt", "yuv420p", str(src)], check=True)
    task = d.QUEUE_DIR / "s.task.json"
    task.write_text(json.dumps({"segment_id": "s", "audio_only": audio_only,
                                "wav_path" if audio_only else "video_path": str(src)}))
    api = api_down_then_up(monkeypatch, d)
    with pytest.raises(urllib.error.URLError):
        d.process_task(task)
    assert src.exists(), "la source a ete supprimee avant l'accuse de reception"
    d.process_task(task)
    assert api["n"] == 2 and not task.exists() and not src.exists()


@pytest.fixture
def splitter(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_MODE", "adaptive-hybrid")
    return load_module("edge/downscale-splitter/worker.py", tmp_path, "vidp_splitter")


def wan(s, **kw):
    state = {"wan_up": 1, "bw_measured": True, "wan_bw_mbps": 30, "backlog": 0, **kw}
    s.WAN_STATE_FILE.write_text(json.dumps(state))


def test_offload_on_fresh_good_link(splitter):
    wan(splitter, ts=time.time())
    assert splitter.decide_offload_audio(True, 95.0)[0] is True


def test_no_offload_on_stale_wan_state(splitter):
    wan(splitter, ts=time.time() - 3600)
    assert splitter.decide_offload_audio(True, 95.0)[0] is False


@pytest.mark.parametrize("mbps,prev,expected", [(9.0, False, True), (7.0, True, False),
                                                (8.0, True, True), (8.0, False, False)])
def test_offload_hysteresis(splitter, mbps, prev, expected):
    assert splitter.should_offload_audio(90, mbps, True, True, 0, prev)[0] is expected


def test_malformed_video_is_quarantined(splitter):
    bad = splitter.INBOX / "bad.mp4"
    bad.write_bytes(b"pas une video" * 100)
    os.utime(bad, (time.time() - 60, time.time() - 60))
    with pytest.raises(Exception):
        splitter.process_video(bad)
    assert not bad.exists() and list(splitter.FAILED.iterdir())


def test_local_playlist_disguised_as_video_cannot_read_other_files(splitter, tmp_path):
    secret = tmp_path / "secret.ts"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64",
                    "-pix_fmt", "yuv420p", str(secret)], check=True)
    evil = splitter.INBOX / "evil.mp4"
    evil.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n{secret}\n#EXT-X-ENDLIST\n")
    os.utime(evil, (time.time() - 60, time.time() - 60))
    try:
        splitter.process_video(evil)
    except Exception:
        pass
    assert not list(splitter.PROCESSED.glob("*.split.json")), "le contenu d'un fichier tiers a ete ingere"


def test_tc_cut_script_rejects_shell_arithmetic_injection(tmp_path):
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for n in ("iptables", "systemctl", "systemd-run", "sleep"):
        (stubs / n).write_text("#!/bin/sh\nexit 0\n")
        (stubs / n).chmod(0o755)
    script = (ROOT / "scripts/tc_cut_2min.sh").read_text().replace("/usr/local/sbin/tc_cut_2min.sh", "true")
    (tmp_path / "cut.sh").write_text(script)
    marker = tmp_path / "pwned"
    subprocess.run(["bash", str(tmp_path / "cut.sh"), "10.0.0.1", "8082", f"CLOUD_PORT[$(touch {marker})]"],
                   env={"PATH": f"{stubs}:{os.environ['PATH']}"}, capture_output=True)
    assert not marker.exists(), "commande executee via l'argument DUREE"


@pytest.mark.parametrize("dockerfile", ["downscale-splitter", "lang-subtitle", "animal-detect", "buffer-sender"])
def test_images_own_their_volume_mount_point(dockerfile):
    """Un volume Docker neuf herite du proprietaire du dossier de l'image (UID 10001)."""
    text = (ROOT / "edge" / dockerfile / "Dockerfile").read_text()
    assert "chown 10001:10001 /data/processed" in text
