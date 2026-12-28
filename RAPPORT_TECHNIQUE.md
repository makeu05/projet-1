# Rapport Technique Final : VidP-Edge V2
## Pipeline Vidéo Hybride Adaptatif Edge-Cloud, Résilient, Durci et Frugal

* **Sujet :** Projet Cloud, Sujet 1 (VidP-Edge)
* **Dépôt Git :** `https://github.com/makeu05/projet-1`
* **Branche de rendu :** `main`
* **Date :** Décembre 2026

---

> **Note du 28/12/2026.** Les mesures de ce rapport ont été obtenues avec le code d'origine (commit `b3e64da` et antérieurs), **avant** les corrections décrites dans `CHANGELOG_CORRECTIONS.md`. Elles n'ont pas été rejouées sur la version corrigée.

## 1. Résumé exécutif

**VidP-Edge** est un système distribué Edge-Cloud de traitement vidéo conçu pour rester opérationnel sous contrainte WAN (`5 Mbit/s`, délai `100 ms`, perte `1 %`) ou coupure totale (`120 s`), tout en minimisant le trafic réseau, l'empreinte CPU/mémoire (`WSS`) et l'énergie matérielle.

Résultats vérifiés sur le banc reproductible (`8` scénarios × `5` répétitions randomisées = `40` runs, `400` segments du 23 décembre 2026, et campagne d'ablation qualité `1ffd63a`) :
* **Efficacité réseau (mesurée au noyau par `nftables postrouting`) :**
  * `03_edge_first_free (360p)` : **`1,746 Mo`** (`224` pkts) contre **`8,888 Mo`** (`3 438` pkts) en `02_cloud_only_5mbit` (**`-80,4 %` octets**, **`-93,5 %` paquets**).
  * `08_edge_first_5mbit (360p)` : **`1,772 Mo`** (`749` pkts), soit **`-80,1 %` octets** et **`-78,2 %` paquets** à débit identique.
  * `05_adaptive_5mbit_0pct (360p+480p)` : **`2,790 Mo`** (`1 122` pkts), soit **`-68,6 %` octets** et **`-67,4 %` paquets**.
* **Latence à `5 Mbit/s` :** le `cloud-only` reste environ deux fois plus rapide (`p50` `12,3 s` contre `23,3 s` en adaptatif, écart significatif à `95 %`). L'hybride réduit le volume envoyé **au prix de la latence**.
* **Résilience et intégrité :** `0` perte, `0` échec, `0` délestage sur les `400` segments. En coupure WAN de `120 s` (`07_wan_cut_2min`), `max_backlog = 18` et reprise médiane en **`12,1 s`**, avec envoi prioritaire Voie 1 (métadonnées et miniatures `< 25 Ko`) avant Voie 2 (`.mp4`). Résilience validée face à `SIGKILL` sous `5 Mbit/s` (`SQLITE_INTEGRITY: ok`, `4/4` segments), quarantaine des fichiers corrompus (`done/failed/`) et délestage disque atomique (`SHED` -> `COMPLETED / NONE / media_shed`).
* **Énergie (`Intel RAPL`) :**
  * À `5 Mbit/s`, les énergies nettes médianes sont `854 J` (adaptatif), `1 156 J` (`cloud-only`) et `1 560 J` (`edge-first`), mais la dispersion entre répétitions (`560` à `1 794 J`, plages qui se recouvrent) **ne permet pas de conclure** à une différence entre modes. Edge et Cloud partagent le même processeur physique.
  * En ablation (une seule répétition, `timeouts: 0`), `C_360p_frugal` évite `30 %` des inférences YOLO, avec un `p95` de `34,6 s` contre `81,4 s` et `829 J` nets contre `3 119 J`. Sur `10` segments, il s'accorde avec la référence `A` à `100 %` pour les animaux et à `90 %` pour la parole et la langue.

---

## 2. Architecture et choix techniques

* **Nœud Edge (`192.168.122.32`, VM KVM Ubuntu 24.04, `2 vCPU`, `4 Go RAM`) :** provisionné par Ansible (`deploy/edge.yml`). Quatre conteneurs applicatifs plafonnés à **`1,80 vCPU`** (`0.5 + 0.6 + 0.5 + 0.2`) laissant `0,20 vCPU` au noyau et aux sondes (`cadvisor 0.60.6`, `node-exporter`, `ebpf_exporter v2.4.2`). Volume `edge_tmpfs` (`256 Mio`) partagé sur `/data/processed` et persistance disque `/data/buffer/clips/` avec SQLite WAL (`PRAGMA synchronous=FULL`).
* **Pipeline frugal sans PyTorch :**
  1. `edge-downscale-splitter` (`0.5 CPU`, Alpine + FFmpeg) : multi-formats (`.mp4/.mkv/.mov/.avi/.webm/.ts`), vérification de stabilité d'écriture, quarantaine (`done/failed/`), décodage unique (`360p/480p`, `-preset veryfast -crf 30 -threads 1`, WAV `16 kHz` mono, `1 fps`, miniature `< 25 Ko`), ID déterministe SHA-256 et arbitrage `LOCAL` vs `OFFLOAD_AUDIO` (si CPU >= `80 %`, `wan_up == 1`, débit `>= 9 Mbit/s` pour activer, `<= 7 Mbit/s` pour désactiver, et backlog `< 2`).
  2. `edge-lang-subtitle` (`0.6 CPU`, 1 thread) : `faster-whisper 1.2.1` (`tiny`, `int8`, `local_files_only=True`, `/opt/hf_cache`), Silero VAD configurable (`VAD_FILTER`).
  3. `edge-animal-detect` (`0.5 CPU`, 1 thread) : `ONNX Runtime` + `yolov8n.onnx` (13 Mo), *letterbox* `9:16`, *motion skip* dynamique (`2.0` -> `3.5`), `CONF_THRES=0.50`.
  4. `edge-buffer-sender` (`0.2 CPU`) : gating bimodal (`Animal OU Parole`), micro-batching `TELEMETRY_ONLY` (`/api/segments/batch`), file à 2 voies (Voie 1 `JSON + .vtt + .thumb.jpg` ou `.wav` avant Voie 2 `.mp4`), vérification SQLite avant copie disque, backoff avec gigue, `MAX_ATTEMPTS=20`, `SHED` atomique, hystérésis `480p <-> 360p` (`LOW=6.0`, `HIGH=9.0`, cooldown `30 s`).
* **Plan Cloud (local Kali, portable AWS via `infra/` et `deploy/cloud.yml`) :** Nginx frontal (`:8082->8080`, `100M`, proxy `/api/`, TLS `443` sur EC2), `api-aggregator` (FastAPI lié à `127.0.0.1:8000` en local), S3 et DynamoDB (`Floci` local / services AWS managés), workers IA Cloud (`dispatcher`, `cloud-lang`, `cloud-animal`, **mêmes images que l'Edge**).
* **Justification Docker Compose + Ansible vs k3s :** sur une VM Edge de `2 vCPU / 4 Go`, éviter un plan de contrôle Kubernetes économise 400 à 600 Mo de RAM et conserve un ciblage direct `tc` / `iptables` / `nftables`.

---

## 3. Modèle de menace et sécurité

| Actif / Risque | Mesure appliquée et vérifiée |
| :--- | :--- |
| **Credentials AWS** | Zéro clé AWS sur l'Edge. IAM Instance Profile optionnel (IMDSv2 strict) ou clés limitées au Cloud. |
| **Authentification API** | `X-Node-Token` (support `NODE_TOKENS_JSON` par `node_id`), `X-Admin-Token` (`DELETE`), `X-Internal-Token` (`/internal/cloud_result`), lecture (`GET /api/segments`, `/api/media`) par `X-Read-Token` dédié (ou HTTP Basic avec `VIDP_READ_TOKEN`, ou `X-Admin-Token`), `hmac.compare_digest`. |
| **Validation & DoS** | Port `8000` lié à `127.0.0.1` (Edge -> `8000` retourne `000`), Pydantic `extra="forbid"` (`400` sur champ injecté), upload streaming borné (`100M` / `413`), whitelist S3 + `nosniff` (`404` sur traversal). |
| **Interface Web** | Échappement DOM strict (`esc()`) contre XSS stocké, CORS restreint. |
| **Privilèges système** | Conteneurs applicatifs en `UID 10001:10001` (`101:101` Nginx), `read_only: true`, `cap_drop: ["ALL"]`, `no-new-privileges: true` ; scripts `tc` dans `/usr/local/sbin/` (`root:root`, `0755`) avec `sudoers` restreint et filet `systemd-run`. |
| **Secrets & vulnérabilités** | `.env` et `.vault_pass` hors Git, `ansible-vault` Edge/Cloud, dépendances Python mises à niveau (voir `CHANGELOG_CORRECTIONS.md`). |

---

## 4. Protocole expérimental

* **Horloges et compteurs :** synchronisation `chrony` vérifiée (`System time < 5 ms`), comptage réseau noyau `nftables` (`table inet vidp`, `hook postrouting`, persistée via `vidp-nft-counter.service`), 7 programmes eBPF actifs (`kfree_skb_total`, `tcp_syn_backlog`, `tcp_window_clamps_total`, `timer_starts_total`), énergie physique hôte `Intel RAPL` (`idle_p20 = 5,80 W` sur 10 × 2 s ; garde-fou anti-reset `> 250 W` ajouté ensuite dans `monitoring/rapl-exporter/exporter.py`).
* **Suite reproductible (4 vidéos, 10 segments/run, `stagger = 10 s`) :** `sample_dog_fr.mp4`, `9HKrrfgTN5k.mp4`, `2UqIJlVQE7o.mp4`, `calm_forest_sim.mp4`.
* **Méthodologie :** `8` scénarios exécutés en ordre aléatoire entrelacé (`--reps 5`, soit `40` runs / `400` segments). Percentiles (`p50`, `p95`, `max`) et `IC95` calculés par bootstrap par répétition (`scripts/analyze_bench.py`, `B = 5000`).

---

## 5. Résultats expérimentaux

### 5.1 Campagne principale `--reps 5` (`n=50`/scénario, `lost=0`, `shed=0`, `fail=0`, `idle_p20=5,80 W`)

| Scénario | Résol. | `first_seen p50` [IC95] (ms) | `e2e p50` [IC95] (ms) | `e2e p95` / `max` (ms) | `nft` Mo | `nft` pkts | `offl` / `tel` | `WSS max` (MiB) | `eCPU` / `cCPU` | `RAPL net` méd [min;max] (J) | Reprise / Bklg |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `01_cloud_only_free` | `raw` | 1 148 [1 007;1 305] | 9 522 [8 149;11 262] | 18 024 / 22 683 | 8,735 | 347 | 0 / 0 | 699,2 | 0,23 / 1,13 | 1 218,7 [561;1 320] | 0 s / 0 |
| `02_cloud_only_5mbit` | `raw` | 4 161 [4 149;4 515] | 12 250 [11 426;13 744] | 21 097 / 22 870 | 8,888 | 3 438 | 0 / 0 | 698,0 | 0,20 / 1,08 | 1 155,5 [560;1 232] | 0 s / 0 |
| `03_edge_first_free` (brut `n=50`) | `360p` | 24 742 [23 243;26 562] | 24 860 [23 372;26 702] | 38 731 / 434 849* | **1,746** | **224** | 0 / 10 | 778,3 | 1,29 / 0,01 | 1 638,6 [1 502;106 536*] | 0 s / 2 |
| *`03_edge_first_free` (hors run 3, `n=40`)* | `360p` | *23 407* | *23 546* | *36 671 / 38 977* | *1,746* | *224* | *0 / 8* | *778,3* | *1,29 / 0,01* | *1 574,8 [1 502;1 663]* | *0 s / 2* |
| `04_adaptive_free` | `480p` | 26 126 [24 244;29 073] | 27 792 [26 444;29 332] | 43 454 / 47 094 | 3,262 | 298 | 20 / 7 | 893,3 | 0,95 / 0,11 | 905,3 [858;1 874] | 0 s / 4 |
| `05_adaptive_5mbit_0pct` | `360p+480p` | 22 908 [22 082;24 881] | 23 291 [22 495;25 204] | 43 369 / 46 290 | 2,790 | 1 122 | 11 / 10 | 788,9 | 1,01 / 0,08 | **854,2** [771;1 794] | 0 s / 2 |
| `06_adaptive_5mbit_1pct` | `360p+480p` | 22 546 [21 419;23 505] | 23 118 [22 050;24 201] | 44 777 / 46 123 | 2,813 | 1 127 | 10 / 10 | 824,8 | 1,00 / 0,09 | **857,7** [827;1 724] | 0 s / 2 |
| `07_wan_cut_2min` | `360p+480p` | 86 617 [84 918;87 500] | 92 249 [91 060;93 334] | 122 662 / 124 956 | 2,765 | 255 | 11 / 10 | 801,2 | 0,52 / 0,03 | 1 618,4 [1 094;2 626] | **12,1 s** / 18 |
| `08_edge_first_5mbit` | `360p` | 22 960 [19 665;25 021] | 23 332 [19 938;25 400] | 36 986 / 38 037 | **1,772** | **749** | 0 / 10 | 786,6 | 1,30 / 0,01 | 1 559,9 [803;1 754] | 0 s / 2 |

*\*Anomalie documentée et non effacée du CSV brut : sur `run_id=3` de `03_edge_first_free`, le compteur RAPL a subi un reset/saut matériel (`106 989,5 J` sur `78,1 s` = `1 369,26 W`, physiquement impossible sur CPU portable) accompagné d'un saut d'horloge murale de `434 849 ms` sur les 2 segments `TELEMETRY_ONLY`. Un garde-fou `> 250 W` a été ajouté ensuite dans `monitoring/rapl-exporter/exporter.py`.*

**Tests bootstrap significatifs (`analyze_bench.py --compare`, `n=50`) :**
* `02_cloud_only_5mbit - 08_edge_first_5mbit` : `-11 082 ms`, `IC95 [-13 528 ; -7 711]` (significatif : `cloud-only` est plus rapide).
* `02_cloud_only_5mbit - 05_adaptive_5mbit_0pct` : `-11 042 ms`, `IC95 [-13 332 ; -9 244]` (significatif : `cloud-only` est plus rapide).
* `08_edge_first_5mbit - 05_adaptive_5mbit_0pct` : `+41 ms`, `IC95 [-3 672 ; 2 428]` (pas de preuve d'écart en latence). `edge-first` envoie `36,5 %` d'octets en moins ; la différence d'énergie n'est pas concluante.
* `04_adaptive_free - 03_edge_first_free` : `+2 932 ms`, `IC95 [392 ; 5 735]` (significatif).

### 5.2 Campagne d'ablation qualité et énergie (`monitoring/ablation_summary.csv`, `idle_p20 = 10,56 W`, `timeouts = 0`)

| Cas | Résol. | `motion` / `VAD` | Frames `scan` / `skip` | `p50` / `p95` / `max` (ms) | `nft` Mo / pkts | `RAPL brut` / `net` (J) | Durée | Accord animaux / parole / langue |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `A_480p_full` | `480p` | `0.0` / `False` | 100 / 0 (0,0 %) | 53 201 / 81 371 / 82 575 | 2,325 / 249 | 4 424,5 / 3 119,1 | 123,6 s | Référence (1 hallucination) |
| `B_480p_frugal` | `480p` | `2.0` / `True` | 70 / 30 (30,0 %) | 29 873 / 42 162 / 43 359 | 2,304 / 237 | 1 556,4 / **723,8 (-76,8 %)** | 78,8 s | **100 %** / 90 %* / 90 %* |
| `C_360p_frugal` | `360p` | `2.0` / `True` | 70 / 30 (30,0 %) | **21 905 / 34 561 / 35 769** | **1,747 / 230** | **1 472,3** / 829,3 (-73,4 %) | **60,9 s** | **100 %** / 90 %* / 90 %* |

*\*Le seul écart est `calm_forest_sim.mp4#000` : sans VAD, `A` détecte de la parole (`en`) sur une piste silencieuse (`anullsrc`), pas `B` ni `C`. Aucune annotation manuelle de vérité terrain n'a été faite sur l'ensemble du dataset : les pourcentages mesurent l'accord avec `A`, pas la justesse.*

---

## 6. Limites et risques résiduels

1. **Asymétrie CPU Cloud vs Edge dans le banc local :** les workers IA Cloud sur Kali totalisent `3,5 vCPU` contre `1,80 vCPU` sur la VM Edge, favorisant la latence `cloud-only` sur de petites vidéos déjà compressées (`8,9 Mo`) à `5 Mbit/s`.
2. **Mesure RAPL sur hôte partagé :** le compteur package inclut Edge VM, Cloud local et OS hôte (expliquant la variance observée et le reset matériel sur `run_id=3`). Une mesure sur matériel Edge nu isolerait strictement l'énergie Edge.
3. **Émulation Cloud locale (`Floci`) et IaC :** `infra/` (Terraform) et `deploy/cloud.yml` passent `terraform validate` et `ansible-playbook --syntax-check`, mais n'ont pas encore été exécutés sur un compte AWS actif.
4. **Délestage `SHED` :** le Cloud est notifié par une file persistante (`/api/segments/{id}/shed`), y compris si l'accusé de la Voie 1 a été perdu.
5. **Vulnérabilités d'images de base amont :** les dépendances Python ne présentent plus d'avis connu selon `pip-audit` au 28/12/2026, mais des CVE OS amont persistent dans `debian:13` (`64 HIGH, 0 CRITICAL` sur `api-aggregator`) et `ffmpeg 8.1.3-r0` Alpine (`CVE-2026-135736` CRITICAL).
6. **Horodatage `ingest_segment` :** le diff du 23 déc. place `event_to_cloud_ms` juste avant les uploads S3/DDB ; en production, la visibilité finale reste mesurée après persistance durable dans Voie 2 et `cloud_result`.
7. **Transport HTTP en local :** la séparation des rôles (lecture `VIDP_READ_TOKEN` vs admin `VIDP_ADMIN_TOKEN`) est appliquée, mais en local les jetons transitent en HTTP clair (TLS 1.2/1.3 uniquement dans le déploiement EC2 `deploy/cloud.yml`, à compléter par `READ_TOKEN` lors de la bascule AWS).
