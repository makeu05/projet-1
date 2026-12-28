# Audit technique VidP-Edge

**NexCQISolutions LLC · DATA. QUALITY. IMPACT.**

| Contrôle du document | |
|---|---|
| Document code | VIDP-AUD-001 |
| Title | Audit technique VidP-Edge |
| Version | 1.0 |
| Status | Brouillon à relire |
| Effective date | À renseigner |
| Owner | À renseigner |
| Author | Claude (assistant IA) |
| Approver | À renseigner |
| Classification | À renseigner |
| Supersedes | Aucun |
| Catalogue of record | INDEX-001 Document Library Index |

## Contents

- Section 01 · Sources et périmètre
- Section 02 · Inventaire et architecture
- Section 03 · Exigences du sujet
- Section 04 · Vulnérabilités
- Section 05 · Défauts de fiabilité
- Section 06 · Dépendances
- Section 07 · Anomalies historiques
- Section 08 · Risques résiduels et recommandations
- Section 09 · Fiches de correction

## Section 01 · Sources et périmètre

| Source | État |
|---|---|
| Sujet de l'enseignant (PDF, 12 pages) | Lu en entier (texte) |
| Dépôt `github.com/makeu05/projet-1` | Cloné ; branches, historique et tags examinés par Git |
| Archive ZIP | Non utilisée, à votre demande : le dépôt sert de base |
| Pages web GitHub (tickets, discussions, descriptions des PR) | Non consultées |

**Branches.** `main` (`b3e64da`, 28/12/2026 09:51) et `fix/p0-reliability` (`3225f54`, 27/12/2026). La seconde est un ancêtre strict de la première : elle ne contient rien qui manque à `main`, qui a 3 commits d'avance (jeton de lecture dédié, notification SHED persistante et hystérésis à froid, mesure E2E après persistance, SBOM). Aucun tag, deux fusions de PR (#1, #2). **Base de correction : `main` à `b3e64da`.**

## Section 02 · Inventaire et architecture

| Dossier | Contenu |
|---|---|
| `edge/` | 4 services (splitter, lang-subtitle, animal-detect, buffer-sender), modèle `yolov8n.onnx` |
| `cloud/` | API FastAPI, dispatcher IA, tableau de bord nginx |
| `deploy/`, `infra/` | Ansible (Edge, Cloud), Terraform AWS |
| `monitoring/` | Prometheus, Grafana, exportateur RAPL, CSV et journaux de mesure |
| `scripts/` | Coupure et bridage `tc`, benchmark, ablation, évaluation, dataset |
| `docs/` | Scans Trivy et SBOM |
| `demo/` | `sample.mp4` (40 s) |

L'architecture ci-dessous reflète le code livré ; le détail est dans `ARCHITECTURE.md`.

```mermaid
flowchart LR
  subgraph EDGE["Noeud Edge (VM, Docker Compose, Ansible)"]
    IN["data/inbox"] --> SPL["downscale-splitter<br/>FFmpeg : segments, WAV, 1 image/s"]
    SPL --> W["volume edge_work (disque)"]
    W --> LANG["lang-subtitle<br/>faster-whisper"]
    W --> ANI["animal-detect<br/>YOLOv8n ONNX"]
    LANG --> SND["buffer-sender<br/>SQLite + clips + outbox SHED"]
    ANI --> SND
  end
  SND -- "1. JSON + miniature (+WAV)<br/>2. MP4<br/>shed, lots de télémétrie" --> NGX
  subgraph CLOUD["Plan Cloud (PC local ou EC2)"]
    NGX["web-viewer (nginx)"] --> API["api-aggregator (FastAPI)"]
    API --> S3[(S3 / Floci)]
    API --> DDB[(DynamoDB / Floci)]
    API -- "volume cloud_tasks (disque)" --> DSP["cloud-ai-dispatcher"]
    DSP --> CW["cloud-lang / cloud-animal"]
    CW --> DSP -- "/internal/cloud_result" --> API
  end
  PROM[Prometheus] --> GRAF[Grafana]
  PROM -.-> SND
  PROM -.-> API
```

 Constats d'inventaire : `monitoring/grafana-dashboard-vidp.json` est un doublon inutilisé du tableau de bord provisionné ; le dataset des benchmarks est absent du dépôt ; il n'y avait aucun test automatisé ni intégration continue.

## Section 03 · Exigences du sujet

| Exigence | État après correction |
|---|---|
| Cloud-only, edge-first, hybride adaptatif | Implémentés, exécutés de bout en bout (Whisper simulé) |
| Coupure WAN de 2 min | Script présent ; coupure simulée testée ici sur quelques secondes, pas avec `iptables` |
| Débit 5 ou 10 Mbit/s | 5 Mbit/s scripté et mesuré auparavant ; 10 Mbit/s non fait |
| p50, p95, **p99** | p99 absent à l'origine, ajouté et recalculé sur les anciennes données |
| Octets WAN et volume évité | Présents (`nftables`, compteurs applicatifs approximatifs) |
| Pertes, backlog, reprise | Présents ; formule des pertes corrigée |
| WSS, CPU, énergie par résultat utile | WSS et CPU présents ; énergie par résultat ajoutée au script, pas encore mesurée |
| Ansible et Terraform | Présents ; jamais appliqués sur AWS |
| eBPF, Prometheus, Grafana | Présents dans la configuration ; non démarrés pendant l'audit |
| Métriques, logs **et traces** | Traces absentes ; journaux non centralisés |
| Mode déconnecté, file locale, déduplication | Présents et testés |
| Identité des noeuds, secrets externes, moindre privilège, **images vérifiées** | Jeton partagé ; secrets externes ; images ni épinglées ni signées |
| Rapport : modèle de menace, données brutes, intervalles, limites | Présents dans `RAPPORT_TECHNIQUE.md` |
| Redéploiement sur adresses fournies | Facilité par `scripts/set_ips.sh` |

## Section 04 · Vulnérabilités

Gravité selon l'accès nécessaire et l'impact dans ce laboratoire. Aucun score CVSS n'est attribué : il supposerait un contexte d'exposition non établi. Aucun défaut n'est classé CRITICAL : F-01 provoque une perte définitive de vidéo, mais seulement si l'API s'arrête dans une fenêtre étroite, d'où HIGH.

| ID | Gravité | Nature | Emplacement (code d'origine) | Constat et conséquence | Correction | Preuve |
|---|---|---|---|---|---|---|
| V-01 | HIGH | Confirmée (configuration) | `docker-compose.local.yml:6` | Floci publié sur `0.0.0.0:4566` avec identifiants `test` : lecture et suppression de toutes les données depuis le LAN | Lié à `127.0.0.1` | Lecture de configuration |
| V-02 | MEDIUM | Confirmée (exécutée) | `scripts/tc_cut_2min.sh:27` | L'argument durée, évalué dans `$(( ))`, exécute une commande en root via `sudo`. Gravité limitée car l'utilisateur est déjà dans le groupe `docker` | Validation des arguments | Test d'injection |
| V-03 | MEDIUM | Confirmée | `cloud/api-aggregator/app.py:214-228` | Le multipart est reçu et stocké avant le contrôle du jeton : saturation possible par un anonyme | Filtre avant lecture du corps | 2 tests |
| V-04 | MEDIUM | Confirmée (pip-audit) | `requirements.txt` (API, sender) | Voir Section 06 | Mise à niveau | pip-audit |
| V-05 | MEDIUM | Confirmée (configuration) | Compose `:22`, `:59` ; `deploy/edge.yml` | cAdvisor privilégié, Prometheus, Grafana, RAPL et métriques Edge écoutent sur toutes les interfaces | Liaison `127.0.0.1` ou IP Edge | Lecture de configuration |
| V-06 | LOW | Confirmée | `app.py:361, 598` | Message d'erreur AWS renvoyé au client | Message générique | Test |
| V-07 | LOW | Confirmée | `app.py:135` | `mode` libre utilisé comme étiquette Prometheus : cardinalité non bornée par un noeud authentifié | Énumération | Test |
| V-08 | LOW | Défaut de conception | `deploy/edge.yml:211` | Jeton noeud transmis au splitter, qui n'en a pas besoin | Variable retirée | Lecture |
| V-09 | LOW | Faiblesse potentielle | `worker.py:194`, `dispatcher.py:58-64` | FFmpeg sans délai ni restriction de format : une vidéo piégée peut bloquer le service. Aucune lecture de fichier tiers n'a été démontrée (FFmpeg bloquait déjà le cas testé) | Délai, liste blanche, taille maximale | Tests |

**Secrets.** `gitleaks 8.21.2` sur 25 commits : 1 alerte, faux positif (noms de variables dans `index.html`). Les fichiers `vault.yml` sont chiffrés dans tous les commits trouvés. La robustesse du mot de passe Vault n'est pas vérifiable.

## Section 05 · Défauts de fiabilité

| ID | Gravité | Emplacement (origine) | Comportement et conséquence | Preuve |
|---|---|---|---|---|
| F-01 | HIGH | `app.py:343-373` | Arrêt entre l'écriture DynamoDB et la tâche : le rejeu répond « doublon », l'Edge supprime la vidéo, segment bloqué | Test |
| F-02 | HIGH | Compose `:186`, `cloud.yml:351` | File des tâches Cloud en tmpfs : perdue au redémarrage de la machine | Configuration (redémarrage non exécuté) |
| F-03 | HIGH | Compose, service `floci` | Stockage en mémoire par défaut selon la documentation Floci : métadonnées et médias perdus au redémarrage | Configuration et documentation (non exécuté) |
| F-04 | HIGH | `dispatcher.py:43, 77` | Source supprimée avant l'accusé de réception : une tâche audio échoue ensuite sans fin | 2 tests |
| F-05 | HIGH | `sender.py:394-398` | Après 20 réponses 5xx : FAILED et clip supprimé | Test |
| F-06 | HIGH | `sender.py:436, 542, 635` | Un 401 ou 403 (jeton mal configuré) rejette définitivement | Tests |
| F-07 | MEDIUM | `sender.py:256` | Accusé perdu puis délestage : le Cloud n'est jamais prévenu | Test |
| F-08 | MEDIUM | `sender.py:135` | Arrêt entre déplacement du fichier et insertion SQLite : média perdu | Test |
| F-09 | MEDIUM | `sender.py:465` | Conflits d'un lot marqués envoyés | Test |
| F-10 | MEDIUM | `app.py:455, 640` | Résultat IA et upload média entrelacés : `PROCESSING` définitif | Test |
| F-11 | MEDIUM | `app.py:607` | Résultat Cloud rejoué : latence E2E allongée et comptée deux fois | Test |
| F-12 | MEDIUM | `app.py:240` | Déport sans audio, ou cloud-only sans vidéo : attente sans fin | 2 tests |
| F-13 | MEDIUM | `edge.yml:221, 385` | Segments en analyse dans un tmpfs, volume supprimé à chaque déploiement | Configuration |
| F-14 | MEDIUM | `worker.py:54` | État WAN non daté : déport possible sur une information périmée | Test |
| F-15 | MEDIUM | `sender.py:717, 722` | Gouverneur évalué deux fois par itération : hystérésis sans effet | Test |
| F-16 | MEDIUM | `sender.py:594` | Une métadonnée en attente de réessai bloque toutes les vidéos | Test |
| F-17 | MEDIUM | `sender.py:275, 334` | Nom de fichier de plus de 128 caractères : refusé par l'API | Test |
| F-18 | MEDIUM | `edge.yml:349` | Images existantes jamais reconstruites : les mises à jour de dépendances ne sont pas appliquées | Lecture |
| F-19 | LOW | `edge.yml:167` | `cloud_ca_src` non défini : déploiement HTTPS en échec | Lecture |
| F-20 | LOW | `run_benchmark.py:244` | Pertes calculées en déduisant deux fois les délestés | Lecture |
| F-21 | LOW | Compose `:70` | `/tmp` de 64 Mo pour une limite d'envoi de 100 Mo | Configuration |

## Section 06 · Dépendances

| Identifiant | Composant | Version installée | Versions vulnérables | Version corrigée | Pertinence |
|---|---|---|---|---|---|
| CVE-2025-54121 | starlette | 0.41.3 | antérieures à 0.47.2 | 0.47.2 | Oui : envoi multipart volumineux bloquant la boucle |
| CVE-2025-62727 | starlette | 0.41.3 | antérieures à 0.49.1 | 0.49.1 | Non : `FileResponse` non utilisé |
| CVE-2026-48710 | starlette | 0.41.3 | antérieures à 1.0.1 | 1.0.1 | Non démontrée : `request.url` non utilisé à l'origine |
| CVE-2026-48818 | starlette | 0.41.3 | antérieures à 1.1.0 | 1.1.0 | Non : `StaticFiles` sous Windows |
| CVE-2026-48817 | starlette | 0.41.3 | antérieures à 1.1.0 | 1.1.0 | Non : `HTTPEndpoint` non utilisé |
| CVE-2026-54282 | starlette | 0.41.3 | antérieures à 1.3.0 | 1.3.0 | Non : chemin via `request.url` |
| CVE-2026-54283 | starlette | 0.41.3 | antérieures à 1.3.1 | 1.3.1 | Oui : limites des formulaires sur les routes d'envoi |
| CVE-2026-53540 | python-multipart | 0.0.30 | antérieures à 0.0.31 | 0.0.31 | Peu probable : `parse_form()` non appelé |
| CVE-2024-47081 | requests | 2.32.3 | antérieures à 2.32.4 | 2.32.4 | Faible : fuite `.netrc`, URL issue de la configuration |
| CVE-2026-25645 | requests | 2.32.3 | antérieures à 2.33.0 | 2.33.0 | Non : `extract_zipped_paths` non utilisé |

Versions livrées : fastapi 0.169.1 (starlette 1.11.2), python-multipart 0.0.32, requests 2.34.2. Après mise à niveau, pip-audit ne signale aucun avis connu sur les 5 fichiers `requirements.txt` (28/12/2026). Les plages indiquées sont déduites de la première version corrigée signalée par pip-audit.

**Images système.** Impossible de les reconstruire ici (registre bloqué). Les scans présents dans le dépôt (antérieurs) signalent notamment 9 CRITICAL et 178 HIGH sur `downscale-splitter` ; je ne les ai pas vérifiés.

## Section 07 · Anomalies historiques

Voir `EXPERIMENTS.md`. Les « 8 segments sur 10 » ne sont pas une perte (2 en télémétrie seule). La latence de 434 849 ms dépasse la durée du run : hypothèse d'horloge ou de veille, non prouvée. La mesure RAPL aberrante est désormais écartée par l'exportateur ; le calcul E2E reste sensible à l'horloge.

## Section 08 · Risques résiduels et recommandations

1. TLS dans le laboratoire local et limitation de débit dans nginx.
2. Épingler les images par empreinte, les signer, puis les rescanner.
3. Brancher un jeton par noeud (`NODE_TOKENS_JSON`).
4. En `cloud-only`, les vidéos brutes en attente ne sont pas couvertes par le budget disque : seule la métrique `vidp_edge_buffer_disk_bytes` l'indique.
5. Ajouter des traces (l'identifiant de segment est déjà un bon identifiant de corrélation) et centraliser les journaux.
6. Mesurer l'E2E depuis la capture : il commence aujourd'hui à la prise en charge par le splitter.
7. Détection de coupure active (sonde `/health`) plutôt que passive.
8. Vérifier la licence du modèle YOLOv8 (Ultralytics, AGPL-3.0) avant toute diffusion.
9. Évaluer la qualité IA avec une vérité terrain.
10. Terraform : refuser le transport non chiffré sur S3, restreindre la sortie réseau.

## Section 09 · Fiches de correction

La correction proposée est celle appliquée. Les numéros de ligne des Sections 04 et 05 désignent le code d'origine.

| ID | Fonction ou bloc | Correction appliquée | Résultat du test |
|---|---|---|---|
| V-01 | service `floci` | Port lié à 127.0.0.1 | `compose config` : RÉUSSI ; exécution NON EXÉCUTÉE |
| V-02 | bloc d'arguments | Validation stricte | `test_tc_cut_script_rejects_shell_arithmetic_injection` : RÉUSSI |
| V-03 | `ingest_segment`, `upload_segment_media` | `guard_uploads` | `test_unauthenticated_upload_rejected_before_parsing`, `test_oversized_request_rejected_before_parsing` : RÉUSSI |
| V-04 | dépendances | Mise à niveau | pip-audit : RÉUSSI |
| V-05 | services de supervision | Liaisons restreintes | NON EXÉCUTÉ (ports à vérifier avec `ss -ltnp`) |
| V-06 | `ingest_segment`, `submit_cloud_result` | Message générique | `test_storage_error_does_not_leak_details` : RÉUSSI |
| V-07 | modèle de métadonnées | Énumération | `test_free_text_mode_refused` : RÉUSSI |
| V-08 | service splitter (playbook) | Variable unique | syntax-check : RÉUSSI |
| V-09 | `process_video`, `process_task` | Délai, listes blanches, taille | `test_malformed_video_is_quarantined`, `test_local_playlist_disguised_as_video_cannot_read_other_files` : RÉUSSI |
| F-01 | `ingest_segment` | `republish_if_task_lost` | `test_lost_cloud_task_is_republished_on_edge_retry` : RÉUSSI |
| F-02 | volumes | Volume disque `cloud_tasks` | NON EXÉCUTÉ (redémarrage machine) |
| F-03 | service `floci` | Stockage persistant | NON EXÉCUTÉ (image absente, droits du volume à vérifier) |
| F-04 | `process_task` | Suppression après accusé | `test_dispatcher_retry_keeps_source_until_ack` : RÉUSSI |
| F-05 | `mark_meta_retry_or_fail`, `mark_media_retry_or_fail` | Réessai sans abandon | `test_long_server_outage_never_drops_data` : RÉUSSI |
| F-06 | `flush_voie1_events`, `flush_voie2_media` | 401/403 passagers | `test_auth_or_rate_errors_are_retried_not_rejected` : RÉUSSI |
| F-07 | `enforce_disk_budget` | Outbox systématique | `test_shed_after_lost_ack_still_notifies_cloud` : RÉUSSI |
| F-08 | `persist_to_disk` | Reprise du fichier | `test_crash_between_file_move_and_insert_keeps_media` : RÉUSSI |
| F-09 | `flush_telemetry_batch` | `conflict_ids` | `test_batch_conflict_is_not_marked_sent` : RÉUSSI |
| F-10 | routes média et résultat | `finalize_if_ready` | `test_result_arriving_during_media_upload_does_not_stick` : RÉUSSI |
| F-11 | `submit_cloud_result` | Rejeu ignoré | `test_cloud_result_is_idempotent` : RÉUSSI |
| F-12 | `ingest_segment` | Refus 422 ou `audio_missing` | `test_offload_without_audio_is_not_stuck`, `test_cloud_raw_without_video_is_refused` : RÉUSSI |
| F-13 | playbook Edge | Volume `edge_work`, Dockerfiles | `test_images_own_their_volume_mount_point` : RÉUSSI ; déploiement NON EXÉCUTÉ |
| F-14 | `read_wan_state` | Âge maximal 30 s | `test_no_offload_on_stale_wan_state` : RÉUSSI |
| F-15 | `update_gauges` | Une évaluation par itération | `test_one_loop_iteration_counts_once_for_hysteresis` : RÉUSSI |
| F-16 | `flush_voie2_media` | Seules les métadonnées échues bloquent | `test_backed_off_metadata_does_not_block_other_media` : RÉUSSI |
| F-17 | `ingest_ready_files` | Troncature à 128 | `test_long_source_name_is_truncated` : RÉUSSI |
| F-18 | playbook Edge | `docker compose build` | syntax-check : RÉUSSI ; exécution NON EXÉCUTÉE |
| F-19 | `vars.yml` | Variables définies | NON EXÉCUTÉ (HTTPS) |
| F-20 | calcul des pertes | Formule corrigée | NON EXÉCUTÉ (benchmark) |
| F-21 | tmpfs `/tmp` | 256 Mo | `compose config` : RÉUSSI ; envoi de 100 Mo NON EXÉCUTÉ |

---

> "Every system is perfectly designed to achieve exactly the results it achieves. What do you do if you want different results? CHANGE THE SYSTEM." - Dr. Paul Batalden

**Change by Design, Not by Chance.**

Email: info, services, academy, billing, legal @nexcqisolutions.com
+1 943 333 7568 | nexcqisolutions.com | Atlanta, GA, USA
LinkedIn · YouTube · Facebook
