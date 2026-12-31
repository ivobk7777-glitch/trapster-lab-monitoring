#!/usr/bin/env bash
# Prepare one machine (the Raspberry Pi) to run the whole stack: decoy, log server and management page.
# Run this first, before the other install scripts. It changes the network, the firewall and the SSH
# port, so it undoes itself after 5 minutes unless you log in on the new port and confirm.
#
#   sudo bash appliance/setup-appliance.sh --decoy-addr 192.168.0.50/24 --decoy-gw 192.168.0.1 \
#        [--decoy-if eth0] [--mgmt-if wlan0] [--ssh-port 2222]
#   ssh -p 2222 <user>@<management address>            # from another terminal, within 5 minutes
#   sudo bash appliance/setup-appliance.sh --keep      # in that new session
#
# Do not power the machine off between the two: the timer does not survive a restart.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
# shellcheck source=appliance/lib.sh
. "$HERE/lib.sh"

SELF=/usr/local/sbin/hp-setup-appliance
BACKUP_ROOT=/var/backups/hp-appliance
RUN=/run/hp-appliance
PENDING="$RUN/pending"
TIMER=hp-appliance-rollback
# Sorts before 00-installer-config.yaml, the decoy's file that the management page rewrites. The
# management address must live in its own file, or saving the decoy page would erase it.
MGMT_NETPLAN=/etc/netplan/00-hp-management.yaml
DECOY_NETPLAN=/etc/netplan/00-installer-config.yaml
SSH_CONF=/etc/ssh/sshd_config.d/10-honeypot-port.conf
FW_CONF=/etc/hp-firewall/hp-firewall.nft
FW_UNIT=/etc/systemd/system/hp-firewall.service
CI_DROPIN=/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
SYSCTL=/etc/sysctl.d/60-honeypot-appliance.conf
OWN=("$HP_ENV" "$HP_SEED" "$SSH_CONF" "$FW_CONF" "$FW_UNIT" "$CI_DROPIN" "$SYSCTL")

die() { echo "STOP: $*" >&2; exit 1; }
trap 'echo "STOP: unexpected error on line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || die "run with sudo"
install -d -m 0700 "$RUN"

netplan_files() { find /etc/netplan -maxdepth 1 -type f \( -name '*.yaml' -o -name '*.yml' \); }

restart_ssh() {
  systemctl daemon-reload            # Ubuntu generates ssh.socket's ports from sshd_config
  systemctl restart ssh.socket
}

rollback() {
  local b="$1" f
  [ -f "$b/files.tar" ] || die "no backup in $b"
  echo "== Undoing: restoring $b"
  systemctl disable --now hp-firewall.service >/dev/null 2>&1 || true
  while IFS= read -r f; do rm -f "$f"; done < <(netplan_files)
  for f in "${OWN[@]}"; do rm -f "$f"; done
  tar -C / -xpf "$b/files.tar"
  systemctl daemon-reload
  if [ -f "$FW_UNIT" ]; then systemctl enable --now hp-firewall.service >/dev/null 2>&1 || true; fi
  restart_ssh || echo "WARNING: ssh.socket did not restart"
  netplan apply || echo "WARNING: netplan apply failed"
  rm -f "$PENDING"
}

DECOY_IF=eth0 MGMT_IF=wlan0 SSH_PORT=2222 DECOY_ADDR="" DECOY_GW="" MODE=setup BDIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --keep) MODE=keep; shift; continue ;;
    --rollback) MODE=rollback ;;
    --decoy-if|--mgmt-if|--ssh-port|--decoy-addr|--decoy-gw) ;;
    *) die "unknown option $1 (see the top of this script)" ;;
  esac
  [ $# -ge 2 ] || die "$1 needs a value"
  case "$1" in
    --rollback) BDIR="$2" ;;
    --decoy-if) DECOY_IF="$2" ;;
    --mgmt-if) MGMT_IF="$2" ;;
    --ssh-port) SSH_PORT="$2" ;;
    --decoy-addr) DECOY_ADDR="$2" ;;
    --decoy-gw) DECOY_GW="$2" ;;
  esac
  shift 2
done

exec 9>"$RUN/lock"

if [ "$MODE" = rollback ]; then
  flock 9
  [ -f "$PENDING" ] || { echo "the setup was confirmed: nothing to undo"; exit 0; }
  rollback "$BDIR"
  exit 0
fi

if [ "$MODE" = keep ]; then
  flock 9
  [ -f "$PENDING" ] || die "nothing to confirm (already kept, or already undone)"
  [ -n "$(ss -tnH state established "( sport = :$HP_SSH_PORT )")" ] \
    || die "nobody is logged in on port $HP_SSH_PORT. Log in there first: that proves you will not be locked out"
  systemctl stop "$TIMER.timer" 2>/dev/null || true
  rm -f "$PENDING"
  printf '# Written by appliance/setup-appliance.sh: port 22 belongs to the decoy.\nPort %s\n' "$HP_SSH_PORT" > "$SSH_CONF"
  restart_ssh
  sleep 1
  [ -z "$(ss -tlnH 'sport = :22')" ] || die "something still listens on port 22, which the decoy needs: ss -tlnp 'sport = :22'"
  echo "OK: kept. SSH is on port $HP_SSH_PORT only; port 22 is free for the decoy."
  exit 0
fi

echo "== 1. Preflight (nothing is changed yet)"
flock -n 9 || die "another setup is running"
[ ! -f "$PENDING" ] || die "an earlier setup is waiting for --keep; confirm it or wait until it is undone"
[ -n "$DECOY_ADDR" ] && [ -n "$DECOY_GW" ] || die "give --decoy-addr and --decoy-gw (see the top of this script)"
for v in "$DECOY_IF" "$MGMT_IF"; do [[ "$v" =~ ^[a-z][a-z0-9]{1,14}$ ]] || die "$v is not an interface name"; done
[ "$DECOY_IF" != "$MGMT_IF" ] || die "decoy and management must be different interfaces"
[[ "$SSH_PORT" =~ ^[0-9]{4,5}$ ]] && [ "$SSH_PORT" -le 65535 ] || die "--ssh-port must be from 1000 to 65535"
case "$SSH_PORT" in 1433|3000|3100|3306|3389|5432|5900|8443) die "port $SSH_PORT is used by the stack" ;; esac
for c in nft netplan python3 sshd flock tar systemd-run; do command -v "$c" >/dev/null || die "$c not found"; done
python3 -c 'import yaml' || die "python3-yaml is missing: sudo apt-get install -y python3-yaml"
for i in "$DECOY_IF" "$MGMT_IF"; do [ -d "/sys/class/net/$i" ] || die "there is no interface $i (ip -br link)"; done
MGMT_ADDR="$(ip -4 -o addr show dev "$MGMT_IF" scope global | awk 'NR==1{print $4}')"
[ -n "$MGMT_ADDR" ] || die "$MGMT_IF has no IPv4 address: connect the management network first"
MGMT_GW="$(ip -4 route show default dev "$MGMT_IF" | awk 'NR==1{print $3}')"
[ -n "$MGMT_GW" ] || die "$MGMT_IF has no default gateway"
if grep -q 'Status: active' <<< "$(ufw status 2>/dev/null)"; then die "ufw is active; this script brings its own firewall. Check its rules, then: sudo ufw disable"; fi
echo "  management: $MGMT_IF $MGMT_ADDR   decoy: $DECOY_IF $DECOY_ADDR"

W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT
mkdir -p "$W/root/etc/netplan"

echo "== 2. Build and validate every file"
python3 -I - "$REPO/webui/appliance.example.json" "$W/seed.json" "$DECOY_IF" "$DECOY_ADDR" "$DECOY_GW" "$MGMT_IF" "$MGMT_ADDR" "$MGMT_GW" <<'PY'
import json, sys
src, out, dif, daddr, dgw, mif, maddr, mgw = sys.argv[1:]
a = json.load(open(src))
a["layout"] = "one_box"
a["decoy"].update(interface=dif, address=daddr, gateway=dgw, dns=[])
a["management"].update(interface=mif, fallback_address=maddr, fallback_gateway=mgw, fallback_dns=[mgw])
a["advanced"]["scan_allow_src"] = []
json.dump(a, open(out, "w"), indent=2)
PY
python3 "$REPO/webui/engine/appliance.py" render "$W/seed.json" "$W/out" >/dev/null || die "those addresses were refused (reason above)"
# The management file is today's network configuration without the decoy interface. It can hold the
# Wi-Fi key, so it stays readable by root only.
( umask 077; netplan get > "$W/current.yaml" )
( umask 077; python3 -I - "$W/current.yaml" "$W/mgmt.yaml" "$DECOY_IF" "$MGMT_IF" <<'PY'
import sys, yaml
src, out, dif, mif = sys.argv[1:]
net = (yaml.safe_load(open(src)) or {}).get("network") or {}
for kind in ("ethernets", "vlans"):
    group = net.get(kind) or {}
    for name in [n for n, c in group.items() if n == dif or (c or {}).get("link") == dif]:
        del group[name]
    if not group:
        net.pop(kind, None)
if not any(mif in (v or {}) for v in net.values() if isinstance(v, dict)):
    sys.exit(f"STOP: netplan does not configure {mif}; it would lose its address")
with open(out, "w") as f:
    f.write("# Written by appliance/setup-appliance.sh: management network. Not touched by the web page.\n")
    yaml.safe_dump({"network": net}, f, sort_keys=False)
PY
) || exit 1
install -m 0600 "$W/mgmt.yaml" "$W/root$MGMT_NETPLAN"
install -m 0600 "$W/out/netplan.yaml" "$W/root$DECOY_NETPLAN"
netplan generate --root-dir "$W/root" || die "netplan rejected the new files"
echo "  netplan accepts the management and decoy files"

ADMIN="$SSH_PORT 3000 3100 8443"
sed -e "s/@DECOY_IF@/$DECOY_IF/g; s/@MGMT_IF@/$MGMT_IF/g; s/@SSH_PORT@/$SSH_PORT/g" \
    -e "s/@ADMIN_PORTS@/${ADMIN// /, }/" "$HERE/hp-firewall.nft" > "$W/hp-firewall.nft"
nft -c -f "$W/hp-firewall.nft" || die "nft rejected the firewall"
echo "  nft accepts the firewall"

cat > "$W/env" <<EOF
# Written by appliance/setup-appliance.sh. Read by the install scripts, hp-pull and the apply helpers.
HP_ONE_BOX=1
HP_LOG_HOST=127.0.0.1
HP_PUBLIC_HOST=${MGMT_ADDR%/*}
HP_DECOY_HOST=${DECOY_ADDR%/*}
HP_DECOY_IF=$DECOY_IF
HP_MGMT_IF=$MGMT_IF
HP_SSH_PORT=$SSH_PORT
EOF

BACKUP="$BACKUP_ROOT/$(date +%Y%m%d-%H%M%S)"
echo "== 3. Back up to $BACKUP"
install -d -m 0700 "$BACKUP_ROOT" "$BACKUP"
SAVE=()
while IFS= read -r f; do SAVE+=("${f#/}"); done < <(netplan_files)
for f in "${OWN[@]}"; do if [ -f "$f" ]; then SAVE+=("${f#/}"); fi; done
( umask 077; tar -C / -cpf "$BACKUP/files.tar" "${SAVE[@]}" )

echo "== 4. Apply (undone in 5 minutes unless confirmed)"
# The undo runs from its own copies, so it does not depend on this clone.
install -D -o root -g root -m 0644 "$HERE/lib.sh" /usr/local/lib/honeypot-appliance/lib.sh
# shellcheck disable=SC2016  # the literal text $HERE is what is being replaced.
sed 's|^\. "\$HERE/lib.sh"$|. /usr/local/lib/honeypot-appliance/lib.sh|' "$HERE/setup-appliance.sh" > "$W/self"
grep -q '^\. /usr/local/lib/honeypot-appliance/lib.sh$' "$W/self" || die "could not prepare the undo script"
install -o root -g root -m 0750 "$W/self" "$SELF"
touch "$PENDING"
systemctl stop "$TIMER.timer" 2>/dev/null || true
systemd-run --quiet --on-active=300s --unit="$TIMER" "$SELF" --rollback "$BACKUP"
undo_now() {
  systemctl stop "$TIMER.timer" 2>/dev/null || true
  rollback "$BACKUP"
  die "$1; the previous state is back"
}

install -o root -g root -m 0644 "$W/env" "$HP_ENV"
install -o root -g root -m 0644 "$W/seed.json" "$HP_SEED"
cat > "$SYSCTL" <<'EOF'
# Written by appliance/setup-appliance.sh. Decoy and management may share a network on a test bench:
# answer ARP only on the interface that owns the address, and never route between the two.
net.ipv4.conf.all.arp_ignore = 1
net.ipv4.conf.all.arp_announce = 2
net.ipv4.conf.all.rp_filter = 2
net.ipv4.ip_forward = 0
net.ipv6.conf.all.forwarding = 0
EOF
sysctl -q -p "$SYSCTL" || undo_now "the kernel settings were refused"

# Port 22 stays open until --keep, so the current way in keeps working while you test the new one.
printf '# Written by appliance/setup-appliance.sh. Port 22 is removed by --keep.\nPort 22\nPort %s\n' "$SSH_PORT" > "$SSH_CONF"
install -d -m 0755 /run/sshd
sshd -t || undo_now "sshd rejected the new port"
restart_ssh || undo_now "ssh.socket did not restart"
[ -n "$(ss -tlnH "sport = :$SSH_PORT")" ] || undo_now "SSH does not listen on port $SSH_PORT"

install -D -o root -g root -m 0644 "$W/hp-firewall.nft" "$FW_CONF"
install -o root -g root -m 0644 "$HERE/hp-firewall.service" "$FW_UNIT"
systemctl daemon-reload
systemctl enable --quiet hp-firewall.service
systemctl restart hp-firewall.service || undo_now "the firewall did not load"

if [ -d /etc/cloud ]; then
  install -d -m 0755 "$(dirname "$CI_DROPIN")"
  printf 'network: {config: disabled}\n' > "$CI_DROPIN"
fi
while IFS= read -r f; do rm -f "$f"; done < <(netplan_files)
install -o root -g root -m 0600 "$W/mgmt.yaml" "$MGMT_NETPLAN"
install -o root -g root -m 0600 "$W/out/netplan.yaml" "$DECOY_NETPLAN"
netplan apply || undo_now "netplan apply failed"

echo "== 5. Check"
OK=0
for _ in $(seq 1 45); do
  if grep -q 'inet ' <<< "$(ip -4 -o addr show dev "$MGMT_IF" scope global)" \
     && grep -qF "inet $DECOY_ADDR " <<< "$(ip -4 -o addr show dev "$DECOY_IF")"; then OK=1; break; fi
  sleep 1
done
[ "$OK" = 1 ] || undo_now "the interfaces did not get their addresses"
NEW_ADDR="$(ip -4 -o addr show dev "$MGMT_IF" scope global | awk 'NR==1{print $4}')"
echo "  management $MGMT_IF ${NEW_ADDR%/*}, decoy $DECOY_IF ${DECOY_ADDR%/*}, SSH on 22 and $SSH_PORT"
echo
echo "NOT FINISHED. Within 5 minutes, from another terminal:"
echo "  ssh -p $SSH_PORT ${SUDO_USER:-<user>}@${NEW_ADDR%/*}"
echo "and in that new session:"
echo "  sudo $SELF --keep"
echo "Otherwise everything above is undone."
