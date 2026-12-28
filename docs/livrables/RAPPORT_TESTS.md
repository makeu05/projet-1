# Rapport de validation VidP-Edge

**NexCQISolutions LLC · DATA. QUALITY. IMPACT.**

| Contrôle du document | |
|---|---|
| Document code | VIDP-TST-001 |
| Title | Rapport de validation VidP-Edge |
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

- Section 01 · Environnement
- Section 02 · Tests ciblés (avant et après)
- Section 03 · Bout en bout
- Section 04 · Sécurité et configuration
- Section 05 · Non exécutés ou bloqués

## Section 01 · Environnement

Linux, Python 3.13 (les conteneurs utilisent 3.12 : résolution des dépendances vérifiée pour 3.12, exécution non faite), FFmpeg 6.1.1, `moto` pour S3 et DynamoDB, Docker 29.10.2 sans accès aux registres. Modèle Whisper non téléchargeable : remplacé par un bouchon dans les tests de bout en bout.

## Section 02 · Tests ciblés (avant et après)

Commande : `pytest tests --ignore=tests/e2e`. Sur le code d'origine (`VIDP_ROOT=<dépôt d'origine>`) : **25 échecs sur les 39 tests** qui existaient alors. Sur la version corrigée : **44 réussis sur 44**. Les 5 tests « sans objet » couvrent des éléments ajoutés par les corrections.

| Test | Avant | Après |
|---|---|---|
| `test_api.py::test_admin_purge_removes_failed_task_folder` | sans objet | RÉUSSI |
| `test_api.py::test_batch_names_conflicting_items` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_batch_refuses_non_telemetry` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_cloud_raw_is_queued_then_completed` | RÉUSSI | RÉUSSI |
| `test_api.py::test_cloud_raw_without_video_is_refused` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_cloud_result_is_idempotent` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_duplicate_and_conflict` | RÉUSSI | RÉUSSI |
| `test_api.py::test_free_text_mode_refused` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_lost_cloud_task_is_republished_on_edge_retry` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_offload_without_audio_is_not_stuck` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_oversized_request_rejected_before_parsing` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_read_auth_and_media_key_validation` | RÉUSSI | RÉUSSI |
| `test_api.py::test_result_arriving_during_media_upload_does_not_stick` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_shed_completes_segment` | RÉUSSI | RÉUSSI |
| `test_api.py::test_storage_error_does_not_leak_details` | ÉCHOUÉ | RÉUSSI |
| `test_api.py::test_two_phase_full_event_completes` | RÉUSSI | RÉUSSI |
| `test_api.py::test_unauthenticated_upload_rejected_before_parsing` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_auth_or_rate_errors_are_retried_not_rejected[401]` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_auth_or_rate_errors_are_retried_not_rejected[403]` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_auth_or_rate_errors_are_retried_not_rejected[429]` | RÉUSSI | RÉUSSI |
| `test_sender.py::test_backed_off_metadata_does_not_block_other_media` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_batch_conflict_is_not_marked_sent` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_cloud_lost_metadata_is_resent` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_crash_between_file_move_and_insert_keeps_media` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_long_server_outage_never_drops_data` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_long_source_name_is_truncated` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_nominal_meta_then_media` | RÉUSSI | RÉUSSI |
| `test_sender.py::test_one_loop_iteration_counts_once_for_hysteresis` | ÉCHOUÉ | RÉUSSI |
| `test_sender.py::test_shed_after_lost_ack_still_notifies_cloud` | ÉCHOUÉ | RÉUSSI |
| `test_workers.py::test_dispatcher_retry_keeps_source_until_ack[False]` | ÉCHOUÉ | RÉUSSI |
| `test_workers.py::test_dispatcher_retry_keeps_source_until_ack[True]` | ÉCHOUÉ | RÉUSSI |
| `test_workers.py::test_images_own_their_volume_mount_point[animal-detect]` | sans objet | RÉUSSI |
| `test_workers.py::test_images_own_their_volume_mount_point[buffer-sender]` | sans objet | RÉUSSI |
| `test_workers.py::test_images_own_their_volume_mount_point[downscale-splitter]` | sans objet | RÉUSSI |
| `test_workers.py::test_images_own_their_volume_mount_point[lang-subtitle]` | sans objet | RÉUSSI |
| `test_workers.py::test_local_playlist_disguised_as_video_cannot_read_other_files` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_malformed_video_is_quarantined` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_no_offload_on_stale_wan_state` | ÉCHOUÉ | RÉUSSI |
| `test_workers.py::test_offload_hysteresis[7.0-True-False]` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_offload_hysteresis[8.0-False-False]` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_offload_hysteresis[8.0-True-True]` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_offload_hysteresis[9.0-False-True]` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_offload_on_fresh_good_link` | RÉUSSI | RÉUSSI |
| `test_workers.py::test_tc_cut_script_rejects_shell_arithmetic_injection` | ÉCHOUÉ | RÉUSSI |

## Section 03 · Bout en bout

Commande : `python3 tests/e2e/run_e2e.py`. Vrais services, FFmpeg et YOLO ; proxy TCP pour les pannes ; vidéo de démonstration raccourcie à 20 s.

| Scénario | Panne injectée | Origine | Corrigé |
|---|---|---|---|
| nominal_adaptive, edge_first, cloud_only | aucune | RÉUSSI | RÉUSSI |
| wan_cut_restart | coupure puis redémarrage du sender | RÉUSSI | RÉUSSI |
| lost_ack | réponses perdues | RÉUSSI | RÉUSSI |
| api_down | API arrêtée 12 s | RÉUSSI | RÉUSSI |
| storage_down | S3 et DynamoDB injoignables 25 s | RÉUSSI | RÉUSSI |
| cloud_restart_mid_task | redémarrage dispatcher et API | RÉUSSI | RÉUSSI |
| input_formats | mkv, mov, ts, avi, webm | RÉUSSI | RÉUSSI |

**Lecture honnête :** ces scénarios courts ne séparent pas les deux versions. Ils montrent l'absence de régression sur ces parcours. Les défauts exigent des conditions plus dures, reproduites par les tests ciblés.

Dernière sortie (version corrigée) :

```
PASS nominal_adaptive         segments=2 uniques=2 completes=2 animaux=['dog'] e2e_ms[min/max]=4981/6802 file_edge=2 duree=12s
PASS nominal_edge_first       segments=2 uniques=2 completes=2 animaux=[] e2e_ms[min/max]=5449/5457 file_edge=2 duree=10s
PASS nominal_cloud_only       segments=2 uniques=2 completes=2 animaux=['bird', 'dog'] e2e_ms[min/max]=2858/4271 file_edge=2 duree=9s
PASS wan_cut_restart          segments=2 uniques=2 completes=2 animaux=['dog'] e2e_ms[min/max]=13777/13826 file_edge=2 duree=19s
PASS lost_ack                 segments=2 uniques=2 completes=2 animaux=['bird', 'dog'] e2e_ms[min/max]=2852/6315 file_edge=2 duree=11s
PASS api_down                 segments=2 uniques=2 completes=2 animaux=['dog'] e2e_ms[min/max]=12121/12168 file_edge=2 duree=17s
PASS storage_down             segments=2 uniques=2 completes=2 animaux=[] e2e_ms[min/max]=5399/30977 file_edge=2 duree=36s
PASS cloud_restart_mid_task   segments=2 uniques=2 completes=2 animaux=['bird', 'dog'] e2e_ms[min/max]=10477/10843 file_edge=2 duree=15s
PASS input_formats            segments=10 uniques=10 completes=10 animaux=[] e2e_ms[min/max]=4383/8584 file_edge=10 duree=35s
```

## Section 04 · Sécurité et configuration

| Contrôle | Résultat |
|---|---|
| pip-audit (5 fichiers) | RÉUSSI après correction (avant : avis sur API et sender) |
| gitleaks (historique et arborescence finale) | 1 alerte, faux positif (`index.html`, ligne 60) |
| bandit | Aucun HIGH. MEDIUM : 19 avant, 20 après (`urlopen` vers des URL fixes et chemins `/tmp` ; le supplémentaire est le chemin `/tmp` distant du benchmark, désormais échappé) |
| ruff (`--isolated`) | 76 puis 75 remarques de style, non traitées |
| `docker compose config` (local) | RÉUSSI |
| `ansible-playbook --syntax-check` (edge, cloud) | RÉUSSI |
| Propriété des volumes avec un vrai Docker | RÉUSSI avec `chown` (UID 10001 écrit), refus sans |
| Scripts `tc` avec commandes simulées | RÉUSSI (arguments valides acceptés, injection refusée) |

## Section 05 · Non exécutés ou bloqués

| Test | Raison | Commande à lancer chez vous | Résultat attendu (non observé) |
|---|---|---|---|
| Construction des images, pile Compose | BLOQUÉ : registre Docker | `docker compose -f docker-compose.local.yml up -d --build` | Conteneurs `Up`, API `healthy` |
| Persistance Floci | BLOQUÉ : image | Redémarrer `floci`, puis `GET /api/segments` | Segments toujours listés |
| Trivy | BLOQUÉ : outil et base | `trivy image vidp-edge-downscale-splitter:latest` | Liste d'avis à analyser |
| Déploiement Ansible sur la VM | NON EXÉCUTÉ : pas de VM | voir `DEPLOYMENT.md` | Playbook sans échec |
| Vraie coupure `iptables` et bridage `tc` | NON EXÉCUTÉ : pas de VM | voir le guide de démonstration | Backlog puis reprise |
| Whisper réel | BLOQUÉ : modèle | Construire l'image lang-subtitle | Sous-titres produits |
| Terraform `validate` et `apply` | NON EXÉCUTÉ (apply payant) | `terraform -chdir=infra validate` | Configuration valide |
| Benchmarks, énergie RAPL, eBPF, Grafana | NON EXÉCUTÉ : matériel | `scripts/run_benchmark.py` | Nouveaux CSV |

---

> "Every system is perfectly designed to achieve exactly the results it achieves. What do you do if you want different results? CHANGE THE SYSTEM." - Dr. Paul Batalden

**Change by Design, Not by Chance.**

Email: info, services, academy, billing, legal @nexcqisolutions.com
+1 943 333 7568 | nexcqisolutions.com | Atlanta, GA, USA
LinkedIn · YouTube · Facebook
