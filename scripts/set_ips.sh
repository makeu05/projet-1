#!/usr/bin/env bash
# Adapte le depot aux adresses fournies le jour de la demo.
# Usage : ./scripts/set_ips.sh <IP_EDGE> <IP_CLOUD> <USER_SSH_EDGE>
set -euo pipefail
cd "$(dirname "$0")/.."
ip_re='^([0-9]{1,3}\.){3}[0-9]{1,3}$'
[[ $# -eq 3 && "$1" =~ $ip_re && "$2" =~ $ip_re && "$3" =~ ^[a-z_][a-z0-9_-]*$ ]] || {
  echo "Usage : $0 <IP_EDGE> <IP_CLOUD> <USER_SSH_EDGE>" >&2; exit 2; }
sed -i -E "s/^(edge-vm-01 ansible_host=)[^ ]+ (ansible_user=).*/\1$1 \2$3/" deploy/inventory.ini
sed -i -E "s/^(edge_ip: ).*/\1\"$1\"/; s/^(cloud_ip: ).*/\1\"$2\"/" deploy/group_vars/edge/vars.yml
# Cibles Prometheus distantes uniquement (les cibles localhost restent).
sed -i -E "s/\"([0-9]{1,3}\.){3}[0-9]{1,3}:(8081|9100|9435|9105)\"/\"$1:\2\"/" monitoring/prometheus.yml
echo "Edge=$3@$1  Cloud=$2"
echo "Benchmarks : export VIDP_VM_HOST=$3@$1 VIDP_CLOUD_IP=$2"
