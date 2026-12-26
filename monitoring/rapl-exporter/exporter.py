import os
import time
from pathlib import Path
from prometheus_client import Counter, start_http_server

POWERCAP = Path("/powercap")
MAX_WATTS = float(os.getenv("MAX_PLAUSIBLE_WATTS", "250.0"))
ENERGY_COUNTER = Counter("vidp_rapl_energy_joules_total", "Energie physique Intel RAPL (Joules)", ["domain"])
RESET_COUNTER = Counter("vidp_rapl_resets_ignored_total", "Sauts ou resets RAPL ignores", ["domain"])

domains = {}
now0 = time.monotonic()
for energy_f in sorted(POWERCAP.rglob("energy_uj")):
    p = energy_f.parent
    if "mmio" in str(p):
        continue
    name_f = p / "name"
    max_f = p / "max_energy_range_uj"
    if name_f.exists():
        label = f"{p.name}_{name_f.read_text().strip()}"
        max_uj = int(max_f.read_text().strip()) if max_f.exists() else 2**32
        domains[label] = {
            "energy_f": energy_f,
            "max_uj": max_uj,
            "prev": int(energy_f.read_text().strip()),
            "prev_ts": now0,
        }

print(f"[rapl] Domaines detectes : {list(domains.keys())} (seuil={MAX_WATTS}W)", flush=True)
start_http_server(9106)

while True:
    time.sleep(1)
    now = time.monotonic()
    for label, d in domains.items():
        try:
            curr = int(d["energy_f"].read_text().strip())
            dt = max(0.1, now - d["prev_ts"])
            delta = curr - d["prev"]
            if delta < 0:
                delta += d["max_uj"]
            joules = delta / 1_000_000.0
            watts = joules / dt
            d["prev"] = curr
            d["prev_ts"] = now
            if watts > MAX_WATTS:
                RESET_COUNTER.labels(domain=label).inc()
                print(f"[rapl] Reset/spike ignore {label}: {watts:.1f} W sur {dt:.2f}s", flush=True)
                continue
            ENERGY_COUNTER.labels(domain=label).inc(joules)
        except Exception as e:
            print(f"[rapl] Erreur {label}: {e}", flush=True)
