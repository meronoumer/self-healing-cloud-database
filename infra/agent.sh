#!/usr/bin/env bash
# Start / stop / check the sync agent on the edge VM.
#   infra/agent.sh start [agent flags...]   e.g. start --profile tuned --batch-size 50
#   infra/agent.sh stop
#   infra/agent.sh status
set -euo pipefail
EDGE=meron@192.168.122.92
case "${1:-}" in
  start)
    shift
    ssh "$EDGE" "pkill -f '^python3 .*sync_agent' || true; sleep 1; nohup python3 ~/sync_agent.py $* > ~/agent.out 2>&1 &"
    sleep 1
    ssh "$EDGE" "pgrep -af '^python3 .*sync_agent' || { echo 'agent failed to start:'; cat ~/agent.out; exit 1; }" ;;
  stop)
    ssh "$EDGE" "pkill -f '^python3 .*sync_agent' || true; sleep 1; pgrep -af '^python3 .*sync_agent' || echo 'agent stopped'" ;;
  status)
    ssh "$EDGE" "pgrep -af '^python3 .*sync_agent' || echo 'no agent running'" ;;
  *)
    echo "usage: $0 start [flags] | stop | status" >&2; exit 1 ;;
esac
