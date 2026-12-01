#!/usr/bin/env bash
# Log server heartbeat: every 5 minutes, push the root disk usage to Loki as one JSON line
# (job="logserver-health"). The Grafana rule "Log server disk or Loki problem" emails when the disk
# passes 85 % or when no heartbeat arrives (Loki down, or this timer stopped).
# Installed to /usr/local/sbin/ by logserver/harden-logserver.sh; run by logserver-health.timer.
set -euo pipefail

USED_PCT="$(df --output=pcent / | tail -n 1 | tr -dc '0-9')"
AVAIL_MB="$(df --output=avail -BM / | tail -n 1 | tr -dc '0-9')"
LOKI_LIB_MB="$(du -sm /var/lib/loki 2>/dev/null | cut -f1 || echo 0)"
SYSLOG_MB="$(du -sm /var/log/syslog 2>/dev/null | cut -f1 || echo 0)"
NOW_NS="$(date +%s%N)"
LINE="{\"disk_used_pct\":${USED_PCT},\"disk_avail_mb\":${AVAIL_MB},\"loki_data_mb\":${LOKI_LIB_MB:-0},\"syslog_mb\":${SYSLOG_MB:-0}}"
BODY="{\"streams\":[{\"stream\":{\"job\":\"logserver-health\",\"host\":\"log-server01\"},\"values\":[[\"${NOW_NS}\",$(printf '%s' "$LINE" | sed 's/"/\\"/g; s/^/"/; s/$/"/')]]}]}"

if ! curl -fsS -m 10 -H 'Content-Type: application/json' -X POST --data "$BODY" \
     http://127.0.0.1:3100/loki/api/v1/push; then
  logger -t logserver-health -p user.warning "could not push heartbeat to Loki: $LINE"
  exit 1
fi
