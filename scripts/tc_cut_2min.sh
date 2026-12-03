#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == "--restore" ]]; then
  CLOUD_IP="${2:-192.168.122.1}"
  CLOUD_PORT="${3:-8000}"
  iptables -D DOCKER-USER -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -j DROP 2>/dev/null || true
  iptables -D OUTPUT -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -j DROP 2>/dev/null || true
  echo "[WAN] Connexion vers ${CLOUD_IP}:${CLOUD_PORT} retablie !"
  exit 0
fi

CLOUD_IP="${1:-192.168.122.1}"
CLOUD_PORT="${2:-8000}"
DURATION="${3:-120}"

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
