# Expériences

## Statut des mesures

Les CSV de `monitoring/` proviennent du code d'origine (commit `b3e64da` et antérieurs). **Aucune campagne n'a été rejouée sur la version corrigée.** Les corrections changent le stockage des segments en cours (disque au lieu de tmpfs) et le gouverneur de résolution : les latences et l'énergie peuvent différer.

## Recalcul sur les données brutes existantes (p99 ajouté)

`python3 scripts/analyze_bench.py monitoring/benchmark_raw_segments_v2.csv`

| Scénario (n=50) | p50 ms | p95 ms | p99 ms | max ms |
|---|---:|---:|---:|---:|
| 01_cloud_only_free | 9522 | 18024 | 20939 | 22683 |
| 02_cloud_only_5mbit | 12250 | 21097 | 22484 | 22870 |
| 03_edge_first_free | 24860 | 38731 | 434849 | 434849 |
| 04_adaptive_free | 27792 | 43454 | 45617 | 47094 |
| 05_adaptive_5mbit_0pct | 23291 | 43369 | 45034 | 46290 |
| 06_adaptive_5mbit_1pct | 23118 | 44777 | 45831 | 46123 |
| 07_wan_cut_2min | 92249 | 122662 | 124481 | 124956 |
| 08_edge_first_5mbit | 23332 | 36986 | 37799 | 38037 |

Avec 50 valeurs, le p99 est presque le maximum : à présenter avec prudence.

## Anomalie de `03_edge_first_free`, run 3

- Les 8 « segments envoyés sur 10 » sont 8 clips vidéo ; les 2 autres sont en télémétrie seule. Les 10 sont visibles dans le Cloud : ce n'est pas une perte.
- Les 2 segments à 434 849 ms dépassent la durée totale du run (78,1 s, horloge monotone). La mesure RAPL du même run vaut 106 989 J (1 369 W).
- Hypothèse compatible avec les deux faits, **non prouvée** : mise en veille ou saut d'horloge de l'hôte. La latence utilise l'horloge murale, la durée l'horloge monotone.
- Le code actuel mesure toujours la latence avec l'horloge murale. Le script marque désormais ces essais (`clock_suspect`) ; l'exportateur RAPL écarte les sauts de plus de 250 W.

## Rejouer la campagne

```bash
export VIDP_VM_HOST=<user>@<IP_EDGE> VIDP_CLOUD_IP=<IP_CLOUD>
set -a; source .env; set +a
python3 scripts/run_benchmark.py --reps 5
python3 scripts/analyze_bench.py monitoring/benchmark_raw_segments_v2.csv
```

Attention : le script écrase les CSV existants (les copier avant) et a besoin de `~/vidp-edge/dataset/`, qui n'est pas dans le dépôt (`scripts/build_dataset.sh`). Le scénario 10 Mbit/s n'existe pas ; le sujet demande 5 ou 10.
