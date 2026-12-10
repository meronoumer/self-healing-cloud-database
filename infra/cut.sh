#!/usr/bin/env bash
# Cut or restore the edge <-> cloud "internet" link in one of three ways.
#   down    : unplug the cloud's virtual network cable (host-side, libvirt)
#   reject  : cloud actively refuses database connections (TCP reset)
#   drop    : cloud silently ignores database packets (black hole)
#   restore : undo whichever cut is active
# Every action is logged to experiments/cuts.jsonl with a start and end
# timestamp (same epoch clock as Python's time.time()).
set -euo pipefail

CLOUD_VM=pg-cloud
CLOUD_MAC=52:54:00:90:3d:70
CLOUD_SSH=meron@10.10.0.20
SSH="ssh -o BatchMode=yes -o ConnectTimeout=3"
LOG=experiments/cuts.jsonl
REJECT_RULE="INPUT -p tcp --dport 5432 -j REJECT --reject-with tcp-reset"
DROP_RULE="INPUT -p tcp --dport 5432 -j DROP"

action="${1:-}"
t0=$(date +%s.%N)
case "$action" in
  down)
    virsh -c qemu:///system domif-setlink "$CLOUD_VM" "$CLOUD_MAC" down >/dev/null ;;
  reject)
    $SSH "$CLOUD_SSH" "sudo iptables -I $REJECT_RULE" ;;
  drop)
    $SSH "$CLOUD_SSH" "sudo iptables -I $DROP_RULE" ;;
  restore)
    virsh -c qemu:///system domif-setlink "$CLOUD_VM" "$CLOUD_MAC" up >/dev/null
    $SSH "$CLOUD_SSH" "while sudo iptables -D $REJECT_RULE 2>/dev/null; do :; done; \
                       while sudo iptables -D $DROP_RULE 2>/dev/null; do :; done; true" ;;
  *)
    echo "usage: $0 down|reject|drop|restore" >&2; exit 1 ;;
esac
t1=$(date +%s.%N)

mkdir -p experiments
printf '{"action": "%s", "t_start": %s, "t_end": %s}\n' "$action" "$t0" "$t1" >> "$LOG"
echo "$action done ($(python3 -c "print(round($t1 - $t0, 3))") s)"
