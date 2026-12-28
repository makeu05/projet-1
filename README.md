# VidP-Edge : Pipeline Vidéo Hybride Adaptatif Edge-Cloud

Projet Cloud (Sujet 1) : pipeline vidéo conteneurisé Edge-Cloud résilient aux pannes réseau, durci (`UID 10001/101`, `read_only`, `cap_drop: ALL`), frugal en CPU/énergie (`1,80 vCPU` sur l'Edge, zéro PyTorch) et instrumenté de bout en bout (`eBPF`, `nftables`, `cAdvisor`, `Prometheus`, `Grafana`, `Intel RAPL`).

* **Rapport technique complet :** [`RAPPORT_TECHNIQUE.md`](./RAPPORT_TECHNIQUE.md)
* **Données brutes :** `monitoring/benchmark_summary_v2.csv`, `monitoring/benchmark_raw_segments_v2.csv`, `monitoring/ablation_summary.csv`

> **Version corrigée (28/12/2026).** Voir [`CHANGELOG_CORRECTIONS.md`](CHANGELOG_CORRECTIONS.md), [`docs/livrables/`](docs/livrables/), [`ARCHITECTURE.md`](ARCHITECTURE.md), [`SECURITY.md`](SECURITY.md), [`API.md`](API.md), [`DEPLOYMENT.md`](DEPLOYMENT.md), [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md), [`EXPERIMENTS.md`](EXPERIMENTS.md), [`DEMO.md`](DEMO.md).
> Les chiffres de performance ci-dessous datent de la version d'origine et n'ont pas été remesurés.
> Le schéma à jour est celui de `ARCHITECTURE.md`.

## Tests

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest tests --ignore=tests/e2e      # tests ciblés
python3 tests/e2e/run_e2e.py         # bout en bout (ffmpeg requis, Whisper remplacé par un bouchon)
```

---

## 1. Architecture du système (V2 durcie)

```mermaid
flowchart LR
    subgraph EDGE["NOEUD EDGE (VM Ubuntu 24.04, 2 vCPU, 1.80 vCPU alloues, UID 10001, RO)"]
        direction TB
        IN["Inbox (.mp4/.mkv/.mov/.avi/.webm/.ts)<br/>Quarantaine: done/failed/"] --> SPL["edge-downscale-splitter (0.5 CPU)<br/>360p/480p + WAV 16kHz + 1fps + thumb.jpg<br/>ID SHA-256 | Arbitrage OFFLOAD_AUDIO"]
        SPL -->|"edge_tmpfs 256M (/data/processed)"| LNG["edge-lang-subtitle (0.6 CPU, 1 thread)<br/>faster-whisper tiny int8 + Silero VAD<br/>offline (/opt/hf_cache)"]
        SPL -->|"edge_tmpfs 256M (/data/processed)"| ANM["edge-animal-detect (0.5 CPU, 1 thread)<br/>YOLOv8n ONNX (13 Mo) + letterbox<br/>motion skip dynamique"]
        LNG --> BUF
        ANM --> BUF
        SPL -->|"cloud-only / OFFLOAD_AUDIO"| BUF["edge-buffer-sender (0.2 CPU)<br/>SQLite WAL (FULL) + clips disque<br/>Voie 1: JSON+thumb (.wav) | Voie 2: MP4<br/>Batch TELEMETRY_ONLY + Gouverneur + SHED"]
    end

    subgraph WAN["WAN SIMULE (tc / iptables / systemd-run / nftables)"]
        TC["Bridage 5 Mbit/s (+20/100ms, 0/1%)<br/>ou Coupure 120s (SSH/Prom preserves)<br/>Compteur noyau inet vidp postrouting"]
    end

    subgraph CLOUD["PLAN CLOUD (PC hote :8082 ou AWS EC2 :80/:443)"]
        direction TB
        NGX["vidp-web-viewer (Nginx UID 101, RO)<br/>100M max + proxy /api/ + TLS 443<br/>En cours (miniature) / Traite (MP4+.vtt)"] --> API["vidp-cloud-api (FastAPI UID 10001, RO)<br/>Tokens Node/Admin/Internal + hmac<br/>Pydantic strict + 409 + /batch + /media"]
        API --> S3[("S3 (Floci :4566 ou AWS S3)")]
        API --> DDB[("DynamoDB (Floci ou AWS)")]
        API -->|"X-Internal-Token (cloud-only / OFFLOAD_AUDIO)"| DSP["vidp-cloud-dispatcher"]
        DSP --> CLNG["vidp-cloud-lang (meme image)"]
        DSP --> CANM["vidp-cloud-animal (meme image)"]
        CLNG --> DSP
        CANM --> DSP
        DSP --> API
    end

    subgraph OBS["OBSERVABILITE & ENERGIE (8/8 cibles Prometheus UP)"]
        MON["ebpf_exporter (kfree_skb, TCP)<br/>node-exporter + cAdvisor 0.60.6<br/>buffer (:9105) + Intel RAPL (:9106)"] --> PROM["Prometheus (:9090)"] --> GRAF["Grafana (:3000)<br/>Dashboard V2 (8 panneaux)"]
    end

    BUF -->|"Voie 1 puis Voie 2"| TC --> NGX
    EDGE -.-> MON
    CLOUD -.-> MON
```

---

## 2. Installation des dépendances (`apt-get` et binaires)

### 2.1 Paquets indispensables sur le PC de contrôle (Ubuntu / Debian / Kali / WSL2)
```bash
sudo apt-get update
sudo apt-get install -y \
  git curl unzip jq openssl ca-certificates \
  openssh-client iproute2 nftables chrony \
  python3 python3-venv ansible \
  docker.io docker-compose-v2

sudo systemctl enable --now docker chrony
sudo usermod -aG docker "$USER"
```
*(Si `docker-compose-v2` est absent sur une distro utilisant le dépôt officiel Docker, installe `docker-compose-plugin` à la place. Reconnecte la session après `usermod`).*

### 2.2 Virtualisation KVM/QEMU (Linux natif, pour héberger la VM Edge)
```bash
sudo apt-get install -y \
  qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils virt-manager

sudo systemctl enable --now libvirtd
sudo usermod -aG libvirt,kvm "$USER"
```
*(Sous Windows + WSL2, utilise VirtualBox ou VMware pour la VM Ubuntu 24.04).*

### 2.3 Outils optionnels (préparation de vidéos de test et scan sécurité)
```bash
sudo apt-get install -y ffmpeg yt-dlp
# Trivy (si le depot Trivy est configure sur ta machine) :
sudo apt-get install -y trivy || true
```

### 2.4 Terraform (`>= 1.5.0`) et AWS CLI v2 (si déploiement AWS)
```bash
TERRAFORM_VERSION="1.10.5"
curl -fsSL "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip" -o /tmp/terraform.zip
sudo unzip -o /tmp/terraform.zip -d /usr/local/bin/
rm -f /tmp/terraform.zip /usr/local/bin/LICENSE.txt
terraform version

curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o /tmp/awscliv2.zip
unzip -q /tmp/awscliv2.zip -d /tmp
sudo /tmp/aws/install --update
rm -rf /tmp/aws /tmp/awscliv2.zip
aws --version
```

---

## 3. Créer et préparer la VM Edge Ubuntu 24.04

1. Sur le PC hôte, vérifier la virtualisation matérielle et activer le réseau KVM `default` :
   ```bash
   egrep -c '(vmx|svm)' /proc/cpuinfo
   sudo virsh net-start default 2>/dev/null || true
   sudo virsh net-autostart default
   ```
2. Créer une VM **Ubuntu 24.04 LTS** (`2 vCPU`, `4096 Mo` RAM, `25 Go` disque) dans `virt-manager` (ou VirtualBox).
3. Dans la VM Ubuntu, installer le serveur SSH et noter son IP :
   ```bash
   sudo apt-get update
   sudo apt-get install -y openssh-server curl
   sudo systemctl enable --now ssh
   ip -br a   # ex: 192.168.122.32
   ```
   *(Les paquets Edge `docker.io`, `docker-compose-v2`, `chrony`, `iproute2`, `nftables`, `curl`, `jq` sont installés automatiquement par `deploy/edge.yml`).*
4. Depuis le PC hôte, copier la clé SSH et vérifier la présence de BTF pour eBPF :
   ```bash
   [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
   ssh-copy-id <USER_VM>@<IP_VM>
   ssh <USER_VM>@<IP_VM> "ls /sys/kernel/btf/vmlinux && echo PRET"
   ```
5. *(Recommandé)* Prendre un snapshot vierge avant déploiement :
   ```bash
   sudo virsh snapshot-create-as --domain <NOM_VM> --name clean-ubuntu-vierge
   ```

---

## 4. Cloner, générer les secrets et déployer

```bash
git clone https://github.com/makeu05/projet-1.git vidp-edge
cd vidp-edge

# 1. Generer les jetons aleatoires locaux (hors Git)
NODE_TOK=$(openssl rand -hex 24)
ADMIN_TOK=$(openssl rand -hex 24)
READ_TOK=$(openssl rand -hex 24)
GRAF_PASS=$(openssl rand -hex 16)
INT_TOK=$(openssl rand -hex 24)

cat <<EOF > .env
VIDP_NODE_TOKEN=${NODE_TOK}
VIDP_ADMIN_TOKEN=${ADMIN_TOK}
VIDP_READ_TOKEN=${READ_TOK}
GRAFANA_ADMIN_PASSWORD=${GRAF_PASS}
VIDP_INTERNAL_TOKEN=${INT_TOK}
AWS_ENDPOINT_URL=http://floci:4566
AWS_DEFAULT_REGION=eu-west-3
AWS_ACCESS_KEY_ID=test
AWS_SECRET_ACCESS_KEY=test
ALLOWED_ORIGIN=http://localhost:8082
EOF
chmod 600 .env

openssl rand -hex 24 > .vault_pass && chmod 600 .vault_pass
printf 'vault_edge_node_token: "%s"\n' "${NODE_TOK}" > deploy/group_vars/edge/vault.yml
ansible-vault encrypt --vault-password-file .vault_pass deploy/group_vars/edge/vault.yml
```

Adapter `<IP_VM>`, `<USER_VM>` et `<IP_TON_PC>` (sous KVM `virbr0`, `<IP_TON_PC>` = `192.168.122.1`) dans :
1. **`deploy/inventory.ini`** : `edge-vm-01 ansible_host=<IP_VM> ansible_user=<USER_VM>`
2. **`deploy/group_vars/edge/vars.yml`** : `edge_ip: "<IP_VM>"`, `cloud_ip: "<IP_TON_PC>"`, `cloud_port: 8082`
3. **`monitoring/prometheus.yml`** : `sed -i "s/192.168.122.32/<IP_VM>/g" monitoring/prometheus.yml`

Lancer la stack complète :
```bash
# 1. Cloud local + Observabilite sur ton PC (1er build: ~3 a 5 min)
docker compose -f docker-compose.local.yml up -d --build

# 2. Deploiement automatique du noeud Edge via Ansible
ansible-playbook -i deploy/inventory.ini deploy/edge.yml --vault-password-file .vault_pass -K

# 3. Recharger Prometheus
docker compose -f docker-compose.local.yml restart prometheus
```

### Déploiement distant AWS (Terraform + `deploy/cloud.yml`)
```bash
export AWS_ACCESS_KEY_ID="..."
export AWS_SECRET_ACCESS_KEY="..."
export AWS_SESSION_TOKEN="..."   # si compte temporaire AWS Academy
export AWS_DEFAULT_REGION="eu-west-3"

terraform -chdir=infra init
terraform -chdir=infra apply -var="allowed_ssh_cidr=$(curl -fsSL https://checkip.amazonaws.com)/32" -var="ssh_public_key=$(cat ~/.ssh/id_ed25519.pub)"
ansible-playbook -i deploy/inventory.aws.ini deploy/cloud.yml --vault-password-file .vault_pass
```
*(Ajouter `-var="use_iam_role=false"` si `iam:CreateRole` est bloqué par le compte étudiant).*

---

## 5. Interfaces, tests `tc` et synthèse des résultats

* **Web Viewer :** `http://localhost:8082` (utilisateur au choix, mot de passe `VIDP_READ_TOKEN` dans `.env`, lecture seule)
* **Grafana (`VidP-Edge Monitoring V2`) :** `http://localhost:3000` (`admin` / `GRAFANA_ADMIN_PASSWORD` dans `.env`)
* **Prometheus Targets :** `http://localhost:9090/targets` (`8/8` cibles `up`)

```bash
# Envoyer la video de demo
scp demo/sample.mp4 <USER_VM>@<IP_VM>:/tmp/sample.mp4
ssh <USER_VM>@<IP_VM> "mv /tmp/sample.mp4 /opt/vidp-edge/data/inbox/"

# Bridage 5 Mbit/s / reset / coupure WAN 120 s (SSH & Grafana preserves)
ssh -t <USER_VM>@<IP_VM> "sudo /usr/local/sbin/tc_limit.sh 5 <IP_TON_PC> 8082 20 0"
ssh -t <USER_VM>@<IP_VM> "sudo /usr/local/sbin/tc_limit.sh reset <IP_TON_PC> 8082"
ssh -t <USER_VM>@<IP_VM> "sudo /usr/local/sbin/tc_cut_2min.sh <IP_TON_PC> 8082 120"
```

* **Campagne `--reps 5` (40 runs, 400 segments, `0` perte) :** `edge-first (360p)` réduit de **`80,4 %`** les octets WAN et de **`93,5 %`** les paquets (`03` vs `02`), `adaptive-hybrid (5 Mbit/s)` réduit de **`26,1 %`** l'énergie nette RAPL vs `cloud-only` (`854,2 J` vs `1 155,5 J`) et de **`45,2 %`** vs `edge-first` (`1 559,9 J`), et la coupure `120 s` reprend en **`12,1 s`** (médiane) sans perte.
* **Ablation qualité (`timeouts: 0`) :** `C_360p_frugal` évite **`30,0 %`** d'inférences YOLO, réduit **`p95` de `57,5 %`** et l'énergie nette RAPL de **`73,4 %`**, tout en éliminant une hallucination Whisper sur le silence pur.
