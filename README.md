# VidP-Edge : Guide d'installation et de test (Poste individuel / Équipe)

Projet Cloud (Sujet 1) : pipeline vidéo hybride adaptatif Edge-Cloud conteneurisé, durci (`UID 10001/101`, `read_only`, `cap_drop: ALL`), résilient aux pannes réseau (`tc` / `iptables`) et instrumenté (`eBPF`, `nftables`, `cAdvisor`, `Prometheus`, `Grafana`).

Ce guide permet à **n'importe quel membre de l'équipe** d'installer, déployer et tester la stack complète sur son propre PC (Linux natif ou Windows avec WSL2 Ubuntu).

---

## 1. Principe sur un PC de test

Pour tester proprement la séparation réseau Edge-Cloud, les quotas (`1,80 vCPU`) et les pannes `tc` sans couper le réseau de ton propre PC :
* **Ton PC (Hôte) :** exécute le **Cloud local** (`Floci` S3/DynamoDB, `Nginx :8082`, `FastAPI`, `IA Cloud`, `Prometheus`, `Grafana`) et pilote `Ansible`.
* **1 VM Ubuntu 24.04 (`2 vCPU`, `4 Go RAM`, `25 Go`) :** joue le rôle du **nœud Edge** déployé automatiquement par Ansible.

---

## 2. Installation des dépendances sur ton PC

### Sur Ubuntu / Debian / Kali Linux (ou WSL2 Ubuntu)
```bash
sudo apt-get update
sudo apt-get install -y \
  git curl unzip jq openssl python3 chrony \
  ansible docker.io docker-compose-v2

sudo systemctl enable --now docker chrony
sudo usermod -aG docker "$USER"
```
*(Déconnecte-toi et reconnecte-toi après `usermod` pour utiliser `docker` sans `sudo`).*

### Si tu es sous Linux natif : installer KVM/QEMU pour la VM Edge
```bash
sudo apt-get install -y qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils virt-manager
sudo systemctl enable --now libvirtd
sudo usermod -aG libvirt,kvm "$USER"
```
*(Sous Windows + WSL2, crée simplement la VM Ubuntu 24.04 dans VirtualBox ou VMware avec une carte réseau « Accès par pont » ou « Réseau privé hôte », puis note l'IP de la VM et l'IP de ton PC vue depuis la VM).*

---

## 3. Créer la VM Edge Ubuntu 24.04 (une seule fois)

1. Télécharge **Ubuntu 24.04 LTS Server (`amd64`)** (ou Desktop) et crée une VM avec **`2 vCPU`**, **`4096 Mo` RAM**, **`25 Go` disque** sur le réseau NAT KVM `default` (`sudo virsh net-start default && sudo virsh net-autostart default`).
2. Pendant ou après l'installation d'Ubuntu dans la VM, installe **OpenSSH** et note son IP :
   ```bash
   sudo apt-get update && sudo apt-get install -y openssh-server curl
   sudo systemctl enable --now ssh
   ip -br a   # Exemple KVM : 192.168.122.X
   ```
3. Depuis ton PC, configure l'accès SSH sans mot de passe (remplace `<USER_VM>` et `<IP_VM>`) :
   ```bash
   [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
   ssh-copy-id <USER_VM>@<IP_VM>
   ssh <USER_VM>@<IP_VM> "ls /sys/kernel/btf/vmlinux && echo PRET"
   ```
4. *(Recommandé)* Prends un snapshot vierge avant de déployer :
   ```bash
   sudo virsh snapshot-create-as --domain <NOM_VM> --name clean-ubuntu-vierge
   ```

---

## 4. Cloner le projet et générer tes propres secrets

*(Les fichiers `.env` et `.vault_pass` ne sont pas dans Git : chaque membre doit générer les siens).*

```bash
git clone https://github.com/makeu05/projet-1.git vidp-edge
cd vidp-edge

# 1. Generer des jetons locaux aleatoires
NODE_TOK=$(openssl rand -hex 24)
ADMIN_TOK=$(openssl rand -hex 24)
INT_TOK=$(openssl rand -hex 24)

cat <<EOF > .env
VIDP_NODE_TOKEN=${NODE_TOK}
VIDP_ADMIN_TOKEN=${ADMIN_TOK}
VIDP_INTERNAL_TOKEN=${INT_TOK}
AWS_ENDPOINT_URL=http://floci:4566
AWS_DEFAULT_REGION=eu-west-3
AWS_ACCESS_KEY_ID=test
AWS_SECRET_ACCESS_KEY=test
ALLOWED_ORIGIN=http://localhost:8082
EOF
chmod 600 .env

# 2. Chiffrer ton propre coffre Ansible Vault pour l'Edge
openssl rand -hex 24 > .vault_pass
chmod 600 .vault_pass

cat <<EOF > deploy/group_vars/edge/vault.yml
vault_edge_node_token: "${NODE_TOK}"
EOF
ansible-vault encrypt --vault-password-file .vault_pass deploy/group_vars/edge/vault.yml
```

---

## 5. Adapter les adresses IP à ta machine

Remplace `<IP_VM>`, `<USER_VM>` et `<IP_TON_PC>` (sous KVM `virbr0`, `<IP_TON_PC>` est `192.168.122.1`) dans ces **3 fichiers** :

1. **`deploy/inventory.ini`** :
   ```ini
   [edge]
   edge-vm-01 ansible_host=<IP_VM> ansible_user=<USER_VM>
   ```
2. **`deploy/group_vars/edge/vars.yml`** :
   ```yaml
   edge_ip: "<IP_VM>"
   cloud_ip: "<IP_TON_PC>"
   cloud_port: 8082
   cloud_api_url: "http://{{ cloud_ip }}:{{ cloud_port }}/api/segments"
   node_id: "edge-vm-01"
   pipeline_mode: "adaptive-hybrid"
   selective_transfer: "true"
   edge_node_token: "{{ vault_edge_node_token }}"
   ```
3. **`monitoring/prometheus.yml`** (remplace `192.168.122.32` par `<IP_VM>`) :
   ```bash
   sed -i "s/192.168.122.32/<IP_VM>/g" monitoring/prometheus.yml
   ```

*(Si ton PC n'a pas de CPU Intel exposant `/sys/devices/virtual/powercap`, `rapl-exporter` démarrera simplement sans métrique RAPL sans bloquer le reste).*

---

## 6. Lancer la stack Cloud + déployer l'Edge automatiquement

```bash
cd ~/vidp-edge

# 1. Demarrer le Cloud, Floci, Prometheus et Grafana sur ton PC
#    (Premier build ~3 a 5 min pour Whisper/ONNX ; instantane ensuite)
docker compose -f docker-compose.local.yml up -d --build

# 2. Provisionner la VM Edge via Ansible (entre le mot de passe sudo de ta VM)
ansible-playbook -i deploy/inventory.ini deploy/edge.yml --vault-password-file .vault_pass -K

# 3. Redemarrer Prometheus pour prendre en compte l'IP de ta VM
docker compose -f docker-compose.local.yml restart prometheus
```

*(Note : si ta VM est déjà allumée avec les 4 services mais que le réseau était lent au 1er essai, relance simplement la commande `ansible-playbook`).*

---

## 7. Tester le système sur ton PC

### 7.1 Ouvrir les interfaces dans ton navigateur
* **Web Viewer Vidéo :** `http://localhost:8082`
* **Grafana (`VidP-Edge Monitoring V2`) :** `http://localhost:3000` (`admin` / `admin`)
* **Prometheus Targets :** `http://localhost:9090/targets` (toutes les cibles doivent être `up`)

### 7.2 Envoyer la vidéo de démonstration
```bash
scp demo/sample.mp4 <USER_VM>@<IP_VM>:/tmp/sample.mp4
ssh <USER_VM>@<IP_VM> "mv /tmp/sample.mp4 /opt/vidp-edge/data/inbox/"
ssh <USER_VM>@<IP_VM> "docker logs -f edge-buffer-sender"
```
Recharge `http://localhost:8082` (ou attends 4 s) : la vidéo apparaît d'abord avec sa miniature (*En cours de traitement*, Voie 1), puis avec le lecteur MP4, les sous-titres `.vtt`, la langue `fr` et la détection `dog` (*Traité*, Voie 2).

### 7.3 Tester les pannes réseau (`tc` et coupure 120 s)
```bash
# Bridage 5 Mbit/s (+ 20 ms delai)
ssh -t <USER_VM>@<IP_VM> "sudo /usr/local/sbin/tc_limit.sh 5 <IP_TON_PC> 8082 20 0"
ssh -t <USER_VM>@<IP_VM> "sudo /usr/local/sbin/tc_limit.sh reset <IP_TON_PC> 8082"

# Coupure WAN totale de 120 s (SSH et Prometheus restent actifs)
ssh -t <USER_VM>@<IP_VM> "sudo /usr/local/sbin/tc_cut_2min.sh <IP_TON_PC> 8082 120"
```

### 7.4 Lancer l'évaluation et le benchmark sur ta machine
*(Si tu utilises `scripts/run_benchmark.py` ou `scripts/eval_dataset.py`, remplace d'abord `VM_HOST` et `EDGE_METRICS_URL` en haut du script par `<USER_VM>@<IP_VM>` et `http://<IP_VM>:9105/metrics`)* :
```bash
set -a; source .env; set +a
python3 scripts/run_benchmark.py --reps 1
python3 scripts/analyze_bench.py monitoring/benchmark_raw_segments_v2.csv --col e2e_latency_ms
```

### 7.5 Arrêt propre
```bash
docker compose -f ~/vidp-edge/docker-compose.local.yml stop
sudo virsh shutdown <NOM_VM>
```

---

## 8. Déploiement distant / AWS (Terraform + `deploy/cloud.yml`)
Pour déployer sur AWS EC2, S3 et DynamoDB (au lieu du Cloud local) :
1. Installer `terraform >= 1.5.0` et `awscli` v2, exporter `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (et `AWS_SESSION_TOKEN` si compte temporaire).
2. Provisionner avec `infra/` :
   `terraform -chdir=infra init && terraform -chdir=infra apply -var="allowed_ssh_cidr=$(curl -fsSL https://checkip.amazonaws.com)/32" -var="ssh_public_key=$(cat ~/.ssh/id_ed25519.pub)"`
3. Chiffrer `deploy/group_vars/cloud/vault.yml` (`vault_cloud_edge_node_token`, `vault_cloud_admin_token`, `vault_cloud_internal_token`), puis déployer :
   `ansible-playbook -i deploy/inventory.aws.ini deploy/cloud.yml --vault-password-file .vault_pass`
4. Pointer `deploy/group_vars/edge/vars.yml` vers l'IP publique EC2 (`cloud_port: 443`) et relancer `deploy/edge.yml`.