#!/usr/bin/env bash
# Install the pull agent on linux-server01 (VM 102). The agent fetches the honeypot's files from the
# management page on log-server01 (VM 104) every minute and applies them only when they change.
# Run from the cloned repo:  sudo bash honeypot/setup-pull-agent.sh SHA256:AA:BB:...
# The fingerprint is printed by logserver/install-webui.sh on VM 104. It pins the certificate.
# Nothing is applied by this script: the page must be saved once before a file exists to pull.
# Undo: sudo bash honeypot/rollback-pull-agent.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
LOG_HOST=192.168.20.20
LOG_PORT=8443
CA=/etc/hp-pull/log-server.pem
STATE=/var/lib/hp-pull
EXPECT="${1:-}"

die() { echo "STOP: $*" >&2; exit 1; }
trap 'echo "STOP: unexpected error on line $LINENO (exit $?)." >&2' ERR

echo "== 1. Preflight (nothing is changed yet)"
[ "$(id -u)" -eq 0 ] || die "run with sudo"
[ -n "$EXPECT" ] || die "give the certificate fingerprint printed on VM 104: sudo bash honeypot/setup-pull-agent.sh SHA256:..."
for f in "$HERE/hp-pull" "$HERE/hp-apply-honeypot" "$HERE/hp-pull.service" "$HERE/hp-pull.timer"; do
  [ -f "$f" ] || die "missing $f (git pull?)"
done
for c in curl netplan nft python3 flock; do command -v "$c" >/dev/null || die "$c not found"; done
for svc in trapster alloy hp-scan-sensor; do
  systemctl is-active --quiet "$svc" || die "$svc is not active: fix that first"
done
echo "  files present, tools present, trapster / alloy / hp-scan-sensor active"

echo "== 2. Pin the log server's certificate"
TMP_CERT="$(mktemp)"
trap 'rm -f "$TMP_CERT"' EXIT
timeout 15 openssl s_client -connect "$LOG_HOST:$LOG_PORT" -servername "$LOG_HOST" </dev/null 2>/dev/null \
  | openssl x509 -outform PEM > "$TMP_CERT" 2>/dev/null || die "could not read the certificate from $LOG_HOST:$LOG_PORT"
GOT="$(openssl x509 -in "$TMP_CERT" -noout -fingerprint -sha256 | sed 's/^.*=//')"
WANT="$(printf '%s' "$EXPECT" | sed 's/^SHA256://I')"
[ "${GOT^^}" = "${WANT^^}" ] || die "the certificate fingerprint is $GOT, not the one you gave ($WANT). Nothing was installed."
echo "  fingerprint matches: $GOT"

echo "== 3. Install"
install -d -m 0700 /etc/hp-pull "$STATE" "$STATE/applied" "$STATE/incoming" /var/backups/hp-pull
install -o root -g root -m 0644 "$TMP_CERT" "$CA"
install -o root -g root -m 0750 "$HERE/hp-pull" /usr/local/sbin/hp-pull
install -o root -g root -m 0750 "$HERE/hp-apply-honeypot" /usr/local/sbin/hp-apply-honeypot
install -o root -g root -m 0644 "$HERE/hp-pull.service" /etc/systemd/system/hp-pull.service
install -o root -g root -m 0644 "$HERE/hp-pull.timer" /etc/systemd/system/hp-pull.timer
systemctl daemon-reload

echo "== 4. Start the timer"
systemctl enable --now hp-pull.timer >/dev/null
systemctl is-active --quiet hp-pull.timer || die "hp-pull.timer did not start"
echo "  timer active; the first pull runs about 2 minutes after boot and then every minute"

echo
echo "Done. Watch it:    sudo journalctl -u hp-pull -n 20 --no-pager"
echo "Undo:              sudo bash honeypot/rollback-pull-agent.sh"
