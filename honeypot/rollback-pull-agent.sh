#!/usr/bin/env bash
# Remove the pull agent from linux-server01 (VM 102). Stops the timer, removes the scripts, units,
# certificate and state, and puts back the netplan file and scan allow list from before the agent's
# first apply. The Trapster config is not touched here: run deploy-config.sh afterwards to restore it.
# Run from the cloned repo:  sudo bash honeypot/rollback-pull-agent.sh
set -euo pipefail

die() { echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "run with sudo"

# Must match NETPLAN_FILE in hp-apply-honeypot.
NETPLAN_FILE=/etc/netplan/00-installer-config.yaml

echo "== 1. Stop the timer"
systemctl disable --now hp-pull.timer >/dev/null 2>&1 || true
systemctl stop hp-pull.service >/dev/null 2>&1 || true

echo "== 2. Restore netplan and the scan allow list from before the first agent apply"
# shellcheck disable=SC2012  # these backup dirs are timestamps this repo creates; no odd characters.
OLDEST="$(ls -1d /var/backups/hp-pull/*/ 2>/dev/null | sort | head -n 1 || true)"
if [ -n "$OLDEST" ] && [ -f "$OLDEST/changed.txt" ]; then
  echo "  using $OLDEST"
  if grep -qx netplan "$OLDEST/changed.txt"; then
    if [ -f "$OLDEST/netplan.yaml.absent" ]; then
      rm -f "$NETPLAN_FILE"
    else
      install -o root -g root -m 0600 "$OLDEST/netplan.yaml" "$NETPLAN_FILE"
    fi
    netplan apply || echo "  WARNING: netplan apply failed; check the netplan files by hand"
    systemctl restart trapster || echo "  WARNING: trapster did not restart"
  fi
  if grep -qx nft "$OLDEST/changed.txt"; then
    nft -f "$OLDEST/scan-allow.nft" || echo "  WARNING: could not restore the scan allow list"
  fi
else
  echo "  no backup found: netplan and the scan allow list are left as they are"
fi

echo "== 3. Remove the agent"
rm -f /etc/systemd/system/hp-pull.service /etc/systemd/system/hp-pull.timer
rm -f /usr/local/sbin/hp-pull /usr/local/sbin/hp-apply-honeypot
rm -rf /etc/hp-pull /var/lib/hp-pull
systemctl daemon-reload
systemctl reset-failed >/dev/null 2>&1 || true

echo
echo "Done. Backups are kept in /var/backups/hp-pull."
echo "Next, restore the lab Trapster config:  sudo bash honeypot/deploy-config.sh"
