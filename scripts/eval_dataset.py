#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

DATASET_DIR = Path.home() / "vidp-edge/dataset"
VM_HOST = os.getenv("VIDP_VM_HOST", "belva@192.168.122.32")
API_URL = "http://localhost:8082/api/segments"
ADMIN_TOKEN = os.getenv("VIDP_ADMIN_TOKEN") or os.getenv("ADMIN_TOKEN", "")
READ_TOKEN = os.getenv("VIDP_READ_TOKEN") or ADMIN_TOKEN
EDGE_METRICS_URL = f"http://{VM_HOST.split('@')[-1]}:9105/metrics"
MAX_PER_CAT = int(sys.argv[1]) if len(sys.argv) > 1 else 2

if not ADMIN_TOKEN:
    raise RuntimeError("Definir VIDP_ADMIN_TOKEN (source .env)")

# 1. Vider Cloud + Edge proprement
req = urllib.request.Request(API_URL, headers={"X-Admin-Token": ADMIN_TOKEN}, method="DELETE")
urllib.request.urlopen(req, timeout=5)
subprocess.run(
    ["ssh", VM_HOST, "docker exec edge-buffer-sender sh -c 'rm -f /data/buffer/buffer.db* /data/buffer/clips/*' && cd /opt/vidp-edge && docker compose restart buffer-sender"],
    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
time.sleep(3)
print("[eval] Cloud et buffer Edge reinitialises.")

# 2. Envoyer jusqu'a MAX_PER_CAT videos par categorie
sent_count = 0
for cat_dir in sorted(DATASET_DIR.iterdir()):
    if not cat_dir.is_dir():
        continue
    videos = sorted(cat_dir.glob("*.mp4"))[:MAX_PER_CAT]
    for v in videos:
        remote_name = f"{cat_dir.name}__{v.name}"
        print(f"[eval] Envoi {cat_dir.name}/{v.name} -> {remote_name}")
        subprocess.run(["scp", "-q", str(v), f"{VM_HOST}:/tmp/{remote_name}"], check=True)
        subprocess.run(["ssh", VM_HOST, f"mv /tmp/{remote_name} /opt/vidp-edge/data/inbox/"], check=True)
        sent_count += 1

if sent_count == 0:
    print("[eval] Aucune video trouvee dans dataset/ !")
    sys.exit(1)

# 3. Attendre fin complete Edge + Cloud (y compris Voie 2 et OFFLOAD_AUDIO)
print(f"[eval] {sent_count} video(s) envoyee(s). Attente de fin de traitement...")
while True:
    pending_files = int(subprocess.check_output(
        ["ssh", VM_HOST, "docker exec edge-downscale-splitter sh -c 'find /data/inbox /data/processed -maxdepth 1 -type f | wc -l'"],
        text=True,
    ).strip())
    metrics_txt = urllib.request.urlopen(EDGE_METRICS_URL, timeout=5).read().decode()
    backlog = 0
    for line in metrics_txt.splitlines():
        if line.startswith("vidp_edge_buffer_backlog "):
            backlog = int(float(line.split()[1]))

    items_now = json.loads(urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Read-Token": READ_TOKEN}), timeout=10).read().decode())["items"]
    cloud_pending = sum(1 for it in items_now if it.get("analysis") in ("cloud-pending", "cloud-audio-pending") or it.get("status") == "PROCESSING")
    if pending_files == 0 and backlog == 0 and cloud_pending == 0 and len(items_now) > 0:
        break
    print(f"   ... en cours (fichiers={pending_files}, backlog={backlog}, cloud_proc={cloud_pending})")
    time.sleep(4)

items = json.loads(urllib.request.urlopen(urllib.request.Request(API_URL, headers={"X-Read-Token": READ_TOKEN}), timeout=10).read().decode())["items"]

stats = defaultdict(lambda: {"segs": 0, "with_animal": 0, "with_speech": 0, "video_sent": 0, "offload": 0, "langs": set(), "animals": set(), "lats": []})
for s in items:
    src = s.get("source_name") or s["segment_id"]
    cat = src.split("__")[0] if "__" in src else "unknown"
    st = stats[cat]
    st["segs"] += 1
    if s.get("animals_detected"):
        st["with_animal"] += 1
        for a in s["animals_detected"]:
            st["animals"].add(a["label"])
    if s.get("has_speech"):
        st["with_speech"] += 1
        if s.get("language"):
            st["langs"].add(s["language"])
    if s.get("video_sent"):
        st["video_sent"] += 1
    if s.get("payload_type") == "OFFLOAD_AUDIO":
        st["offload"] += 1
    st["lats"].append(s.get("e2e_latency_ms", 0))

print("\n=== BILAN EVALUATION DATASET V2 ===")
for cat, st in sorted(stats.items()):
    lats = sorted(st["lats"])
    p50 = lats[len(lats) // 2] if lats else 0
    p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0
    mx = max(lats) if lats else 0
    print(
        f"- {cat:15s} | segs={st['segs']:2d} | animaux={st['with_animal']:2d} {sorted(st['animals'])} "
        f"| parole={st['with_speech']:2d} {sorted(st['langs'])} | offload={st['offload']:2d} "
        f"| clips={st['video_sent']:2d}/{st['segs']:2d} | p50={p50}ms p95={p95}ms max={mx}ms"
    )
