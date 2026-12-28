#!/usr/bin/env bash
set -euo pipefail

# Execute en root via sudo : tout argument est valide avant usage (une valeur non
# numerique dans $(( )) permettait d'executer une commande).
die() { echo "[tc] $1" >&2; exit 2; }
check_target() {
  [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "adresse IPv4 invalide"
  [[ "$2" =~ ^[0-9]{1,5}$ ]] || die "port invalide"
}

if [[ "${1:-}" == "--restore" ]]; then
  CLOUD_IP="${2:-192.168.122.1}"
  CLOUD_PORT="${3:-8082}"
  check_target "$CLOUD_IP" "$CLOUD_PORT"
  iptables -D DOCKER-USER -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -j DROP 2>/dev/null || true
  iptables -D OUTPUT -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -j DROP 2>/dev/null || true
  echo "[WAN] Connexion vers ${CLOUD_IP}:${CLOUD_PORT} retablie !"
  exit 0
fi

CLOUD_IP="${1:-192.168.122.1}"
CLOUD_PORT="${2:-8082}"
DURATION="${3:-120}"
check_target "$CLOUD_IP" "$CLOUD_PORT"
[[ "$DURATION" =~ ^[1-9][0-9]{0,3}$ ]] || die "duree invalide (1 a 9999 secondes)"

cleanup() {
  /usr/local/sbin/tc_cut_2min.sh --restore "$CLOUD_IP" "$CLOUD_PORT"
  systemctl stop vidp-wan-restore.timer vidp-wan-restore.service 2>/dev/null || true
  systemctl reset-failed vidp-wan-restore.timer vidp-wan-restore.service 2>/dev/null || true
}
trap cleanup EXIT

systemctl stop vidp-wan-restore.timer vidp-wan-restore.service 2>/dev/null || true
systemctl reset-failed vidp-wan-restore.timer vidp-wan-restore.service 2>/dev/null || true

systemd-run --unit=vidp-wan-restore --on-active="$((DURATION + 10))s" \
  /usr/local/sbin/tc_cut_2min.sh --restore "$CLOUD_IP" "$CLOUD_PORT" >/dev/null

iptables -I DOCKER-USER 1 -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -j DROP
iptables -I OUTPUT 1 -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -j DROP

echo "[WAN] COUPURE ACTIVE vers ${CLOUD_IP}:${CLOUD_PORT} pendant ${DURATION}s (filet systemd-run arme a $((DURATION + 10))s)..."
sleep "$DURATION"
