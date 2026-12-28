# Guide de démonstration VidP-Edge

**NexCQISolutions LLC · DATA. QUALITY. IMPACT.**

| Contrôle du document | |
|---|---|
| Document code | VIDP-DEM-001 |
| Title | Guide de démonstration VidP-Edge |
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

- Section 01 · Prérequis et préparation (la veille)
- Section 02 · Démarrage
- Section 03 · Scénario normal
- Section 04 · Coupure WAN puis reprise
- Section 05 · Sécurité (non destructif, laboratoire seulement)
- Section 06 · Monitoring
- Section 07 · Plan minuté
- Section 08 · Solutions de secours

## Section 01 · Prérequis et préparation (la veille)

- PC Cloud (Kali) et VM Edge Ubuntu 24.04 : voir `README.md`, sections 2 et 3.
- **La pile Docker corrigée n'a jamais été démarrée pendant l'audit** (registre bloqué). Faites une répétition complète avant le jour J.
- Ancienne installation : `docker compose down` avant la mise à jour (volumes changés).
- Le mot de passe de l'ancien `vault.yml` est le vôtre ; sinon recréez le fichier depuis `vault.yml.example`.
- Préparez des vidéos distinctes (la même vidéo serait dédupliquée) :

```bash
for i in 1 2 3 4; do ffmpeg -y -i demo/sample.mp4 -c copy -metadata comment=demo$i /tmp/demo$i.mp4; done
export EDGE=<user>@<IP_EDGE> IP_CLOUD=<IP_CLOUD> IP_EDGE=<IP_EDGE>
set -a; source .env; set +a
```

Architecture à montrer : le schéma de `ARCHITECTURE.md`.

## Section 02 · Démarrage

```bash
./scripts/set_ips.sh <IP_EDGE> <IP_CLOUD> <USER_EDGE>
docker compose -f docker-compose.local.yml up -d --build
ansible-playbook -i deploy/inventory.ini deploy/edge.yml --vault-password-file .vault_pass -K
docker compose -f docker-compose.local.yml restart prometheus
docker compose -f docker-compose.local.yml ps
ssh $EDGE "cd /opt/vidp-edge && docker compose ps"
chronyc tracking; ssh $EDGE chronyc tracking
```

À l'écran : conteneurs `Up`, API `healthy` ; toutes les cibles `up` sur `http://localhost:9090/targets`.

## Section 03 · Scénario normal

```bash
scp /tmp/demo1.mp4 $EDGE:/tmp/ && ssh $EDGE "mv /tmp/demo1.mp4 /opt/vidp-edge/data/inbox/"
ssh $EDGE "docker logs -f --since 1m edge-buffer-sender"
curl -s -H "X-Read-Token: $VIDP_READ_TOKEN" http://localhost:8082/api/segments | jq '.items[] | {segment_id,status,payload_type,resolution,animals_detected,language,e2e_latency_ms}'
ssh $EDGE "docker exec edge-downscale-splitter tail -3 /data/policy/policy_decisions.jsonl"
```

Attendu : environ 4 segments, `PROCESSING` puis `COMPLETED`, cartes visibles sur `http://localhost:8082` (mot de passe : jeton de lecture). Les animaux détectés dépendent de la vidéo.
À dire : la miniature et les métadonnées partent avant la vidéo ; la détection se fait à l'Edge.

## Section 04 · Coupure WAN puis reprise

La commande agit **uniquement sur la VM Edge**, sur le trafic TCP vers `IP_CLOUD:8082`. SSH et la supervision restent accessibles. Un minuteur `systemd` rétablit le lien même si la session se ferme.

```bash
# terminal A : couper pendant 120 s
ssh -t $EDGE "sudo /usr/local/sbin/tc_cut_2min.sh $IP_CLOUD 8082 120"
# terminal B
scp /tmp/demo2.mp4 $EDGE:/tmp/ && ssh $EDGE "mv /tmp/demo2.mp4 /opt/vidp-edge/data/inbox/"
watch -n2 "curl -s http://$IP_EDGE:9105/metrics | grep -E '^vidp_edge_(buffer_backlog|wan_up|send_errors_total)'"
# rétablissement immédiat si nécessaire
ssh -t $EDGE "sudo /usr/local/sbin/tc_cut_2min.sh --restore $IP_CLOUD 8082"
```

Attendu : le backlog monte, `wan_up` passe à 0, rien de nouveau dans le Cloud ; après rétablissement, le backlog redescend à 0 et les segments arrivent une seule fois.

Vérification de cohérence :

```bash
ssh $EDGE "docker exec edge-buffer-sender python3 -c \"import sqlite3;print(sqlite3.connect('/data/buffer/buffer.db').execute('select meta_status,media_status,count(*) from queue group by 1,2').fetchall())\""
curl -s -H "X-Read-Token: $VIDP_READ_TOKEN" http://localhost:8082/api/segments | jq '[.items[].segment_id] | {total: length, uniques: (unique|length)}'
```

Bridage (facultatif) : `tc_limit.sh 5 $IP_CLOUD 8082 20 0`, puis `tc_limit.sh reset $IP_CLOUD 8082`.

## Section 05 · Sécurité (non destructif, laboratoire seulement)

```bash
curl -i -X POST http://localhost:8082/api/segments -F 'metadata={}'          # 401
curl -i http://localhost:8082/api/segments                                   # 401
curl -i -X DELETE -H 'X-Admin-Token: faux' http://localhost:8082/api/segments # 403
ssh $EDGE "curl -m 3 http://$IP_CLOUD:4566 || echo 'Floci inaccessible depuis l Edge'"
ssh -t $EDGE "sudo /usr/local/sbin/tc_cut_2min.sh $IP_CLOUD 8082 abc"          # duree invalide
docker inspect -f '{{.Name}} user={{.Config.User}} ro={{.HostConfig.ReadonlyRootfs}}' vidp-cloud-api vidp-cloud-dispatcher
grep -nE '^\.env$|vault_pass' .gitignore                                    # secrets exclus de Git
pip-audit -r cloud/api-aggregator/requirements.txt
```

À l'écran, dans l'ordre : `401`, `401`, `403`, « Floci inaccessible », « durée invalide », utilisateur `10001` avec `ro=true`, « aucun secret suivi », aucun avis connu.
À dire : on vérifie les refus, on n'attaque rien ; les limites (HTTP en clair, sondes privilégiées) sont annoncées.

## Section 06 · Monitoring

Grafana : `http://localhost:3000`, tableau « VidP-Edge Monitoring V2 ».

| Indicateur | Définition |
|---|---|
| `vidp_edge_buffer_backlog` | Métadonnées en attente plus vidéos en attente (un segment peut compter deux fois) |
| `vidp_edge_wan_up` | Résultat du dernier envoi (détection passive) |
| `vidp_e2e_latency_seconds` | Prise en charge par le splitter jusqu'à l'état final dans le Cloud (horloges murales, chrony) |
| `vidp_edge_send_errors_total`, `rejected`, `shed` | Erreurs d'envoi, rejets définitifs, clips délestés |
| `vidp_edge_buffer_disk_bytes` | Occupation disque du buffer |
| `vidp_rapl_energy_joules_total` | Énergie du processeur **hôte entier** : ne pas l'attribuer à l'Edge seul |

## Section 07 · Plan minuté

| Durée 12 min | Version 5 min | Étape | Action et message |
|---|---|---|---|
| 1 min | 30 s | Problème | WAN instable, Edge limité, données à filtrer localement |
| 2 min | 1 min | Architecture | Schéma : deux voies, file persistante, idempotence |
| 3 min | 1 min 30 | Normal | Section 03 |
| 3 min | 1 min 30 | Résilience | Section 04 (lancer la coupure avec 45 s au lieu de 120 en version courte) |
| 1 min | 15 s | Sécurité | 2 commandes `401` puis `duree invalide` |
| 1 min | 15 s | Performances | Tableau de `EXPERIMENTS.md`, en précisant : version d'origine |
| 1 min | 0 s | Conclusion | Limites et suites |

Le sujet exige la coupure de 2 minutes : gardez `120` dans la version longue.

Ce qu'il faut dire sur les résultats : à 5 Mbit/s, les anciennes mesures montrent que `cloud-only` est environ deux fois **plus rapide** que l'hybride sur ces petites vidéos ; l'Edge économise surtout des octets.

## Section 08 · Solutions de secours

| Problème | Solution |
|---|---|
| VM Edge indisponible | Lancer `python3 tests/e2e/run_e2e.py --only wan_cut_restart,lost_ack` et annoncer qu'il s'agit d'un banc de test où Whisper est simulé |
| Construction impossible sur place | Images construites la veille ; `-e build_images=false` |
| Coupure qui ne se lève pas | Commande `--restore` ci-dessus |
| Grafana vide | Montrer `/metrics` avec `curl` |
| Vidéo ignorée | Nouvelle variante avec un autre `comment` |

Enregistrez une vidéo de la répétition : si vous la projetez, dites que c'est un enregistrement.

---

> "Every system is perfectly designed to achieve exactly the results it achieves. What do you do if you want different results? CHANGE THE SYSTEM." - Dr. Paul Batalden

**Change by Design, Not by Chance.**

Email: info, services, academy, billing, legal @nexcqisolutions.com
+1 943 333 7568 | nexcqisolutions.com | Atlanta, GA, USA
LinkedIn · YouTube · Facebook
