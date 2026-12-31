#!/usr/bin/env bash
# Install the pull agent on linux-server01 (VM 102). The agent fetches the honeypot's files from the
# management page on log-server01 (VM 104) every minute and applies them only when they change.
# Run from the cloned repo:  sudo bash honeypot/setup-pull-agent.sh SHA256:AA:BB:...
# The fingerprint is printed by logserver/install-webui.sh on VM 104. It pins the certificate.
# Nothing is applied by this script: the page must be saved once before a file exists to pull.
# Undo: sudo bash honeypot/rollback-pull-agent.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=appliance/lib.sh
. "$HERE/../appliance/lib.sh"
LOG_HOST="$HP_LOG_HOST"
LOG_PORT=8443
CA=/etc/hp-pull/log-server.pem
STATE=/var/lib/hp-pull
EXPECT="${1:-}"
# Must match NETPLAN_FILE in hp-apply-honeypot.
NETPLAN_FILE=/etc/netplan/00-installer-config.yaml
NETPLAN_NAME="${NETPLAN_FILE##*/}"
CI_DROPIN=/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg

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

echo "== 3. netplan: make sure nothing is read after $NETPLAN_NAME"
# netplan reads every file in /etc/netplan in lexical order and the last one wins. Ubuntu's
# Raspberry Pi image boots from 50-cloud-init.yaml, which sorts AFTER 00-installer-config.yaml:
# the decoy address would be written, validated, applied, and then silently overridden by
# cloud-init's DHCP, with every check in hp-apply-honeypot still passing.
if [ -d /etc/cloud ]; then
  if [ -f "$CI_DROPIN" ] && grep -q 'config: *disabled' "$CI_DROPIN"; then
    echo "  cloud-init was already told not to write network config"
  else
    install -d -m 0755 "$(dirname "$CI_DROPIN")"
    printf 'network: {config: disabled}\n' > "$CI_DROPIN"
    chmod 0644 "$CI_DROPIN"
    echo "  cloud-init told not to write network config ($CI_DROPIN)"
  fi
fi
mapfile -t LATER < <(find /etc/netplan -maxdepth 1 -type f \( -name '*.yaml' -o -name '*.yml' \) \
                       -printf '%f\n' 2>/dev/null | sort | awk -v n="$NETPLAN_NAME" '$0 > n')
if [ "${#LATER[@]}" -eq 0 ]; then
  echo "  nothing in /etc/netplan is read after $NETPLAN_NAME"
elif [ ! -f "$NETPLAN_FILE" ] && [ "${#LATER[@]}" -eq 1 ]; then
  # Nothing of ours yet (a fresh Pi). Rename instead of deleting, so the address the machine is
  # using right now is exactly the address it keeps.
  mv "/etc/netplan/${LATER[0]}" "$NETPLAN_FILE"
  chmod 0600 "$NETPLAN_FILE"
  netplan generate || die "netplan rejected $NETPLAN_FILE after the rename; put ${LATER[0]} back by hand"
  echo "  renamed ${LATER[0]} to $NETPLAN_NAME (same contents: the address does not change)"
else
  NP_BACKUP="/var/backups/hp-pull/netplan-pre-agent-$(date +%Y%m%d-%H%M%S)"
  install -d -m 0700 "$NP_BACKUP"
  for f in "${LATER[@]}"; do mv "/etc/netplan/$f" "$NP_BACKUP/$f"; done
  echo "  moved ${LATER[*]} to $NP_BACKUP"
  put_back() {
    for f in "${LATER[@]}"; do mv "$NP_BACKUP/$f" "/etc/netplan/$f"; done
    netplan apply || true
  }
  if ! { netplan generate && netplan apply; }; then
    put_back
    die "netplan rejected the configuration without ${LATER[*]}; they are back and nothing was installed"
  fi
  sleep 5
  if timeout 15 openssl s_client -connect "$LOG_HOST:$LOG_PORT" </dev/null >/dev/null 2>&1; then
    echo "  netplan applied and the log server is still reachable"
  else
    put_back
    die "the log server became unreachable without ${LATER[*]}; they are back and nothing was installed"
  fi
fi

echo "== 4. Install"
install -d -m 0700 /etc/hp-pull "$STATE" "$STATE/applied" "$STATE/incoming" /var/backups/hp-pull
install -o root -g root -m 0644 "$TMP_CERT" "$CA"
install -o root -g root -m 0750 "$HERE/hp-pull" /usr/local/sbin/hp-pull
install -o root -g root -m 0750 "$HERE/hp-apply-honeypot" /usr/local/sbin/hp-apply-honeypot
install -o root -g root -m 0644 "$HERE/hp-pull.service" /etc/systemd/system/hp-pull.service
install -o root -g root -m 0644 "$HERE/hp-pull.timer" /etc/systemd/system/hp-pull.timer
systemctl daemon-reload

echo "== 5. Start the timer"
systemctl enable --now hp-pull.timer >/dev/null
systemctl is-active --quiet hp-pull.timer || die "hp-pull.timer did not start"
echo "  timer active; the first pull runs about 2 minutes after boot and then every minute"

echo
echo "Done. Watch it:    sudo journalctl -u hp-pull -n 20 --no-pager"
echo "Undo:              sudo bash honeypot/rollback-pull-agent.sh"
