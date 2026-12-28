# Changelog des corrections VidP-Edge

**NexCQISolutions LLC · DATA. QUALITY. IMPACT.**

| Contrôle du document | |
|---|---|
| Document code | VIDP-CHG-001 |
| Title | Changelog des corrections VidP-Edge |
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

- Section 01 · Corrections par fichier

## Section 01 · Corrections par fichier

### `cloud/api-aggregator/app.py`

- **Problème initial :** V-03, V-06, V-07, F-01, F-10, F-11, F-12 (voir l'audit)
- **Correction et justification :** Filtre avant lecture du corps ; routes d'envoi synchrones ; finalisation unique par écriture conditionnelle ; résultat Cloud idempotent ; tâche recréée au rejeu ; lots limités à la télémétrie avec `conflict_ids` ; erreurs génériques ; purge du dossier `failed/`
- **Impact :** Nouveaux codes 422 (cloud-pending sans vidéo, lot non télémétrie) ; `mode` et `resolution` restreints
- **Tests :** test_api.py ; e2e

### `edge/buffer-sender/sender.py`

- **Problème initial :** F-05 à F-09, F-15, F-16, F-17 (voir l'audit)
- **Correction et justification :** Erreurs passagères réessayées sans limite ; clip conservé en échec ; outbox SHED systématique ; reprise après crash ; conflits de lot ; renvoi des métadonnées sur 404 ; gouverneur une fois par itération ; état WAN daté ; métrique disque
- **Impact :** La file peut grossir lors d'une longue panne (bornée par le délestage, hors vidéos brutes)
- **Tests :** test_sender.py ; e2e

### `cloud/ai-worker/dispatcher.py`

- **Problème initial :** F-04, V-09 (voir l'audit)
- **Correction et justification :** Source supprimée après accusé ; délai FFmpeg ; échec déclaré (`cloud_failed`) après 3 essais non réseau
- **Impact :** Une tâche illisible ne boucle plus
- **Tests :** test_workers.py ; e2e

### `edge/downscale-splitter/worker.py`

- **Problème initial :** F-14, V-09 (voir l'audit)
- **Correction et justification :** État WAN périmé ignoré ; FFmpeg restreint et borné ; taille d'entrée 500 Mo
- **Impact :** Formats hors liste refusés (mis en quarantaine)
- **Tests :** test_workers.py ; e2e input_formats

### `edge/*/Dockerfile (4)`

- **Problème initial :** F-13 (voir l'audit)
- **Correction et justification :** Dossiers de données créés avec l'UID 10001 (nécessaire aux volumes disque)
- **Impact :** Reconstruction obligatoire
- **Tests :** test_workers.py ; vérification Docker

### `docker-compose.local.yml`

- **Problème initial :** V-01, V-05, F-02, F-03, F-21 (voir l'audit)
- **Correction et justification :** Liaisons `127.0.0.1` ; Floci persistant ; volume `cloud_tasks` sur disque ; `/tmp` 256 Mo ; healthcheck API
- **Impact :** Prometheus, Grafana et RAPL accessibles seulement depuis le PC Cloud
- **Tests :** `compose config`

### `deploy/cloud.yml`

- **Problème initial :** F-02, F-03, F-21 (voir l'audit)
- **Correction et justification :** Mêmes changements de stockage ; healthcheck ; limite nginx
- **Impact :** Reconstruction et nouveaux volumes
- **Tests :** syntax-check

### `deploy/edge.yml, group_vars/edge/vars.yml`

- **Problème initial :** V-05, V-08, F-13, F-18, F-19 (voir l'audit)
- **Correction et justification :** Volume `edge_work` sur disque ; images reconstruites ; volumes conservés ; ports liés à `edge_ip` ; jeton retiré du splitter ; variables HTTPS définies
- **Impact :** Écritures disque supplémentaires sur l'Edge
- **Tests :** syntax-check

### `cloud/web-viewer/nginx.conf, index.html`

- **Problème initial :** F-21 (voir l'audit)
- **Correction et justification :** En-têtes de sécurité, `server_tokens off`, limite 121 Mo ; affichage des segments en cours et délestés
- **Impact :** Aucun sur l'API
- **Tests :** Non exécuté (image nginx absente)

### `scripts/tc_cut_2min.sh, tc_limit.sh`

- **Problème initial :** V-02 (voir l'audit)
- **Correction et justification :** Validation de tous les arguments
- **Impact :** IPv4 uniquement
- **Tests :** test_workers.py ; essai avec commandes simulées

### `scripts/run_benchmark.py, analyze_bench.py, eval_*.py`

- **Problème initial :** F-20 (voir l'audit)
- **Correction et justification :** Formule des pertes, p99, énergie par résultat, `clock_suspect`, hôtes par variables d'environnement, échappement shell
- **Impact :** Nouvelles colonnes CSV
- **Tests :** analyze_bench exécuté ; les autres compilés seulement

### `requirements.txt (API, sender)`

- **Problème initial :** V-04 (voir l'audit)
- **Correction et justification :** fastapi 0.169.1, starlette 1.11.2, python-multipart 0.0.32, requests 2.34.2
- **Impact :** Saut de version important de Starlette
- **Tests :** pip-audit ; tests ; résolution Python 3.12

### `monitoring/dashboards/*.json (et doublon)`

- **Problème initial :** Observabilité (voir l'audit)
- **Correction et justification :** Panneau erreurs, rejets, délestage, disque
- **Impact :** Aucun
- **Tests :** JSON validé, non affiché

### `RAPPORT_TECHNIQUE.md, README.md`

- **Problème initial :** Cohérence (voir l'audit)
- **Correction et justification :** Seuil de déport, limite SHED et dépendances corrigés ; mention que les mesures sont antérieures
- **Impact :** Documentation
- **Tests :** Relecture

### `scripts/set_ips.sh, vault.yml.example, requirements-dev.txt, tests/, documentation`

- **Problème initial :** Ajouts (voir l'audit)
- **Correction et justification :** Configuration rapide des adresses, modèles de secrets, suite de tests, guides
- **Impact :** Aucun sur l'exécution
- **Tests :** set_ips essayé sur une copie

---

> "Every system is perfectly designed to achieve exactly the results it achieves. What do you do if you want different results? CHANGE THE SYSTEM." - Dr. Paul Batalden

**Change by Design, Not by Chance.**

Email: info, services, academy, billing, legal @nexcqisolutions.com
+1 943 333 7568 | nexcqisolutions.com | Atlanta, GA, USA
LinkedIn · YouTube · Facebook
