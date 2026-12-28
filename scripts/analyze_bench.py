#!/usr/bin/env python3
"""Analyse statistique du benchmark VidP-Edge (stdlib uniquement)."""
import argparse, csv, random
from collections import defaultdict


def pct(vals, p):
    s = sorted(vals)
    if not s:
        return float("nan")
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def load(path, col):
    data = defaultdict(lambda: defaultdict(list))
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            run = r.get("run_id") or "single"
            data[r["scenario"]][run].append(float(r[col]))
    return data


def resample(runs, rng):
    keys = list(runs)
    if len(keys) > 1:
        out = []
        for _ in keys:
            out += runs[rng.choice(keys)]
        return out
    v = runs[keys[0]]
    return [rng.choice(v) for _ in v]


def boot(runs, stat, B=5000, seed=1):
    rng = random.Random(seed)
    xs = sorted(stat(resample(runs, rng)) for _ in range(B))
    return xs[int(0.025 * B)], xs[int(0.975 * B) - 1]


def boot_diff(ra, rb, stat, B=5000, seed=1):
    rng = random.Random(seed)
    xs = sorted(stat(resample(ra, rng)) - stat(resample(rb, rng)) for _ in range(B))
    return xs[int(0.025 * B)], xs[int(0.975 * B) - 1]


def flat(runs):
    return [x for v in runs.values() for x in v]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--col", default="e2e_latency_ms", help="Colonne de latence a analyser")
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"))
    a = ap.parse_args()
    d = load(a.csv, a.col)
    p50 = lambda v: pct(v, 0.5)
    print(f"Metrique : {a.col}")
    print(f"{'scenario':24}{'n':>4}{'p50 ms':>9}{'IC95 p50':>22}{'p95':>9}{'p99':>9}{'max':>9}")
    for sc in sorted(d):
        v = flat(d[sc])
        lo, hi = boot(d[sc], p50)
        print(f"{sc:24}{len(v):>4}{p50(v):>9.0f}{f'[{lo:.0f} ; {hi:.0f}]':>22}{pct(v,0.95):>9.0f}{pct(v,0.99):>9.0f}{max(v):>9.0f}")
    if a.compare:
        A, B = a.compare
        lo, hi = boot_diff(d[A], d[B], p50)
        print(f"\ndelta_p50 ({A} - {B}) = {p50(flat(d[A])) - p50(flat(d[B])):.0f} ms, IC95 [{lo:.0f} ; {hi:.0f}]")
        print("Difference significative" if lo > 0 or hi < 0 else "IC contient 0 : pas de preuve d'ecart")
