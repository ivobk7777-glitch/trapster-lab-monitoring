#!/usr/bin/env bash
# Install the management web page on log-server01 (VM 104), live mode: HTTPS on 8443 only.
# Packages come from the Ubuntu archive (no pip). The page runs as the honeypot-ui user; the only
# privileged step is one sudoers line that starts the apply helper.
# Run from the cloned repo:  sudo bash logserver/install-webui.sh
# Safe to run again (the certificate and the admin account are kept).
# Undo:                      sudo bash logserver/rollback-webui.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=appliance/lib.sh
. "$HERE/../appliance/lib.sh"
REPO="$(cd "$HERE/.." && pwd)"
ADDR="$HP_LOG_HOST"                       # the pull agent uses this address; it is in the certificate
BIND="$ADDR"
SAN="IP:$ADDR"
AGENT_CLIENTS=192.168.20.10
ALLOW_FROM="192.168.10.10 192.168.20.10"
if [ "$HP_ONE_BOX" = 1 ]; then
  # The agent comes in over loopback and the administrator over the management interface.
  # hp-firewall refuses 8443 on the decoy interface.
  BIND=0.0.0.0
  SAN="IP:$ADDR,IP:$HP_PUBLIC_HOST"
  AGENT_CLIENTS=127.0.0.1
  ALLOW_FROM=""
fi
APP=/opt/honeypot-ui
ETC=/etc/honeypot-ui
VAR=/var/lib/honeypot-ui
export DEBIAN_FRONTEND=noninteractive

die() { echo "STOP: $*" >&2; exit 1; }
trap 'echo "STOP: unexpected error on line $LINENO (exit $?)." >&2' ERR

echo "== 1. Preflight (nothing is changed yet)"
[ "$(id -u)" -eq 0 ] || die "run with sudo"
for f in "$REPO/webui/app/app.py" "$REPO/webui/engine/appliance.py" "$REPO/webui/appliance.example.json" \
         "$HERE/hp-apply-logserver" "$HERE/hp-apply-logserver.service" "$HERE/honeypot-ui.service" \
         "$HERE/grafana/provisioning/alerting/trapster-alerts.yaml"; do
  [ -f "$f" ] || die "missing $f (git pull?)"
done
[ -d "$REPO/webui/personas" ] || die "missing $REPO/webui/personas (git pull?)"
ADDRS="$(ip -4 -o addr show)"
case "$ADDRS" in *"inet $ADDR/"*) ;; *) die "this machine does not have $ADDR (is this VM 104?)" ;; esac
if [ "$HP_ONE_BOX" = 1 ]; then
  systemctl is-active --quiet hp-firewall || die "the appliance firewall is not running: finish appliance/setup-appliance.sh first"
  [ -f "$HP_SEED" ] || die "$HP_SEED is missing: run appliance/setup-appliance.sh first"
fi
systemctl is-active --quiet grafana-server || die "grafana-server is not running: run install-logserver.sh first"
[ -f /etc/default/grafana-server ] || die "/etc/default/grafana-server is missing"
echo "  repo files present, $ADDR is on this machine, Grafana is running"

echo "== 2. Packages (Ubuntu archive)"
apt-get update
apt-get install -y python3-flask gunicorn sudo openssl
[ -x /usr/bin/gunicorn ] || die "/usr/bin/gunicorn not found after install"
python3 -c 'import flask' || die "python3 cannot import flask"

echo "== 3. User and directories"
id honeypot-ui >/dev/null 2>&1 || useradd --system --home-dir "$VAR" --shell /usr/sbin/nologin honeypot-ui
install -d -o root -g root -m 0755 "$APP"
install -d -o honeypot-ui -g honeypot-ui -m 0750 "$ETC"
install -d -o root -g honeypot-ui -m 0750 "$ETC/tls"
install -d -o honeypot-ui -g honeypot-ui -m 0750 "$VAR"
install -d -o honeypot-ui -g honeypot-ui -m 0700 "$VAR/apply"

echo "== 4. Web app, copied from the repo"
rm -rf "$APP/app" "$APP/engine" "$APP/personas"
cp -a "$REPO/webui/app" "$REPO/webui/engine" "$REPO/webui/personas" "$REPO/webui/appliance.example.json" "$APP/"
if [ "$HP_ONE_BOX" = 1 ]; then install -m 0644 "$HP_SEED" "$APP/appliance.example.json"; fi   # starting settings
find "$APP" -name __pycache__ -type d -prune -exec rm -rf {} +
chown -R root:root "$APP"
chmod -R u=rwX,go=rX "$APP"
install -d -o root -g root -m 0755 /usr/local/share/honeypot-ui
hp_render_rules "$HERE/grafana/provisioning/alerting/trapster-alerts.yaml" > /usr/local/share/honeypot-ui/trapster-alerts.yaml
chmod 0644 /usr/local/share/honeypot-ui/trapster-alerts.yaml
install -o root -g root -m 0750 "$HERE/hp-apply-logserver" /usr/local/sbin/hp-apply-logserver
install -o root -g root -m 0644 "$HERE/honeypot-ui.service" /etc/systemd/system/honeypot-ui.service
install -o root -g root -m 0644 "$HERE/hp-apply-logserver.service" /etc/systemd/system/hp-apply-logserver.service
printf 'BIND_ADDRESS=%s\nHP_AGENT_CLIENTS=%s\n' "$BIND" "$AGENT_CLIENTS" > "$ETC/env"
chown root:honeypot-ui "$ETC/env"
chmod 0640 "$ETC/env"

echo "== 5. HTTPS certificate (self-signed, kept if it exists)"
if [ -f "$ETC/tls/key.pem" ]; then
  echo "  certificate already exists: kept"
else
  openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
    -keyout "$ETC/tls/key.pem" -out "$ETC/tls/cert.pem" \
    -subj "/CN=log-server01" -addext "subjectAltName=$SAN" 2>/dev/null
  echo "  certificate created"
fi
chown root:honeypot-ui "$ETC/tls/key.pem"
chmod 0640 "$ETC/tls/key.pem"
chmod 0644 "$ETC/tls/cert.pem"

echo "== 6. Sudoers: the page may start the apply helper and nothing else"
TMP_SUDO="$(mktemp)"
printf '%s\n' "honeypot-ui ALL=(root) NOPASSWD: /usr/bin/systemctl start hp-apply-logserver.service" > "$TMP_SUDO"
if ! visudo -cf "$TMP_SUDO" >/dev/null; then rm -f "$TMP_SUDO"; die "sudoers line failed the visudo check"; fi
install -o root -g root -m 0440 "$TMP_SUDO" /etc/sudoers.d/honeypot-ui
rm -f "$TMP_SUDO"

echo "== 7. Firewall: port 8443 only from the management side"
for src in $ALLOW_FROM; do
  ufw allow from "$src" to any port 8443 proto tcp comment 'honeypot management page' >/dev/null
done
if [ "$HP_ONE_BOX" = 1 ]; then hp_check_exposure || die "management ports would be visible on the decoy interface"; else ufw status; fi

echo "== 8. Start the page (live mode)"
systemctl daemon-reload
systemctl enable honeypot-ui >/dev/null
systemctl restart honeypot-ui
sleep 5
if ! systemctl is-active --quiet honeypot-ui; then
  journalctl -u honeypot-ui -n 30 --no-pager
  die "honeypot-ui did not start (log above)"
fi

echo "== 9. Checks"
CODE="$(curl -sk -o /dev/null -w '%{http_code}' https://$ADDR:8443/login || true)"
case "$CODE" in
  200|302) echo "  HTTPS answers on 8443 (HTTP $CODE)" ;;
  *) die "HTTPS on 8443 answered with HTTP $CODE (journalctl -u honeypot-ui -n 50)" ;;
esac
if sudo -n -u honeypot-ui sudo -n -l /usr/bin/systemctl start hp-apply-logserver.service >/dev/null 2>&1; then
  echo "  sudo rule for the apply helper works"
else
  echo "  WARNING: honeypot-ui cannot run the apply helper through sudo; check /etc/sudoers.d/honeypot-ui"
fi

echo
echo "Certificate fingerprint (give it to setup-pull-agent.sh on VM 102):"
openssl x509 -in "$ETC/tls/cert.pem" -noout -fingerprint -sha256
echo
echo "Done. From the management network, open https://$HP_PUBLIC_HOST:8443/ and accept the certificate warning (self-signed)."
echo "The first visit asks you to create the administrator account (not admin or root, at least 15 characters)."
echo "Undo: sudo bash logserver/rollback-webui.sh"
