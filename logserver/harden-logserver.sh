#!/usr/bin/env bash
# Log server hardening after the 30 Nov 2026 incident: Loki wrote 7.9 GB to /var/log/syslog,
# the disk filled, Loki stopped and Grafana restarted 74 times without anyone being told.
#   1. Loki logs at warn instead of info.
#   2. Loki and Grafana stay out of /var/log/syslog (no size cap); they remain in the journal.
#   3. The journal is capped at 500 MB and always leaves 2 GB free.
#   4. A heartbeat pushes the disk usage to Loki every 5 minutes; the alert rule
#      "Log server disk or Loki problem" emails above 85 % or when the heartbeat stops.
# Run from the cloned repo on log-server01:  sudo bash logserver/harden-logserver.sh
# Safe to run again.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=appliance/lib.sh
. "$HERE/../appliance/lib.sh"
SYS="$HERE/system"
BACKUP="/root/logserver-backup-$(date +%Y%m%d-%H%M%S)"

die() { echo "STOP: $*" >&2; exit 1; }
trap 'echo "STOP: unexpected error on line $LINENO (exit $?)." >&2' ERR

echo "== 1. Preflight (nothing is changed yet)"
[ "$(id -u)" -eq 0 ] || die "run with sudo"
for f in "$HERE/loki/config.yml" "$SYS/10-honeypot-stack.conf" "$SYS/50-honeypot-journal-size.conf" \
         "$SYS/logserver-health.sh" "$SYS/logserver-health.service" "$SYS/logserver-health.timer" \
         "$HERE/update-alert-rules.sh"; do
  [ -f "$f" ] || die "missing $f (git pull?)"
done
command -v rsyslogd >/dev/null || die "rsyslogd not found"
[ -f /etc/grafana/provisioning/alerting/trapster-alerts.yaml ] || die "email alerts not set up yet: run setup-email-alerts.sh first"
df -h / | sed 's/^/  /'

echo "== 2. Back up to $BACKUP"
mkdir -p "$BACKUP"
cp -a /etc/loki/config.yml "$BACKUP/loki-config.yml"
journalctl --disk-usage > "$BACKUP/journal-usage.txt" 2>&1 || true
echo "  saved loki config"

echo "== 3. Loki: log level warn"
hp_render_loki "$HERE/loki/config.yml" > /etc/loki/config.yml
chown root:loki /etc/loki/config.yml
chmod 0640 /etc/loki/config.yml
systemctl restart loki
for _ in $(seq 1 30); do curl -fs -m 2 http://127.0.0.1:3100/ready >/dev/null 2>&1 && break; sleep 2; done
if ! curl -fs -m 2 http://127.0.0.1:3100/ready >/dev/null 2>&1; then
  echo "  Loki not ready with the new config; restoring the old one"
  install -o root -g loki -m 0640 "$BACKUP/loki-config.yml" /etc/loki/config.yml
  systemctl restart loki
  die "Loki rejected the new config: journalctl -u loki -n 30 --no-pager"
fi
echo "  Loki ready, log_level: $(grep -E '^\s*log_level:' /etc/loki/config.yml | awk '{print $2}')"

echo "== 4. Keep Loki and Grafana out of /var/log/syslog"
install -o root -g root -m 0644 "$SYS/10-honeypot-stack.conf" /etc/rsyslog.d/10-honeypot-stack.conf
if ! rsyslogd -N1 >/dev/null 2>"$BACKUP/rsyslog-check.txt"; then
  cat "$BACKUP/rsyslog-check.txt"
  rm -f /etc/rsyslog.d/10-honeypot-stack.conf
  die "rsyslog rejected the drop-in (output above); removed it again"
fi
systemctl restart rsyslog
echo "  rsyslog restarted; Loki and Grafana now log to the journal only"

echo "== 5. Cap the journal (500 MB, keep 2 GB free)"
install -d -o root -g root -m 0755 /etc/systemd/journald.conf.d
install -o root -g root -m 0644 "$SYS/50-honeypot-journal-size.conf" /etc/systemd/journald.conf.d/50-honeypot-journal-size.conf
systemctl restart systemd-journald
journalctl --vacuum-size=500M >/dev/null 2>&1 || true
echo "  $(journalctl --disk-usage 2>&1)"

echo "== 6. Heartbeat: disk usage to Loki every 5 minutes"
install -o root -g root -m 0755 "$SYS/logserver-health.sh" /usr/local/sbin/logserver-health.sh
install -o root -g root -m 0644 "$SYS/logserver-health.service" /etc/systemd/system/logserver-health.service
install -o root -g root -m 0644 "$SYS/logserver-health.timer" /etc/systemd/system/logserver-health.timer
systemctl daemon-reload
systemctl enable --now --quiet logserver-health.timer
systemctl start logserver-health.service || die "first heartbeat failed: journalctl -u logserver-health -n 20 --no-pager"
sleep 3
HB="$(curl -fsG -m 10 http://127.0.0.1:3100/loki/api/v1/query \
      --data-urlencode 'query=max(max_over_time({job="logserver-health"} | json disk_used_pct="disk_used_pct" | unwrap disk_used_pct [15m]))' \
      | grep -oE '"value":\[[^]]*\]' || true)"
[ -n "$HB" ] || die "heartbeat not found in Loki yet; check journalctl -u logserver-health -n 20 --no-pager"
echo "  heartbeat in Loki: $HB  (second value = disk used %)"

echo "== 7. Alert rule 'Log server disk or Loki problem'"
bash "$HERE/update-alert-rules.sh"

echo
echo "OK: log server hardened."
echo "  Loki at warn; Loki/Grafana not in /var/log/syslog; journal capped; heartbeat every 5 min;"
echo "  email when the disk passes 85 % or Loki stops. Backup: $BACKUP"
df -h / | sed 's/^/  /'
