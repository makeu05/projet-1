#!/usr/bin/env python3
import argparse
import csv
import json
import os
import random
import shlex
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
PROM_URL = "http://localhost:9090/api/v1/query"
RAPL_URL = "http://localhost:9106/metrics"
EDGE_METRICS_URL = f"http://{VM_HOST.split('@')[-1]}:9105/metrics"
CLOUD_IP = os.getenv("VIDP_CLOUD_IP", "192.168.122.1")
CLOUD_PORT = 8082

if not ADMIN_TOKEN:
    raise RuntimeError("Definir VIDP_ADMIN_TOKEN (source .env)")


def prom_query(expr: str) -> float:
    url = f"{PROM_URL}?query={urllib.parse.quote(expr)}"
    try:
        data = json.loads(urllib.request.urlopen(url, timeout=3).read().decode())
        res = data["data"]["result"]
        return float(res[0]["value"][1]) if res else 0.0
    except Exception:
        return 0.0


def get_rapl_pkg_j() -> float:
    txt = urllib.request.urlopen(RAPL_URL, timeout=3).read().decode()
    for line in txt.splitlines():
        if line.startswith('vidp_rapl_energy_joules_total{domain="intel-rapl:0_package-0"}'):
            return float(line.split()[-1])
    return 0.0


def get_edge_counters() -> tuple[int, float, float]:
    txt = urllib.request.urlopen(EDGE_METRICS_URL, timeout=3).read().decode()
    backlog, sent_b, saved_b = 0, 0.0, 0.0
    for line in txt.splitlines():
        if line.startswith("vidp_edge_buffer_backlog "):
            backlog = int(float(line.split()[1]))
        elif line.startswith("vidp_edge_bytes_sent_total "):
            sent_b = float(line.split()[1])
        elif line.startswith("vidp_edge_wan_bytes_saved_total "):
            saved_b = float(line.split()[1])
    return backlog, sent_b, saved_b


def get_nft_wan() -> tuple[int, int]:
    out = subprocess.check_output(
        ["ssh", VM_HOST, "sudo /usr/sbin/nft -j list counter inet vidp wan_cloud"],
        text=True,
    )
    data = json.loads(out)
    for item in data.get("nftables", []):
        if "counter" in item:
            c = item["counter"]
            return int(c.get("bytes", 0)), int(c.get("packets", 0))
    return 0, 0


def get_sqlite_counts() -> tuple[int, int, int]:
    cmd = (
        "docker exec edge-buffer-sender python3 -c \""
        "import sqlite3, os; db='/data/buffer/buffer.db'; "
        "c=sqlite3.connect(db) if os.path.exists(db) else None; "
        "r=c.execute(\\\"SELECT COUNT(*), COALESCE(SUM(CASE WHEN media_status='SHED' THEN 1 ELSE 0 END),0), "
        "COALESCE(SUM(CASE WHEN meta_status IN ('REJECTED','FAILED','CONFLICT') OR media_status IN ('REJECTED','FAILED','CONFLICT') THEN 1 ELSE 0 END),0) FROM queue\\\").fetchone() if c else (0,0,0); "
        "print(r[0], r[1], r[2])\""
    )
    out = subprocess.check_output(["ssh", VM_HOST, cmd], text=True).strip().splitlines()[-1]
    a, b, f = out.split()
    return int(a), int(b), int(f)


def log_chrony(log_path: Path):
    host_c = subprocess.check_output(["chronyc", "tracking"], text=True)
    vm_c = subprocess.check_output(["ssh", VM_HOST, "chronyc tracking"], text=True)
    with open(log_path, "a") as f:
        f.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n[HOST]\n{host_c}\n[EDGE]\n{vm_c}\n")


def set_edge_mode(mode: str):
    subprocess.run(
        ["ssh", VM_HOST, f"sed -i 's/^PIPELINE_MODE=.*/PIPELINE_MODE={mode}/' /opt/vidp-edge/.env"],
        check=True,
    )
    subprocess.run(
        ["ssh", VM_HOST, "cd /opt/vidp-edge && docker compose up -d --pull never --no-build --force-recreate downscale-splitter buffer-sender"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(EDGE_METRICS_URL, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("edge-buffer-sender :9105 non pret apres 25s")


def reset_state():
    subprocess.run(["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_limit.sh reset {CLOUD_IP} {CLOUD_PORT}"], stderr=subprocess.DEVNULL)
    subprocess.run(["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_cut_2min.sh --restore {CLOUD_IP} {CLOUD_PORT}"], stderr=subprocess.DEVNULL)
    subprocess.run(
        [
            "ssh",
            VM_HOST,
            "docker exec edge-downscale-splitter sh -c 'rm -rf /data/inbox/* /data/processed/* /data/done/*.mp4 /data/done/failed/* /data/policy/*' && "
            "docker exec edge-buffer-sender sh -c 'rm -f /data/buffer/buffer.db* /data/buffer/clips/*'",
        ],
        check=True,
    )
    req = urllib.request.Request(API_URL, headers={"X-Admin-Token": ADMIN_TOKEN}, method="DELETE")
    urllib.request.urlopen(req, timeout=5)


def pick_suite() -> list[tuple[str, Path]]:
    suite = []
    for cat in ("animals_speech", "animals_only", "speech_only", "calm_empty"):
        vids = sorted((DATASET_DIR / cat).glob("*.mp4"))
        if vids:
            suite.append((cat, vids[0]))
    return suite


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo), 1)


def measure_idle_watts(samples: int = 10, window_s: float = 2.0) -> float:
    print(f"[bench] Mesure puissance idle RAPL hote ({samples}x{window_s}s, p20)...")
    watts = []
    for _ in range(samples):
        e0 = get_rapl_pkg_j()
        t0 = time.monotonic()
        time.sleep(window_s)
        e1 = get_rapl_pkg_j()
        watts.append(max(0.0, (e1 - e0) / max(0.1, time.monotonic() - t0)))
    watts.sort()
    p20 = watts[max(0, int(len(watts) * 0.2))]
    print(f"[bench] Echantillons idle (W): {[round(w, 2) for w in watts]} -> idle_p20={p20:.2f} W")
    return p20


def run_scenario(run_id: int, name: str, mode: str, suite: list[tuple[str, Path]], idle_w: float, wan_limit: int = 0, delay_ms: int = 0, loss_pct: int = 0, cut_sec: int = 0, stagger_sec: int = 10):
    print(f"\n=== RUN {run_id} | {name} (mode={mode}, tc={wan_limit}M/{delay_ms}ms/{loss_pct}%, cut={cut_sec}s, stagger={stagger_sec}s) ===")
    reset_state()
    set_edge_mode(mode)

    if wan_limit > 0:
        subprocess.run(
            ["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_limit.sh {wan_limit} {CLOUD_IP} {CLOUD_PORT} {delay_ms} {loss_pct}"],
            check=True,
        )

    nft_b0, nft_p0 = get_nft_wan()
    _, b_sent0, b_saved0 = get_edge_counters()
    e0 = get_rapl_pkg_j()
    t_start = time.monotonic()

    cut_proc = None
    cut_end_t = None
    if cut_sec > 0:
        cut_proc = subprocess.Popen(
            ["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_cut_2min.sh {CLOUD_IP} {CLOUD_PORT} {cut_sec}"]
        )
        cut_end_t = time.monotonic() + cut_sec
        time.sleep(2)

    for idx, (cat, vpath) in enumerate(suite):
        rname = f"r{run_id}__{name}__{cat}__{vpath.name}"
        subprocess.run(["scp", "-q", str(vpath), f"{VM_HOST}:/tmp/{rname}"], check=True)
        subprocess.run(["ssh", VM_HOST, f"mv {shlex.quote('/tmp/' + rname)} /opt/vidp-edge/data/inbox/"], check=True)
        if stagger_sec > 0 and idx < len(suite) - 1:
            time.sleep(stagger_sec)

    max_backlog = 0
    peak_wss = 0.0
    edge_cpu_samples = []
    cloud_cpu_samples = []
    recovery_s = 0.0
    drained_after_cut = False

    while True:
        pending_files = int(subprocess.check_output(
            ["ssh", VM_HOST, "docker exec edge-downscale-splitter sh -c 'find /data/inbox /data/processed -maxdepth 1 -type f | wc -l'"],
            text=True,
        ).strip())
        backlog, _, _ = get_edge_counters()
        max_backlog = max(max_backlog, backlog)
        peak_wss = max(peak_wss, prom_query('sum(container_memory_working_set_bytes{job="edge-cadvisor",name=~"edge-.*"})') / (1024 * 1024))
        edge_cpu_samples.append(prom_query('sum(rate(container_cpu_usage_seconds_total{job="edge-cadvisor",name=~"edge-.*"}[15s]))'))
        cloud_cpu_samples.append(prom_query('sum(rate(container_cpu_usage_seconds_total{job="cloud-cadvisor",name=~"vidp-cloud-.*"}[15s]))'))

        items_now = json.loads(urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Read-Token": READ_TOKEN}), timeout=10).read().decode())["items"]
        cloud_pending = sum(
            1 for it in items_now
            if it.get("analysis") in ("cloud-pending", "cloud-audio-pending") or it.get("status") == "PROCESSING"
        )

        cut_running = cut_proc is not None and cut_proc.poll() is None
        if cut_sec > 0 and not cut_running and not drained_after_cut and pending_files == 0 and backlog == 0 and cloud_pending == 0 and len(items_now) > 0:
            recovery_s = max(0.0, time.monotonic() - cut_end_t)
            drained_after_cut = True

        if not cut_running and pending_files == 0 and backlog == 0 and cloud_pending == 0 and len(items_now) > 0:
            break
        time.sleep(2)

    time.sleep(1)
    dt = time.monotonic() - t_start
    e1 = get_rapl_pkg_j()
    _, b_sent1, b_saved1 = get_edge_counters()
    nft_b1, nft_p1 = get_nft_wan()
    emitted, shed, failed_edge = get_sqlite_counts()

    if wan_limit > 0:
        subprocess.run(["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_limit.sh reset {CLOUD_IP} {CLOUD_PORT}"], check=True)

    items = json.loads(urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Read-Token": READ_TOKEN}), timeout=10).read().decode())["items"]
    visible = len(items)
    clips_sent = sum(1 for it in items if it.get("video_sent"))
    telemetry_only_cnt = sum(1 for it in items if it.get("payload_type") == "TELEMETRY_ONLY")
    offload_audio_cnt = sum(1 for it in items if it.get("payload_type") == "OFFLOAD_AUDIO")
    # Un segment deleste reste visible (metadonnees) : ne pas le deduire deux fois.
    lost = max(0, emitted - visible)

    e2e_lats = sorted([float(i.get("e2e_latency_ms", 0)) for i in items])

    edge_processing_lats = sorted([
        float(i["edge_done_ts_ms"]) - float(i["event_ts_ms"])
        for i in items
        if i.get("edge_done_ts_ms") is not None
        and i.get("event_ts_ms") is not None
        and float(i["edge_done_ts_ms"]) >= float(i["event_ts_ms"])
    ])

    edge_lats = sorted([
        float(i["edge_to_cloud_latency_ms"])
        for i in items
        if i.get("edge_to_cloud_latency_ms") is not None
    ])

    fs_lats = sorted([
        max(0.0, float(i.get("cloud_first_seen_ts_ms", i.get("cloud_visible_ts_ms", 0))) - float(i.get("event_ts_ms", 0)))
        for i in items
    ])
    res_set = sorted({str(i.get("resolution", "-")) for i in items})

    nft_mb = max(0.0, (nft_b1 - nft_b0) / (1024 * 1024))
    nft_pkts = max(0, nft_p1 - nft_p0)
    app_sent_mb = max(0.0, (b_sent1 - b_sent0) / (1024 * 1024))
    app_saved_mb = max(0.0, (b_saved1 - b_saved0) / (1024 * 1024))

    raw_j = max(0.0, e1 - e0)
    avg_watts = raw_j / max(1.0, dt)
    net_j = max(0.0, raw_j - idle_w * dt)
    avg_edge_cpu = sum(edge_cpu_samples) / max(1, len(edge_cpu_samples))
    avg_cloud_cpu = sum(cloud_cpu_samples) / max(1, len(cloud_cpu_samples))

    summary = {
        "run_id": run_id,
        "scenario": name,
        "mode": mode,
        "resolutions": "+".join(res_set),
        "emitted": emitted,
        "visible": visible,
        "clips_sent": clips_sent,
        "telemetry_only": telemetry_only_cnt,
        "offload_audio": offload_audio_cnt,
        "shed": shed,
        "failed_edge": failed_edge,
        "lost": lost,
        "first_seen_p50_ms": percentile(fs_lats, 0.50),
        "first_seen_p95_ms": percentile(fs_lats, 0.95),
        "p50_ms": percentile(e2e_lats, 0.50),
        "p95_ms": percentile(e2e_lats, 0.95),
        "p99_ms": percentile(e2e_lats, 0.99),
        "max_ms": round(max(e2e_lats) if e2e_lats else 0.0, 1),

        # Mesure complémentaire, traitement Edge terminé vers Cloud.
        "edge_to_cloud_p50_ms": percentile(edge_lats, 0.50),
        "edge_to_cloud_p95_ms": percentile(edge_lats, 0.95),
        "edge_to_cloud_max_ms": round(max(edge_lats) if edge_lats else 0.0, 1),
        "edge_to_cloud_samples": len(edge_lats),
        "edge_processing_p50_ms": percentile(edge_processing_lats, 0.50),
        "edge_processing_p95_ms": percentile(edge_processing_lats, 0.95),
        "edge_processing_max_ms": round(max(edge_processing_lats) if edge_processing_lats else 0.0, 1),
        "edge_processing_samples": len(edge_processing_lats),
        "nft_wan_mb": round(nft_mb, 3),
        "nft_wan_pkts": nft_pkts,
        "app_sent_mb": round(app_sent_mb, 3),
        "app_saved_mb": round(app_saved_mb, 3),
        "max_backlog": max_backlog,
        "recovery_s": round(recovery_s, 1),
        "peak_wss_mib": round(peak_wss, 1),
        "edge_cpu_cores": round(avg_edge_cpu, 3),
        "cloud_cpu_cores": round(avg_cloud_cpu, 3),
        "idle_watts": round(idle_w, 2),
        "host_rapl_raw_j": round(raw_j, 1),
        "host_rapl_watts": round(avg_watts, 2),
        "host_rapl_net_j": round(net_j, 1),
        "host_net_j_per_result": round(net_j / visible, 1) if visible else 0.0,
        # Une latence superieure a la duree du run signale un saut d'horloge : run a ecarter.
        "clock_suspect": bool(e2e_lats and e2e_lats[-1] > dt * 1000),
        "duration_s": round(dt, 1),
    }
    print(f"[result] {summary}")
    return summary, items


parser = argparse.ArgumentParser()
parser.add_argument("--reps", type=int, default=1, help="Repetitions par scenario (1 pour test, 3+ pour officiel)")
parser.add_argument("--seed", type=int, default=42)
args = parser.parse_args()

suite = pick_suite()
print("[bench] Suite retenue :", [(c, p.name) for c, p in suite])
log_chrony(OUT_DIR / "chrony_checks.log")
idle_w = measure_idle_watts(10, 2.0)
print(f"[bench] Puissance idle RAPL hote : {idle_w:.2f} W")

base_scenarios = [
    ("01_cloud_only_free", "cloud-only", 0, 0, 0, 0),
    ("02_cloud_only_5mbit", "cloud-only", 5, 20, 0, 0),
    ("03_edge_first_free", "edge-first", 0, 0, 0, 0),
    ("04_adaptive_free", "adaptive-hybrid", 0, 0, 0, 0),
    ("05_adaptive_5mbit_0pct", "adaptive-hybrid", 5, 20, 0, 0),
    ("08_edge_first_5mbit", "edge-first", 5, 20, 0, 0),
    ("06_adaptive_5mbit_1pct", "adaptive-hybrid", 5, 100, 1, 0),
    ("07_wan_cut_2min", "adaptive-hybrid", 0, 0, 0, 120),
]

rng = random.Random(args.seed)
summaries = []
raw_rows = []

try:
    for rep in range(1, args.reps + 1):
        order = list(base_scenarios)
        rng.shuffle(order)
        print(f"\n=== SERIE {rep}/{args.reps} (ordre aleatoire) ===")
        for sname, mode, wlim, dms, lpct, csec in order:
            summ, items = run_scenario(
                rep, sname, mode, suite, idle_w,
                wan_limit=wlim, delay_ms=dms, loss_pct=lpct, cut_sec=csec, stagger_sec=10,
            )
            summaries.append(summ)
            for it in items:
                fs_ms = max(0, int(it.get("cloud_first_seen_ts_ms", it.get("cloud_visible_ts_ms", 0))) - int(it.get("event_ts_ms", 0)))
                event_ts = it.get("event_ts_ms")
                edge_done_ts = it.get("edge_done_ts_ms")
                cloud_received_ts = it.get("cloud_received_ts_ms")

                edge_processing_ms = None
                if event_ts is not None and edge_done_ts is not None:
                    delta = float(edge_done_ts) - float(event_ts)
                    if delta >= 0:
                        edge_processing_ms = round(delta, 1)

                raw_rows.append({
                    "run_id": rep,
                    "scenario": sname,
                    "segment_id": it.get("segment_id"),
                    "source_name": it.get("source_name", ""),
                    "mode": it.get("mode"),
                    "payload_type": it.get("payload_type"),
                    "resolution": it.get("resolution"),
                    "analysis": it.get("analysis"),
                    "event_ts_ms": event_ts,
                    "edge_done_ts_ms": edge_done_ts,
                    "cloud_received_ts_ms": cloud_received_ts,
                    "first_seen_latency_ms": fs_ms,
                    "event_to_cloud_latency_ms": it.get(
                        "event_to_cloud_latency_ms",
                        it.get("e2e_latency_ms")
                    ),
                    "edge_processing_latency_ms": edge_processing_ms,
                    "edge_to_cloud_latency_ms": it.get("edge_to_cloud_latency_ms"),
                    "e2e_latency_ms": it.get("e2e_latency_ms"),
                    "language": it.get("language"),
                    "animals": ",".join(
                        a.get("label", "")
                        for a in it.get("animals_detected", [])
                    ),
                    "video_sent": it.get("video_sent"),
                })
finally:
    subprocess.run(["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_limit.sh reset {CLOUD_IP} {CLOUD_PORT}"], stderr=subprocess.DEVNULL)
    subprocess.run(["ssh", VM_HOST, f"sudo /usr/local/sbin/tc_cut_2min.sh --restore {CLOUD_IP} {CLOUD_PORT}"], stderr=subprocess.DEVNULL)
    set_edge_mode("adaptive-hybrid")
    if summaries:
        with open(OUT_DIR / "benchmark_summary_v2.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(summaries[0].keys()))
            w.writeheader()
            w.writerows(summaries)
    if raw_rows:
        with open(OUT_DIR / "benchmark_raw_segments_v2.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(raw_rows[0].keys()))
            w.writeheader()
            w.writerows(raw_rows)

print("\n=== BENCHMARK TERMINE : monitoring/benchmark_summary_v2.csv ===")
