# shellcheck shell=bash
# Shared by the install scripts. Not run on its own.
# Without /etc/honeypot-appliance.env every value is the two-VM lab's, so the lab is unchanged.
# appliance/setup-appliance.sh writes that file on a machine that runs the whole stack itself.
# shellcheck disable=SC2034  # the values are used by the scripts that source this file.
HP_ENV=/etc/honeypot-appliance.env
HP_SEED=/etc/honeypot-appliance.json
HP_ONE_BOX=0
HP_LOG_HOST=192.168.20.20      # where Alloy and the pull agent reach Loki and the management page
HP_PUBLIC_HOST=192.168.20.20   # the address people open in a browser, used in links in alert emails
HP_DECOY_HOST=192.168.20.10
HP_DECOY_IF=ens18
HP_MGMT_IF=""
HP_SSH_PORT=22
# Management ports the firewall refuses on the decoy interface (see hp-firewall.nft).
HP_ADMIN_PORTS="3000 3100 8443"
# shellcheck disable=SC1090
if [ -f "$HP_ENV" ]; then . "$HP_ENV"; fi

# Each function prints the repo file adapted to this machine. In the lab the output equals the input.
hp_render_alloy() { sed "s|http://192\.168\.20\.20:3100|http://$HP_LOG_HOST:3100|" "$1"; }

hp_render_rules() { sed "s|http://192\.168\.20\.20:3000|http://$HP_PUBLIC_HOST:3000|g" "$1"; }

hp_render_loki() {
  # One box: Loki has no login, so it must not listen on the decoy interface at all.
  awk -v one="$HP_ONE_BOX" '{ print } one == 1 && /^  http_listen_port:/ { print "  http_listen_address: 127.0.0.1" }' "$1"
}

hp_render_sensor() {
  # One box: only the decoy interface is watched, or every management login would count as a scan.
  awk -v one="$HP_ONE_BOX" -v nic="$HP_DECOY_IF" \
    'one == 1 && /iifname "lo" return/ { print "\t\tiifname != \"" nic "\" return"; next } { print }' "$1"
}

hp_render_trapster() {
  if [ "$HP_ONE_BOX" = 1 ]; then
    sed "s|\"interface\": \"[a-z0-9]*\"|\"interface\": \"$HP_DECOY_IF\"|" "$1"
  else
    cat "$1"
  fi
}

# One box: anything listening on every address must be a port the firewall refuses on the decoy side.
hp_check_exposure() {
  local port bad=0
  while read -r port; do
    case " $HP_ADMIN_PORTS $HP_SSH_PORT " in
      *" $port "*) ;;
      *) echo "  FAIL: TCP $port listens on every address and the firewall does not refuse it on $HP_DECOY_IF"; bad=1 ;;
    esac
  done < <(ss -tlnH | awk '$4 ~ /^(0\.0\.0\.0|\*|\[::\]):/ { sub(/.*:/, "", $4); print $4 }' | sort -un)
  grep -q 'policy drop' <<< "$(nft list chain inet hp_firewall input 2>/dev/null)" \
    || { echo "  FAIL: the appliance firewall is not loaded (systemctl status hp-firewall)"; bad=1; }
  return "$bad"
}
