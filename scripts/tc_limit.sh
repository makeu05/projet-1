#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-5}"
CLOUD_IP="${2:-192.168.122.1}"
CLOUD_PORT="${3:-8082}"
DELAY_MS="${4:-0}"
LOSS_PCT="${5:-0}"

die() { echo "[tc] $1" >&2; exit 2; }
[[ "$ACTION" == "reset" || "$ACTION" =~ ^[0-9]{1,5}$ ]] || die "debit invalide"
[[ "$CLOUD_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "adresse IPv4 invalide"
[[ "$CLOUD_PORT" =~ ^[0-9]{1,5}$ ]] || die "port invalide"
[[ "$DELAY_MS" =~ ^[0-9]{1,5}$ ]] || die "delai invalide"
[[ "$LOSS_PCT" =~ ^[0-9]{1,2}(\.[0-9]+)?$ ]] || die "perte invalide"

IFACE=$(ip route get "$CLOUD_IP" | awk '{for(i=1;i<=NF;i++) if($i=="dev") {print $(i+1); exit}}')

if [[ "$ACTION" == "reset" ]]; then
  tc qdisc del dev "$IFACE" root 2>/dev/null || true
  echo "[tc] Bridage supprime sur $IFACE"
  exit 0
fi

RATE_MBIT="$ACTION"
tc qdisc del dev "$IFACE" root 2>/dev/null || true
tc qdisc add dev "$IFACE" root handle 1: htb default 20 r2q 10
tc class add dev "$IFACE" parent 1: classid 1:10 htb rate "${RATE_MBIT}mbit" ceil "${RATE_MBIT}mbit"
tc class add dev "$IFACE" parent 1: classid 1:20 htb rate 1000mbit quantum 15000

if [[ "$DELAY_MS" != "0" || "$LOSS_PCT" != "0" ]]; then
  NETEM_ARGS=()
  [[ "$DELAY_MS" != "0" ]] && NETEM_ARGS+=(delay "${DELAY_MS}ms")
  [[ "$LOSS_PCT" != "0" ]] && NETEM_ARGS+=(loss "${LOSS_PCT}%")
  tc qdisc add dev "$IFACE" parent 1:10 handle 10: netem "${NETEM_ARGS[@]}"
fi

tc filter add dev "$IFACE" protocol ip parent 1:0 prio 1 u32 \
  match ip protocol 6 0xff \
  match ip dst "${CLOUD_IP}/32" \
  match ip dport "${CLOUD_PORT}" 0xffff \
  flowid 1:10

echo "[tc] $IFACE bride a ${RATE_MBIT} Mbit/s (delay=${DELAY_MS}ms, loss=${LOSS_PCT}%) vers ${CLOUD_IP}:${CLOUD_PORT}"
