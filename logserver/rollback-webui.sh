#!/usr/bin/env bash
# Remove the management web page from log-server01: service, helper, sudoers line, firewall rule
# and the web app copy. Grafana, Loki, the alert rules and the mail settings stay as they are.
# Settings, admin account and certificate in /etc/honeypot-ui and /var/lib/honeypot-ui are kept
# unless you pass --purge.
# Run from the cloned repo:  sudo bash logserver/rollback-webui.sh [--purge]
set -euo pipefail

PURGE="${1:-}"
die() { echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "run with sudo"

echo "== 1. Stop and disable the page"
systemctl disable --now honeypot-ui >/dev/null 2>&1 || true
rm -f /etc/systemd/system/honeypot-ui.service /etc/systemd/system/hp-apply-logserver.service
systemctl daemon-reload

echo "== 2. Remove the helper, its sudoers line and the web app copy"
rm -f /usr/local/sbin/hp-apply-logserver /etc/sudoers.d/honeypot-ui
rm -rf /usr/local/share/honeypot-ui /opt/honeypot-ui

echo "== 3. Firewall rules for port 8443"
for src in 192.168.10.10 192.168.20.10; do
  ufw delete allow from "$src" to any port 8443 proto tcp >/dev/null 2>&1 || true
done

if [ "$PURGE" = "--purge" ]; then
  echo "== 4. Purge settings, admin account, certificate and apply files"
  rm -rf /etc/honeypot-ui /var/lib/honeypot-ui
  if id honeypot-ui >/dev/null 2>&1; then userdel honeypot-ui; fi
else
  echo "== 4. Kept: /etc/honeypot-ui (settings, admin account, certificate) and /var/lib/honeypot-ui"
  echo "     Add --purge to remove them too."
fi

echo
echo "Done. The management page is removed. Grafana, Loki and the alert rules are unchanged."
