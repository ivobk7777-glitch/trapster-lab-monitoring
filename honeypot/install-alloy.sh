#!/usr/bin/env bash
# Honeypot lab: install Grafana Alloy on the honeypot VM (linux-server01, 192.168.20.10)
# to ship /var/log/trapster-community.log to Loki on log-server01.
# Run from the cloned repo:  sudo bash honeypot/install-alloy.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=appliance/lib.sh
. "$HERE/../appliance/lib.sh"
export DEBIAN_FRONTEND=noninteractive
LOG=/var/log/trapster-community.log

echo "== 1/6 Grafana apt repository"
apt-get update
apt-get install -y apt-transport-https software-properties-common wget gpg acl
mkdir -p /etc/apt/keyrings
wget -q -O - https://apt.grafana.com/gpg.key | gpg --dearmor > /etc/apt/keyrings/grafana.gpg
chmod 644 /etc/apt/keyrings/grafana.gpg
echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list
apt-get update

echo "== 2/6 Package"
apt-get install -y alloy
# The scan sensor pipeline reads kernel messages from the journal (honeypot/scan-sensor.nft).
grep -qw systemd-journal <<< "$(id -nG alloy)" || usermod -aG systemd-journal alloy

echo "== 3/6 The clock: nothing ships events before NTP answers"
# This board may have no real-time clock. Alloy ships each event under Trapster's own timestamp,
# so starting it with the clock in the past writes wrong times into Loki. hp-wait-timesync waits
# up to 120 s and then gives up, so a missing NTP server can never keep the honeypot down.
install -o root -g root -m 0750 "$HERE/hp-wait-timesync" /usr/local/sbin/hp-wait-timesync
install -o root -g root -m 0644 "$HERE/hp-wait-timesync.service" /etc/systemd/system/hp-wait-timesync.service
systemctl daemon-reload
systemctl enable hp-wait-timesync.service >/dev/null
echo "  hp-wait-timesync installed and enabled"

echo "== 4/6 Alloy config"
hp_render_alloy "$HERE/config.alloy" > /etc/alloy/config.alloy
chown root:alloy /etc/alloy/config.alloy
chmod 0640 /etc/alloy/config.alloy
install -d -m 0755 /etc/systemd/system/alloy.service.d
install -o root -g root -m 0644 "$HERE/alloy-time-sync.conf" /etc/systemd/system/alloy.service.d/10-time-sync.conf
systemctl daemon-reload

echo "== 5/6 Let the alloy user read the Trapster log, and rotate it weekly"
touch "$LOG"
setfacl -m u:alloy:r "$LOG"
install -o root -g root -m 0644 "$HERE/logrotate-trapster-community" /etc/logrotate.d/trapster-community

echo "== 6/6 Start"
systemctl enable alloy >/dev/null
systemctl restart alloy
sleep 5
systemctl is-active alloy
systemctl --no-pager --lines=8 status alloy || true
echo
echo "Done. Alloy tails $LOG and pushes to http://$HP_LOG_HOST:3100."
echo "Check on log-server01: curl -s 'http://127.0.0.1:3100/loki/api/v1/label/logtype/values'"
