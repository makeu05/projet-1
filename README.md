# VidP-Edge - Pipeline Vidéo Hybride Adaptatif (Edge-Cloud)

> **Projet Cloud - Sujet 1 (VidP-Edge V2)**  
> Pipeline conteneurisé de traitement vidéo adaptatif sur nœud Edge contraint (`1.8 vCPU` bornés, `tmpfs 256M`, empreinte applicative `359,7 MiB`), résilient aux coupures et bridages WAN (`tc`), durci Zero-Trust (`non-root`, `read_only`, `cap_drop: ALL`, `ansible-vault`), déployable via Terraform et Ansible, avec observabilité complète (`eBPF`, `Prometheus`, `Grafana`, `Intel RAPL`).  
> Voir l'analyse détaillée dans [`RAPPORT_TECHNIQUE.md`](./RAPPORT_TECHNIQUE.md).

---

## 1. Architecture & Traitements locaux (V2)

```mermaid
flowchart LR
    subgraph IAC["PROVISIONING & AUTOMATISATION"]
        TF["Terraform (infra/)<br/>EC2, SG, S3, DDB, IAM"] --> ANS["Ansible (deploy/edge.yml + cloud.yml)<br/>Secrets Vault, non-root, read_only, tc, nft"]
    end

    subgraph EDGE["NOEUD EDGE (1.8 vCPU bornes + tmpfs 256M + SQLite WAL)"]
        direction TB
        IN["Inbox multi-formats"] --> SPL["downscale-splitter (0.5 CPU)<br/>360p/480p + WAV + 1fps + thumb.jpg<br/>Arbitrage LOCAL vs OFFLOAD_AUDIO"]
        SPL -->|"LOCAL"| LNG["lang-subtitle (0.6 CPU, 1 thread)<br/>Whisper tiny int8 + Silero VAD"]
        SPL --> ANM["animal-detect (0.5 CPU, 1 thread)<br/>YOLOv8n ONNX + motion skip dynamique"]
        LNG --> BUF
        ANM --> BUF
        SPL -->|"OFFLOAD_AUDIO / cloud-only"| BUF["buffer-sender (0.2 CPU)<br/>Gating Animal OU Parole + Micro-batch<br/>Voie 1: JSON+thumb (<30K) | Voie 2: MP4"]
        BUF -.->|"Hysteresis 480p/360p"| SPL
    end

    subgraph WAN["WAN SIMULE - tc / systemd-run / nftables"]
        TC["Bridage 5 Mbit/s ou Coupure 120s<br/>+ compteur noyau postrouting"]
    end

    subgraph CLOUD["CLOUD (AWS EC2 ou Local Floci)"]
        NGX["Nginx Reverse Proxy (:80 / :8082)<br/>100M max, CORS restreint"] --> API["api-aggregator (FastAPI)<br/>Token Node/Admin, 409, PROCESSING->COMPLETED"]
        API --> S3[("S3 : vidp-videos")]
        API --> DDB[("DynamoDB : vidp-metadata")]
        API -->|"Si cloud-only ou OFFLOAD_AUDIO"| DSP["cloud-dispatcher + cloud-lang + cloud-animal<br/>(memes images que l'Edge)"]
        DSP --> API
        WEB["web-viewer (En cours / Traite)"] <--> NGX
    end

    subgraph OBS["OBSERVABILITE & ENERGIE"]
        MON["eBPF + cAdvisor + node-exporter + buffer + Intel RAPL"] --> PROM["Prometheus (:9090)"] --> GRAF["Grafana (:3000)"]
    end

    BUF -->|"Voie 1 puis Voie 2"| TC --> NGX
    PROM -.->|"Telemetrie CPU / Energie / Debit"| SPL
```

### Microservices déployés et durcissement Zero-Trust
| Composant | Rôle | Choix d'optimisation & Sécurité |
| :--- | :--- | :--- |
| `edge/downscale-splitter` | Découpe en segments de 10 s (`360p`/`480p`), extrait WAV 16 kHz, frames `1 fps` et `thumb.jpg` | 1 seul décodage `ffmpeg`, arbitrage `LOCAL` vs `OFFLOAD_AUDIO`, `0.5 vCPU`, `USER 10001`, `read_only` |
| `edge/lang-subtitle` | Détection de la langue + génération des sous-titres `.vtt` | `faster-whisper` `tiny` (`int8`, 1 thread) + **Silero VAD** + mode hors-ligne (`HF_HUB_OFFLINE=1`), `0.6 vCPU`, `215,1 MiB` RAM |
| `edge/animal-detect` | Détection d'animaux (classes COCO 14-23) | `ONNX Runtime` (`yolov8n.onnx`, 1 thread) + *motion skip* dynamique + *letterbox*, `0.5 vCPU`, `104,6 MiB` RAM |
| `edge/buffer-sender` | File SQLite WAL persistante, gouverneur `480p <-> 360p`, métriques `:9105` | Gating *Animal OU Parole*, micro-batch `TELEMETRY_ONLY` (0 B MP4 sur scène calme), **Voie 1** (`JSON+thumb`) avant **Voie 2** (`MP4`), `0.2 vCPU` |
| `cloud/api-aggregator` | API FastAPI (`:8000`), auth `X-Node-Token` / `X-Admin-Token`, dédup `409`, S3 & DynamoDB | Cycle `PROCESSING -> COMPLETED`, écriture conditionnelle `attribute_not_exists(segment_id)`, `USER 10001`, `read_only` |
| `cloud/ai-worker` & Workers Cloud | `cloud-dispatcher` + `cloud-lang` + `cloud-animal` | Réutilise les images Edge pour traiter `OFFLOAD_AUDIO` et `cloud-only` en asynchrone |
| `cloud/web-viewer` | Interface Web publique (`Nginx` `:8080` interne, `:80` / `:8082` exposé) | Suivi temps réel (`En cours` / `Traité`), sous-titres `.vtt`, filtres, `USER 101`, `read_only`, `cap_drop: ALL` |
| `monitoring/` | `Prometheus`, `Grafana`, `cAdvisor 0.60.6`, `node-exporter`, `ebpf_exporter`, `rapl-exporter` | Mesure `p50/p95/p99`, `WSS`, CPU, octets noyau `nftables` et Watts Intel RAPL réels |

---

## 2. Structure du dépôt

```text
.
├── README.md                    # Guide de redéploiement, sécurité et exploitation
├── RAPPORT_TECHNIQUE.md         # Rapport complet (architecture, menace, résultats, limites)
├── .env.example                 # Modèle de variables d'environnement (sans secrets)
├── docker-compose.local.yml     # Stack Cloud locale + Floci + Prometheus + Grafana + RAPL
├── infra/                       # Provisioning AWS Terraform (EC2, SG, S3, DynamoDB, IAM)
│   ├── versions.tf
│   ├── variables.tf
│   ├── main.tf                  # Génère automatiquement deploy/inventory.aws.ini
│   └── outputs.tf
├── deploy/
│   ├── inventory.ini            # Inventaire SSH du nœud Edge
│   ├── edge.yml                 # Playbook Ansible Edge durci (Docker, chrony, tc, nftables, 1.8 vCPU)
│   ├── cloud.yml                # Playbook Ansible Cloud durci (Nginx :80, FastAPI, Workers IA)
│   └── group_vars/              # Variables et coffres chiffrés Ansible Vault (edge/ et cloud/)
├── edge/                        # Microservices Edge durcis (USER 10001, read_only)
├── cloud/                       # API FastAPI, Dispatcher IA Cloud et Interface Web Nginx
├── docs/
│   └── security_scan.txt        # Rapport d'audit de vulnérabilités Trivy archivé
├── monitoring/
│   ├── prometheus.yml           # Cibles Cloud, Edge et RAPL
│   ├── grafana-datasource.yml   # Provisionnement auto Prometheus -> Grafana
│   ├── rapl-exporter/           # Sonde d'énergie physique Intel RAPL
│   ├── benchmark_summary.csv    # Résultats synthétiques des 6 scénarios (baseline V1)
│   └── benchmark_raw_segments.csv
├── scripts/
│   ├── tc_limit.sh              # Bridage tc (5/10 Mbit/s + latence) ciblé sur IP Cloud
│   ├── tc_cut_2min.sh           # Coupure WAN avec filet de sécurité systemd-run
│   ├── build_dataset.sh         # Constitution du jeu de vidéos de test via yt-dlp
│   ├── eval_dataset.py          # Évaluation précision par catégorie (animaux, langues, économie)
│   ├── run_benchmark.py         # Exécution automatisée des scénarios + export CSV
│   └── analyze_bench.py         # Calcul percentiles et intervalles de confiance
└── demo/sample.mp4              # Vidéo de démonstration (chien + parole française)
```

---

## 3. Procédure de redéploiement rapide (Local ou AWS)

### Prérequis sur le poste de contrôle
* `docker` + `docker compose`, `ansible >= 2.15`, `terraform >= 1.5`, `awscli`, `python3`, `jq`
* Accès SSH sans mot de passe vers les machines cibles (`ssh-copy-id <user>@<IP>`)

### Option A - Déploiement Local (Poste de contrôle + VM Edge KVM)

#### Étape 1 - Configurer les secrets et démarrer le bloc Cloud & Observabilité (1 min)
```bash
git clone [https://github.com/makeu05/projet-1.git](https://github.com/makeu05/projet-1.git)
cd projet-1

cp .env.example .env
# Remplacer VIDP_NODE_TOKEN et VIDP_ADMIN_TOKEN dans .env par des jetons aléatoires forts
chmod 600 .env

docker compose -f docker-compose.local.yml up -d --build

# Initialiser le bucket S3 et la table DynamoDB sur Floci
set -a; source .env; set +a
export AWS_ENDPOINT_URL="http://localhost:4566"
aws s3 mb s3://vidp-videos || true
aws dynamodb create-table \
  --table-name vidp-metadata \
  --attribute-definitions AttributeName=segment_id,AttributeType=S \
  --key-schema AttributeName=segment_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST || true
```

#### Étape 2 - Déployer le nœud Edge durci via Ansible (2 min)
1. Renseigner l'IP du nœud Edge dans `deploy/inventory.ini` et dans `monitoring/prometheus.yml`.
2. Vérifier `cloud_ip` et `cloud_port` dans `deploy/group_vars/edge/vars.yml` (par défaut `192.168.122.1` et `8000` en local).
3. Lancer le playbook Ansible avec le mot de passe du coffre Vault :
```bash
ansible-playbook -i deploy/inventory.ini deploy/edge.yml --vault-password-file .vault_pass -K
docker compose -f docker-compose.local.yml restart prometheus
```

### Option B - Déploiement Cloud AWS (Terraform + Ansible)
```bash
# 1. Provisionner EC2 (t3.small), Security Group, S3 chiffré, DynamoDB et rôle IAM moindre privilège
terraform -chdir=infra init
terraform -chdir=infra apply -auto-approve

# 2. Déployer la stack Cloud durcie (Nginx :80 -> FastAPI + Workers IA) sur l'inventaire généré
ansible-playbook -i deploy/inventory.aws.ini deploy/cloud.yml --vault-password-file .vault_pass

# 3. Pointer l'Edge vers l'IP publique EC2 (port 80) et redéployer l'Edge
# Mettre à jour cloud_ip et cloud_port: 80 dans deploy/group_vars/edge/vars.yml
ansible-playbook -i deploy/inventory.ini deploy/edge.yml --vault-password-file .vault_pass -K
```

### Interfaces de contrôle
* **Web Viewer public :** `http://localhost:8082` (en local) ou `http://<IP_CLOUD>/` (sur Cloud/AWS)
* **Grafana (`admin` / `admin`) :** `http://localhost:3000`
* **Prometheus Targets :** `http://localhost:9090/targets`

---

## 4. Scénario de démonstration live (Nominal -> Panne -> Récupération)

1. **Régime nominal (Voie 1 puis Voie 2) :** envoyer la vidéo de démonstration sur l'Edge :
   ```bash
   scp demo/sample.mp4 <user>@<IP_EDGE>:/tmp/sample.mp4
   ssh <user>@<IP_EDGE> "mv /tmp/sample.mp4 /opt/vidp-edge/data/inbox/"
   ```
   -> Observer sur `:8082` l'apparition immédiate de la carte via **Voie 1** (`JSON` + miniature + langue `fr` + animal `dog`), puis la lecture vidéo complète (`480p` + sous-titres `.vtt`) dès réception de la **Voie 2**.

2. **Frugalité sur scène vide (`TELEMETRY_ONLY` micro-batch) :**
   ```bash
   scp dataset/calm_empty/calm_forest_sim.mp4 <user>@<IP_EDGE>:/tmp/calm.mp4
   ssh <user>@<IP_EDGE> "mv /tmp/calm.mp4 /opt/vidp-edge/data/inbox/"
   ```
   -> Le détecteur ignore 90 % des images fixes (`scan=1, skip=9`), Silero VAD ne détecte aucune voix et `buffer-sender` envoie uniquement un lot télémétrique JSON compact (`~1,1 Ko`, **0 octet MP4** sur S3).

3. **Perturbation 1 - Bridage WAN à `5 Mbit/s` :**
   ```bash
   ssh -t <user>@<IP_EDGE> "sudo /usr/local/sbin/tc_limit.sh 5 <IP_CLOUD> 8000"
   ```
   -> Observer la bascule adaptative **`480p` -> `360p`** avec hystérésis. Remettre à zéro avec `sudo /usr/local/sbin/tc_limit.sh reset`.

4. **Perturbation 2 - Coupure WAN totale de `120 s` (SSH & Grafana restent en ligne) :**
   ```bash
   ssh -t <user>@<IP_EDGE> "sudo /usr/local/sbin/tc_cut_2min.sh <IP_CLOUD> 8000 120"
   ```
   -> Injecter `demo/sample.mp4` pendant la coupure : SQLite WAL met en file les segments sur l'Edge. Dès le rétablissement automatique à `t = 120 s` (sécurisé par `systemd-run`), **toutes les Voies 1** (alertes JSON + miniatures) partent en priorité avant le premier `.mp4` de **Voie 2**, avec **`0 %` de perte** et sans blocage en tête de file.

5. **Audit de sécurité automatisé :**
   ```bash
   # Vérification non-root (10001:10001), rootfs lecture seule et suppression des capabilities Linux
   ssh <user>@<IP_EDGE> "docker inspect --format '{{.Name}} | User={{.Config.User}} | RO={{.HostConfig.ReadonlyRootfs}} | Caps={{.HostConfig.CapDrop}}' edge-downscale-splitter edge-lang-subtitle edge-animal-detect edge-buffer-sender"
   ```

---

## 5. État d'avancement & Synthèse des mesures

### Avancement des lots techniques
* **Lot 1 & Lot 2 (Architecture V2, Gating & Résilience 2 voies) - Validé :** découplage `tmpfs 256M`, exécution mono-thread (`1.8 vCPU`), arbitrage `LOCAL` vs `OFFLOAD_AUDIO` validé de bout en bout vers `vidp-cloud-lang`, micro-batching `TELEMETRY_ONLY` et vidage prioritaire Voie 1 avant Voie 2 après coupure WAN.
* **Lot 3 (Sécurité Zero-Trust & IaC complète) - Validé :** externalisation des secrets (`.env` + `ansible-vault`), 100 % des conteneurs applicatifs en non-root (`10001:10001` / `101:101`) avec `read_only: true` et `cap_drop: ["ALL"]`, empreinte RAM applicative mesurée à **`359,7 MiB`** sur la VM Edge, scan `Trivy` archivé dans `docs/security_scan.txt`, code Terraform AWS (`infra/`) et playbook Cloud (`deploy/cloud.yml`) validés.
* **Lot 4 (Campagne V2 `--reps 3`, ablation qualité & rapport final) - En cours :** campagne multi-répétitions V2 à exécuter sur la base de la référence V1 ci-dessous.

### Référence des résultats mesurés (Baseline V1 - `monitoring/benchmark_summary.csv`)

| Scénario | Mode & Résolution | `p50` | `p99` | Volume WAN évité | Pertes | Reprise | Énergie nette / seg |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `01_cloud_only` | `cloud-only` (`raw`) | 4,0 s | 7,8 s | 0,0 % | 0 % | - | 4,9 J |
| `02_cloud_only_5mbit` | `cloud-only` (`raw`, 5 Mbit/s) | 27,6 s | **35,0 s** | 0,0 % | 0 % | - | 31,2 J |
| `03_edge_first` | `edge-first` (`360p`) | 17,3 s | 31,8 s | **81,0 %** | 0 % | - | 135,2 J |
| `04_adaptive_hybrid` | `adaptive` (`480p`) | 10,0 s | 27,6 s | 74,9 % | 0 % | - | 99,3 J |
| `05_adaptive_5mbit` | `adaptive` (`360p+480p`, 5 Mbit/s) | **9,8 s** | **16,9 s** | **75,1 %** | 0 % | - | **73,1 J (-26,4 %)** |
| `06_wan_cut_2min` | `adaptive` (`360p`, coupure 120 s) | 98,0 s | 111,9 s | **81,0 %** | **0 %** | **10,3 s** | 126,9 J |