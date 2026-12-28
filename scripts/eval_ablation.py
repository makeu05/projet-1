#!/usr/bin/env python3
"""Campagne d'ablation qualite/ressources VidP-Edge (480p full vs 480p frugal vs 360p frugal)."""
import csv
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

VM_HOST = os.getenv("VIDP_VM_HOST", "belva@192.168.122.32")
DATASET_DIR = Path.home() / "vidp-edge/dataset"
OUT_DIR = Path.home() / "vidp-edge/monitoring"
API_URL = "http://localhost:8082/api/segments"
ADMIN_TOKEN = os.getenv("VIDP_ADMIN_TOKEN") or os.getenv("ADMIN_TOKEN", "")
READ_TOKEN = os.getenv("VIDP_READ_TOKEN") or ADMIN_TOKEN
EDGE_METRICS_URL = f"http://{VM_HOST.split('@')[-1]}:9105/metrics"
RAPL_URL = "http://localhost:9106/metrics"
OVERRIDE_REMOTE = "/opt/vidp-edge/docker-compose.override.yml"

if not ADMIN_TOKEN:
    raise RuntimeError("Definir VIDP_ADMIN_TOKEN (source .env)")


def get_rapl_pkg_j() -> float:
    txt = urllib.request.urlopen(RAPL_URL, timeout=3).read().decode()
    for line in txt.splitlines():
        if line.startswith('vidp_rapl_energy_joules_total{domain="intel-rapl:0_package-0"}'):
            return float(line.split()[-1])
    return 0.0


def measure_idle_watts(samples: int = 8, window_s: float = 2.0) -> float:
    watts = []
    for _ in range(samples):
        e0 = get_rapl_pkg_j()
        t0 = time.monotonic()
        time.sleep(window_s)
        e1 = get_rapl_pkg_j()
        watts.append(max(0.0, (e1 - e0) / max(0.1, time.monotonic() - t0)))
    watts.sort()
    return watts[max(0, int(len(watts) * 0.2))]


def get_nft_wan() -> tuple[int, int]:
    out = subprocess.check_output(
        ["ssh", VM_HOST, "sudo /usr/sbin/nft -j list counter inet vidp wan_cloud"],
        text=True,
    )
    for item in json.loads(out).get("nftables", []):
        if "counter" in item:
            c = item["counter"]
            return int(c.get("bytes", 0)), int(c.get("packets", 0))
    return 0, 0


def get_edge_backlog() -> int:
    txt = urllib.request.urlopen(EDGE_METRICS_URL, timeout=3).read().decode()
    for line in txt.splitlines():
        if line.startswith("vidp_edge_buffer_backlog "):
            return int(float(line.split()[1]))
    return 0


def pick_suite() -> list[tuple[str, Path]]:
    suite = []
    for cat in ("animals_speech", "animals_only", "speech_only", "calm_empty"):
        vids = sorted((DATASET_DIR / cat).glob("*.mp4"))
        if vids:
            suite.append((cat, vids[0]))
    return suite


def percentile(vals: list[float], p: float) -> float:
    s = sorted(vals)
    if not s:
        return 0.0
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 1)


def wait_sender_ready():
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(EDGE_METRICS_URL, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("edge-buffer-sender :9105 non pret")


def apply_config(height: int, motion_thres: str, vad_filter: bool):
    override = f"""services:
  downscale-splitter:
    environment:
      - PIPELINE_MODE=edge-first
      - TARGET_HEIGHT={height}
  lang-subtitle:
    environment:
      - VAD_FILTER={'true' if vad_filter else 'false'}
  animal-detect:
    environment:
      - MOTION_THRES={motion_thres}
  buffer-sender:
    environment:
      - PIPELINE_MODE=edge-first
      - ANALYSIS_TIMEOUT_S=180
"""
    subprocess.run(
        ["ssh", VM_HOST, f"cat > {OVERRIDE_REMOTE}"],
        input=override, text=True, check=True,
    )
    subprocess.run(
        [
            "ssh", VM_HOST,
            "docker exec edge-downscale-splitter sh -c 'rm -rf /data/inbox/* /data/processed/* /data/done/*.mp4 /data/policy/*' && "
            "docker exec edge-buffer-sender sh -c 'rm -f /data/buffer/buffer.db* /data/buffer/clips/*' && "
            "cd /opt/vidp-edge && docker compose up -d --pull never --no-build --force-recreate downscale-splitter lang-subtitle animal-detect buffer-sender",
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    wait_sender_ready()
    time.sleep(2)


def restore_default():
    subprocess.run(
        [
            "ssh", VM_HOST,
            f"rm -f {OVERRIDE_REMOTE} && cd /opt/vidp-edge && docker compose up -d --pull never --no-build --force-recreate downscale-splitter lang-subtitle animal-detect buffer-sender",
        ],
        stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
    )
    wait_sender_ready()


def run_ablation_case(name: str, height: int, motion_thres: str, vad_filter: bool, suite: list[tuple[str, Path]], idle_w: float):
    print(f"\n=== ABLATION : {name} (height={height}p, motion={motion_thres}, vad={vad_filter}) ===", flush=True)
    urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Admin-Token": ADMIN_TOKEN}, method="DELETE"), timeout=5)
    apply_config(height, motion_thres, vad_filter)

    t_mark = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    nft_b0, nft_p0 = get_nft_wan()
    e0 = get_rapl_pkg_j()
    t0 = time.monotonic()

    for idx, (cat, vpath) in enumerate(suite):
        rname = f"{name}__{cat}__{vpath.name}"
        subprocess.run(["scp", "-q", str(vpath), f"{VM_HOST}:/tmp/{rname}"], check=True)
        subprocess.run(["ssh", VM_HOST, f"mv /tmp/{rname} /opt/vidp-edge/data/inbox/"], check=True)
        if idx < len(suite) - 1:
            time.sleep(10)

    while True:
        pending_raw = subprocess.check_output(
            ["ssh", VM_HOST, "docker exec edge-downscale-splitter sh -c \"find /data/inbox -maxdepth 1 -type f | wc -l; find /data/processed -maxdepth 1 \\( -name '*.split.json' -o -name '*.ready.json' \\) | wc -l\""],
            text=True,
        ).split()
        pending_files = sum(int(x) for x in pending_raw)
        backlog = get_edge_backlog()
        items_now = json.loads(urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Read-Token": READ_TOKEN}), timeout=10).read().decode())["items"]
        proc_cnt = sum(1 for it in items_now if it.get("status") == "PROCESSING")
        if pending_files == 0 and backlog == 0 and proc_cnt == 0 and len(items_now) > 0:
            break
        time.sleep(2)

    dt = time.monotonic() - t0
    e1 = get_rapl_pkg_j()
    nft_b1, nft_p1 = get_nft_wan()

    anim_logs = subprocess.check_output(
        ["ssh", VM_HOST, f"docker logs --since {t_mark} edge-animal-detect 2>&1"],
        text=True,
    )
    scanned, skipped = 0, 0
    for sc, sk in re.findall(r"\(scan=(\d+),\s*skip=(\d+)\)", anim_logs):
        scanned += int(sc)
        skipped += int(sk)

    items = json.loads(urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Read-Token": READ_TOKEN}), timeout=10).read().decode())["items"]
    lats = sorted(float(i.get("e2e_latency_ms", 0)) for i in items)
    raw_j = max(0.0, e1 - e0)
    net_j = max(0.0, raw_j - idle_w * dt)

    seg_map = {}
    for it in items:
        key = f"{it.get('source_name','').split('__', 2)[-1]}#{it['segment_id'].rsplit('-', 1)[-1]}"
        seg_map[key] = {
            "animals": sorted(a["label"] for a in it.get("animals_detected", [])),
            "has_speech": bool(it.get("has_speech", False)),
            "language": it.get("language", ""),
            "chars": len(it.get("subtitles_vtt", "")),
        }

    summary = {
        "case": name,
        "height": f"{height}p",
        "motion_thres": motion_thres,
        "vad_filter": vad_filter,
        "segments": len(items),
        "timeouts": sum(1 for i in items if i.get("analysis") == "timeout"),
        "frames_scanned": scanned,
        "frames_skipped": skipped,
        "skip_pct": round(skipped / max(1, scanned + skipped) * 100.0, 1),
        "p50_ms": percentile(lats, 0.50),
        "p95_ms": percentile(lats, 0.95),
        "max_ms": round(max(lats) if lats else 0.0, 1),
        "nft_wan_mb": round(max(0.0, (nft_b1 - nft_b0) / (1024 * 1024)), 3),
        "nft_wan_pkts": max(0, nft_p1 - nft_p0),
        "idle_watts": round(idle_w, 2),
        "host_rapl_raw_j": round(raw_j, 1),
        "host_rapl_net_j": round(net_j, 1),
        "duration_s": round(dt, 1),
    }
    print(f"[ablation] {summary}", flush=True)
    return summary, seg_map


suite = pick_suite()
print("[ablation] Suite :", [(c, p.name) for c, p in suite])
idle_w = measure_idle_watts()
print(f"[ablation] idle_p20={idle_w:.2f} W")

cases = [
    ("A_480p_full", 480, "0.0", False),
    ("B_480p_frugal", 480, "2.0", True),
    ("C_360p_frugal", 360, "2.0", True),
]

summaries = []
maps = {}
try:
    for cname, h, mt, vad in cases:
        s, smap = run_ablation_case(cname, h, mt, vad, suite, idle_w)
        summaries.append(s)
        maps[cname] = smap
finally:
    restore_default()

ref = maps["A_480p_full"]
for s in summaries:
    cur = maps[s["case"]]
    keys = sorted(set(ref) & set(cur))
    anim_match = sum(1 for k in keys if cur[k]["animals"] == ref[k]["animals"])
    lang_match = sum(1 for k in keys if cur[k]["language"] == ref[k]["language"])
    speech_match = sum(1 for k in keys if cur[k]["has_speech"] == ref[k]["has_speech"])
    s["compared_segs"] = len(keys)
    s["animal_match_pct"] = round(anim_match / max(1, len(keys)) * 100.0, 1)
    s["speech_match_pct"] = round(speech_match / max(1, len(keys)) * 100.0, 1)
    s["lang_match_pct"] = round(lang_match / max(1, len(keys)) * 100.0, 1)

with open(OUT_DIR / "ablation_summary.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(summaries[0].keys()))
    w.writeheader()
    w.writerows(summaries)

print("\n=== BILAN ABLATION QUALITE & ENERGIE (monitoring/ablation_summary.csv) ===")
for s in summaries:
    print(s)
print("\n=== DETAILS PAR SEGMENT ===")
for k in sorted(ref):
    line = " | ".join(f"{c}:anim={maps[c].get(k,{}).get('animals')},sp={maps[c].get(k,{}).get('has_speech')},lg={maps[c].get(k,{}).get('language')}" for c, *_ in cases)
    print(f"- {k} -> {line}")
