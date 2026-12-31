#!/usr/bin/env bash
# Install Trapster on a fresh machine, straight into the unprivileged layout: code in /opt owned by
# root, running as the system user "trapster" with only CAP_NET_BIND_SERVICE.
# For the one-box appliance. The lab VM was migrated with setup-unprivileged.sh instead.
# Same Trapster version as the lab (commit below), same starting config, on the appliance's interface.
# Order: appliance/setup-appliance.sh (and --keep), logserver/install-logserver.sh,
#        honeypot/install-alloy.sh, then this.
# Run from the cloned repo:  sudo bash honeypot/install-trapster.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=appliance/lib.sh
. "$HERE/../appliance/lib.sh"
UPSTREAM=https://github.com/0xBallpoint/trapster-community.git
COMMIT=8c2aa394e1b04dfbdaa45ee4c270e3365fb76958
NEW=/opt/trapster-community
CONF="$NEW/trapster.generated.conf"
LOG=/var/log/trapster-community.log
export DEBIAN_FRONTEND=noninteractive

die() { echo "STOP: $*" >&2; exit 1; }
trap 'echo "STOP: unexpected error on line $LINENO (exit $?)." >&2' ERR

echo "== 1. Preflight (nothing is changed yet)"
[ "$(id -u)" -eq 0 ] || die "run with sudo"
[ "$HP_ONE_BOX" = 1 ] || die "this machine is not set up as a one-box appliance: run appliance/setup-appliance.sh first"
[ ! -e "$NEW" ] || die "$NEW already exists; check it, then: sudo rm -rf $NEW"
for f in trapster.service hp-wait-timesync hp-wait-timesync.service trapster.generated.conf logrotate-trapster-community \
         ../appliance/hp-wait-decoy ../appliance/trapster-decoy.conf; do
  [ -f "$HERE/$f" ] || die "missing $HERE/$f (git pull?)"
done
[ -z "$(ss -tlnH 'sport = :22')" ] || die "SSH still uses port 22, which the decoy needs: finish appliance/setup-appliance.sh with --keep"
grep -q 'inet ' <<< "$(ip -4 -o addr show dev "$HP_DECOY_IF" scope global)" || die "$HP_DECOY_IF has no address"
systemctl is-active --quiet hp-firewall || die "the appliance firewall is not running"
echo "  port 22 is free, $HP_DECOY_IF has an address, firewall active"

echo "== 2. Packages and user"
apt-get update
apt-get install -y git python3-venv acl
id trapster >/dev/null 2>&1 \
  || useradd --system --user-group --home-dir /var/lib/trapster --no-create-home --shell /usr/sbin/nologin trapster

echo "== 3. Trapster ${COMMIT:0:7}, the version the lab runs"
SRC="$(mktemp -d)"
trap 'rm -rf "$SRC"' EXIT
git clone --quiet "$UPSTREAM" "$SRC/trapster"
git -C "$SRC/trapster" checkout --quiet "$COMMIT" || die "commit $COMMIT not found upstream"
rm -rf "$SRC/trapster/.git"
cp -a "$SRC/trapster" "$NEW"

echo "== 4. Python packages (ready-made ARM builds only: compiling on a Pi takes very long)"
python3 -m venv "$NEW/venv"
"$NEW/venv/bin/pip" install --quiet --only-binary=:all: -r "$NEW/requirements.txt" \
  || { rm -rf "$NEW"; die "pip install failed (internet?); $NEW was removed, run this again"; }
"$NEW/venv/bin/pip" freeze > "$NEW/requirements.lock"
"$NEW/venv/bin/python" -m compileall -q "$NEW/main.py" "$NEW/trapster" || true
echo "  $(wc -l < "$NEW/requirements.lock") packages, versions recorded in $NEW/requirements.lock"

echo "== 5. Config and ownership"
hp_render_trapster "$HERE/trapster.generated.conf" > "$CONF"
grep -qF "\"interface\": \"$HP_DECOY_IF\"" "$CONF" || die "could not set the interface in $CONF"
chown -R root:root "$NEW"
chmod -R u=rwX,go=rX "$NEW"
for d in "$NEW/trapster/data/ssh" "$NEW/trapster/data/ssl"; do
  mkdir -p "$d"
  chown -R trapster:trapster "$d"
  find "$d" -type d -exec chmod 700 {} +
  find "$d" -type f -exec chmod 600 {} +
done
touch "$LOG"
chown trapster:trapster "$LOG"
chmod 640 "$LOG"
if id alloy >/dev/null 2>&1; then setfacl -m u:alloy:r "$LOG"; fi
install -o root -g root -m 0644 "$HERE/logrotate-trapster-community" /etc/logrotate.d/trapster-community

echo "== 6. Service"
install -o root -g root -m 0750 "$HERE/hp-wait-timesync" /usr/local/sbin/hp-wait-timesync
install -o root -g root -m 0644 "$HERE/hp-wait-timesync.service" /etc/systemd/system/hp-wait-timesync.service
install -o root -g root -m 0755 "$HERE/../appliance/hp-wait-decoy" /usr/local/sbin/hp-wait-decoy
install -o root -g root -m 0644 "$HERE/trapster.service" /etc/systemd/system/trapster.service
install -D -o root -g root -m 0644 "$HERE/../appliance/trapster-decoy.conf" /etc/systemd/system/trapster.service.d/10-decoy.conf
systemctl daemon-reload
systemctl enable --quiet hp-wait-timesync.service trapster
systemctl restart trapster
sleep 10

echo "== 7. Checks"
FAIL=0
bad() { echo "  FAIL: $*"; FAIL=1; }
systemctl is-active --quiet trapster || die "trapster is not active: journalctl -u trapster -n 50 --no-pager"
PID="$(systemctl show -p MainPID --value trapster)"
[ "$(ps -o user= -p "$PID" | tr -d ' ')" = trapster ] || bad "it does not run as trapster"
grep -q '^CapEff:[[:space:]]*0000000000000400$' "/proc/$PID/status" || bad "unexpected capabilities"
ADDR="$(ip -4 -o addr show dev "$HP_DECOY_IF" scope global | awk 'NR==1{sub(/\/.*/, "", $4); print $4}')"
# Every listener must sit on the decoy address and nowhere else.
OTHER="$(ss -tulnpH | grep "pid=$PID," | awk '{print $5}' | grep -vF "$ADDR:" || true)"
[ -z "$OTHER" ] || bad "Trapster also listens on: $OTHER"
for p in $(python3 -I -c 'import json,sys; print(*sorted({e["port"] for v in json.load(open(sys.argv[1]))["services"].values() for e in v}))' "$CONF"); do
  grep -q "pid=$PID," <<< "$(ss -tulnpH "sport = :$p")" || bad "port $p is not listening"
done
if id alloy >/dev/null 2>&1; then
  grep -q '^user:alloy:r' <<< "$(getfacl -p "$LOG" 2>/dev/null)" || bad "Alloy cannot read $LOG"
fi
hp_check_exposure || FAIL=1
[ "$FAIL" -eq 0 ] || { echo "Some checks failed: journalctl -u trapster -n 50 --no-pager"; exit 1; }
echo "OK: Trapster runs unprivileged on $ADDR ($HP_DECOY_IF) only."
