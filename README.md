# Trapster lab monitoring (Grafana + Loki + Alloy)

Dashboard for the Trapster Community honeypot in the internship lab.

```
Kali (192.168.10.10)  --policy 1-->  FortiGate  -->  Servers segment (VLAN 20)
                                                       ├─ linux-server01  192.168.20.10  Trapster + Alloy (ships the log)
                                                       └─ log-server01    192.168.20.20  Loki (stores) + Grafana (shows)
```

- Alloy on the honeypot VM tails `/var/log/trapster-community.log`, takes the event's own UTC
  timestamp, adds the label `logtype`, and pushes to Loki on the log server (port 3100).
- Loki keeps 90 days on local disk. Grafana reads Loki and shows the provisioned
  dashboard "Trapster honeypot" (folder Honeypot).
- Both VMs sit in the Servers segment, so the log traffic never crosses the FortiGate.
  The new VM reaches the internet for packages through policy 2.

## Files

| Path | Goes to | Purpose |
|---|---|---|
| `logserver/install-logserver.sh` | log-server01 | Adds the Grafana apt repo, installs Grafana + Loki, provisions everything, sets ufw. |
| `logserver/loki/config.yml` | `/etc/loki/config.yml` | Single-node Loki, filesystem storage, 90-day retention. |
| `logserver/grafana/provisioning/datasources/loki.yaml` | `/etc/grafana/provisioning/datasources/` | Loki data source (uid `loki`). |
| `logserver/grafana/provisioning/dashboards/trapster.yaml` | `/etc/grafana/provisioning/dashboards/` | Loads dashboards from `/var/lib/grafana/dashboards`. |
| `logserver/grafana/dashboards/trapster.json` | `/var/lib/grafana/dashboards/` | The dashboard (see "Dashboard" below). |
| `logserver/grafana/provisioning/alerting/trapster-alerts.yaml` | `/etc/grafana/provisioning/alerting/` | Email alert rule, contact point and notification policy. |
| `logserver/setup-email-alerts.sh` | log-server01 | Asks for the mail settings, installs the alert rule, restarts Grafana. |
| `logserver/update-alert-rules.sh` | log-server01 | Reinstalls the alert rules after a repo change, keeping the recipients (no password needed). |
| `logserver/harden-logserver.sh` | log-server01 | Loki at warn, Loki/Grafana out of syslog, journal capped, disk heartbeat + alert (see "Log server hardening"). |
| `logserver/system/` | `/etc/rsyslog.d/`, `/etc/systemd/journald.conf.d/`, `/usr/local/sbin/`, `/etc/systemd/system/` | The rsyslog and journald drop-ins and the heartbeat script, service and timer. |
| `honeypot/install-alloy.sh` | linux-server01 | Installs Grafana Alloy, lets it read the Trapster log, adds weekly log rotation. |
| `honeypot/config.alloy` | `/etc/alloy/config.alloy` | Tail, parse, label, push. |
| `honeypot/logrotate-trapster-community` | `/etc/logrotate.d/` | Weekly rotation, 12 copies, copytruncate. |
| `honeypot/trapster.generated.conf` | `/opt/trapster-community/` | Expanded Trapster config: 15 services (see below). |
| `honeypot/deploy-config.sh` | linux-server01 | Backs up the live config, installs the expanded one, restarts Trapster. |
| `honeypot/trapster.service` | `/etc/systemd/system/` | Runs Trapster as user `trapster` with only `CAP_NET_BIND_SERVICE`. |
| `honeypot/setup-unprivileged.sh` | linux-server01 | One-time move from root in `/home/labadmin` to the unprivileged setup in `/opt`. |
| `honeypot/rollback-root.sh` | linux-server01 | Undoes the move: restores the backed-up root service. |
| `honeypot/scan-sensor.nft` | `/etc/hp-scan-sensor/` | nftables table that logs SYN, NULL, FIN and Xmas scan packets (log only, never drops). |
| `honeypot/hp-scan-sensor.service` | `/etc/systemd/system/` | Loads and unloads the sensor table. |
| `honeypot/setup-scan-sensor.sh` | linux-server01 | Installs the scan sensor and the new Alloy config, with checks and automatic Alloy restore. |
| `honeypot/rollback-scan-sensor.sh` | linux-server01 | Removes the scan sensor and restores the previous Alloy config. |
| `webui/app/`, `webui/engine/`, `webui/personas/` | `/opt/honeypot-ui/` | The Flask page, the validate-and-render engine, and the decoy roles. |
| `webui/appliance.example.json` | `/etc/honeypot-ui/appliance.json` | Starting settings, copied in when the admin account is created. |
| `logserver/install-webui.sh` | log-server01 | Installs the management page on HTTPS 8443: user, certificate, sudoers line, ufw rules. |
| `logserver/honeypot-ui.service` | `/etc/systemd/system/` | Runs the page as `honeypot-ui` under gunicorn, bound to the log server's own address. |
| `logserver/hp-apply-logserver` | `/usr/local/sbin/` | Root helper: applies the saved alert settings to Grafana, restores them if Grafana rejects them. |
| `logserver/rollback-webui.sh` | log-server01 | Removes the page. Keeps the settings and certificate unless told to purge. |
| `honeypot/setup-pull-agent.sh` | linux-server01 | Installs the pull agent and pins the log server's certificate by fingerprint. |
| `honeypot/hp-pull` | `/usr/local/sbin/` | Every minute: fetch the three files, apply them if they changed, report the result back. |
| `honeypot/hp-apply-honeypot` | `/usr/local/sbin/` | Validates, backs up, applies, checks, then keeps or rolls back. |
| `honeypot/rollback-pull-agent.sh` | linux-server01 | Removes the agent and restores netplan and the scan allow list. |
| `honeypot/hp-wait-timesync` | `/usr/local/sbin/` | Waits up to 120 s for the clock before Trapster and Alloy start, then gives up. For boards with no RTC (see "Running on the appliance"). |
| `honeypot/hp-wait-timesync.service` | `/etc/systemd/system/` | The oneshot unit that runs it at boot. |
| `honeypot/alloy-time-sync.conf` | `/etc/systemd/system/alloy.service.d/10-time-sync.conf` | Makes Alloy wait for the same unit. |
| `honeypot/mgmt-nic.link.example` | `/etc/systemd/network/10-mgmt-nic.link` | Optional: renames the USB ethernet adapter to `eth1`. Not installed by any script — copy it and put the real MAC in. |
| `honeypot/install-trapster.sh` | run on the Pi | Fresh, unprivileged Trapster install, same version as the lab. |
| `appliance/setup-appliance.sh` | `/usr/local/sbin/hp-setup-appliance` | Prepares one machine for the whole stack; undoes itself after 5 minutes unless confirmed. |
| `appliance/lib.sh` | `/usr/local/lib/honeypot-appliance/` | Shared settings and the one-box versions of the config files. |
| `appliance/hp-firewall.nft`, `.service` | `/etc/hp-firewall/`, `/etc/systemd/system/` | One-box firewall. |
| `appliance/hp-wait-decoy`, `trapster-decoy.conf` | `/usr/local/sbin/`, `trapster.service.d/` | Stop Trapster from starting without a decoy address. |

## Expanded service coverage

`honeypot/trapster.generated.conf` enables all 15 Trapster modules so the honeypot
presents a full enterprise surface and the dashboard shows coverage across protocols:

FTP (21), SSH (22), Telnet (23), DNS (53), HTTP (80), SNMP (161), LDAP (389),
HTTPS (443), LDAPS (636), rsync (873), MSSQL (1433), MySQL (3306), RDP (3389),
PostgreSQL (5432), VNC (5900).

HTTP, HTTPS and DNS keep the settings already deployed. The other twelve use Trapster's
module defaults (banners such as "Microsoft FTP Service", MySQL 8.4.3, RDP host WIN-RDP).
Those banners are identifying defaults in the same category as the HTTP demo skin — fine
for a detection/coverage test, to be reviewed with the mentor before any real deployment.

Deploy (after `git pull` on the honeypot VM):

```
sudo bash honeypot/deploy-config.sh
```

It backs up the current config to a timestamped `.bak`, installs the new one, restarts the
service, and lists the bound ports. Each service logs `connection` / `data` / `login` /
`query` events; Alloy labels them by `logtype`, so the "Events by type" and "Events over
time" panels pick up the new services automatically.

## Run Trapster without root

Ten of the fifteen ports are below 1024, which is the only reason Trapster ran as root.
Every listener is an ordinary TCP/UDP socket, so the single capability `CAP_NET_BIND_SERVICE`
is enough. systemd grants it to the Trapster process only (`AmbientCapabilities`), instead of
`setcap` on the Python interpreter, which would give every Python program that power.

Layout after the move:

- Code and venv in `/opt/trapster-community`, owned by root, read-only for `trapster`.
  A compromised honeypot process cannot change its own code.
- Writable for `trapster` only: `trapster/data/ssh` (SSH host keys), `trapster/data/ssl`
  (HTTPS, LDAPS and RDP certificates) and `/var/log/trapster-community.log`.
- Alloy keeps its read ACL on the log.
- The old copy in `/home/labadmin/trapster-community` is not touched; it is the rollback path.

On linux-server01, after `git pull` (needs internet through policy 2 for the new venv):

```
sudo bash honeypot/setup-unprivileged.sh
```

It backs up the current unit and package versions to `/root/trapster-backup-<time>`, creates
the `trapster` system user, copies the code, rebuilds the venv with the same versions, sets
ownership, installs `trapster.service`, starts it, and checks: process user, capability set,
all 14 TCP and 2 UDP ports, and Alloy's read access. Undo with
`sudo bash honeypot/rollback-root.sh`.

## Email alerts

Grafana on log-server01 emails the user as soon as anyone touches or scans the honeypot.
`logserver/grafana/provisioning/alerting/trapster-alerts.yaml` has two rules in group `honeypot`,
both evaluated every 30 s:

- **Honeypot touched** (`trapster-touched`): Trapster events,
  `sum by (src_ip, logtype) (count_over_time({job="trapster"} | json [1m]))`.
- **Honeypot scanned (packet level)** (`trapster-scanned`): scan sensor packets,
  `sum by (src_ip, logtype) (count_over_time({job="trapster-sensor"} | json [1m]))`.

One notification policy groups by `src_ip`, so everything one attacker does arrives as one
email thread (a 15-port scan is one message, not fifteen). Resolved messages are off, and the
same attacker is re-notified at most every 4 hours.

After the first setup, install rule changes with `sudo bash logserver/update-alert-rules.sh`.
It keeps the installed recipients, does not ask for the SMTP password, and restores the
previous rules if Grafana rejects the new ones.

1. **FortiGate**: the log server may not send mail yet. Policy 2 (Servers to WAN) needs
   TCP 587 (mail submission with STARTTLS). Port 465 (SMTPS) does not work in this lab: a
   FortiGate capture showed the SYN leaving port1 with no reply, so the hosting provider
   upstream of Proxmox drops it (many providers block 25 and 465 against spam). Add 587 as
   a custom service and drop SMTPS. On the FortiGate console:

   ```
   config firewall service custom
   edit "SMTP-587"
   set tcp-portrange 587
   next
   end
   config firewall policy
   edit 2
   append service "SMTP-587"
   unselect service "SMTPS"
   next
   end
   show firewall policy 2
   ```

   Policy 2 also covers the honeypot, so the honeypot could send mail too. Accepted for
   the trial (isolation is not the priority now); narrowing policy 2's source to the log
   server is in-trial step 2.
2. **Mail account**: an account that may send through SMTP on port 587. For Gmail this
   needs 2-step verification and an app password; a company mailbox works the same way.
3. **log-server01**, after `git pull`:

   ```
   sudo bash logserver/setup-email-alerts.sh
   ```

   It asks for the server, login, password (hidden), sender and recipients; keeps them in
   `/etc/default/grafana-server` (root only, never in this repo); installs the rule;
   restarts Grafana and checks for alerting errors.
4. **Test from Kali**: `curl -m 5 -s -o /dev/null http://192.168.20.10/alerttest`. The email
   arrives within about 2 minutes (30 s evaluation plus 30 s grouping).

## Dashboard

"Trapster honeypot" (folder Honeypot) is built to be read at a glance:

- **Top row**: activity in the last hour (Trapster events plus scan packets; turns red when anyone
  touched or scanned the honeypot), events (Trapster only), attacker IPs (both sources), services
  touched, login attempts (red as soon as there is one).
- **Packet-level scan sensor** section: scan packets (red above 0), ports probed, a Scanners
  table (packets, ports, scan types per source) and scan packets over time by type.
- **Attackers**: one row per source IP with events, number of services and login attempts.
- **What they touched**: events per service and action (`ssh.login`, `http.query`, ...), most first.
- **Events over time, by service**.
- **Activity feed**: every event as one readable line (source, service, port, and the path,
  domain, SNMP community or credentials when present); yellow = contact, red = login attempt.
- **Credentials tried**: every username and password an attacker used.
- **Details** (collapsed row): the HTTP, DNS, scan packet and raw event logs.

Trapster logs completed connections only; half-open, NULL, FIN and Xmas scans show up in the
scan sensor section instead (see below).

Update on log-server01 after `git pull` (Grafana rereads the file within 30 seconds):

```
sudo install -o grafana -g grafana -m 0644 logserver/grafana/dashboards/trapster.json /var/lib/grafana/dashboards/trapster.json
```

## Packet-level scan sensor

**Problem (finding N1).** Trapster logs only completed TCP connections. A half-open SYN scan
(`nmap -sS`) sends a SYN, gets a SYN-ACK and resets, so Trapster never sees a session: no event,
no dashboard entry, no email. NULL, FIN and Xmas scans (`-sN`, `-sF`, `-sX`) are invisible the
same way. Only the UDP decoys (DNS, SNMP) recorded the 23 November `-sS -sU` scan.

**Design.** The honeypot's own kernel logs scan packets, and Alloy ships them as a second stream:

```
Kali --SYN--> linux-server01
                ├─ nftables table inet hp_scan_sensor: log (rate-limited), prefix "hp-scan <type>: "
                │     └─ kernel log -> journal -> Alloy (loki.source.journal, kernel only)
                │           -> JSON line {"logtype":"scan.syn","src_ip":...,"dst_port":...}
                │           -> Loki {job="trapster-sensor", logtype="scan.syn|null|fin|xmas"}
                └─ Trapster (unchanged), job="trapster"
log-server01: rule "Honeypot scanned (packet level)" -> same policy -> email; dashboard section
```

Why this way:

- **Kernel logging instead of a sniffer**: no new long-running process, no `CAP_NET_RAW`, no
  new code parsing hostile packets, so no new attack surface on the honeypot.
- **Its own table and unit**: `/etc/nftables.conf`, ufw and Trapster are untouched. The chain
  policy is accept and the only verdict is `return`: the sensor never drops or changes a packet,
  so a bug in it cannot change what an attacker sees.
- **Rate limit** (25 packets/s, burst 100, per scan type): a full `nmap -p-` is 65 535 SYNs.
  Detection needs a sample; without a limit the journal and Loki would fill up.
- **Log level info**: below Ubuntu's console level, so the serial and noVNC consoles are not
  flooded.
- **Separate stream** `job="trapster-sensor"` with Trapster's field names (`src_ip`, `dst_port`,
  `logtype`): the Trapster panels keep their meaning, and the same `| json` queries work.
- **All TCP ports are logged**, not only the 14 decoys: nothing legitimate connects in to the
  honeypot (Alloy pushes out), and probes of other ports show how wide a scan was.
- An empty set `allow_src` is ready for a future management address (the web UI).

**Install.** On linux-server01, after `git pull`:

```
sudo bash honeypot/setup-scan-sensor.sh
```

It checks first (nft, Alloy and Trapster running, `alloy fmt` and `nft -c` accept the files),
backs up to `/root/scan-sensor-backup-<time>`, lets `alloy` read the journal (group
`systemd-journal`), loads the table and `hp-scan-sensor.service`, installs the new Alloy config
(restoring the old one automatically if Alloy fails to start), and checks that Trapster is
unchanged (user, 14 TCP + 2 UDP ports) and Alloy still reads the Trapster log. Safe to run again.

On log-server01, after `git pull`:

```
sudo bash logserver/update-alert-rules.sh
sudo install -o grafana -g grafana -m 0644 logserver/grafana/dashboards/trapster.json /var/lib/grafana/dashboards/trapster.json
```

**Rollback.** `sudo bash honeypot/rollback-scan-sensor.sh` on linux-server01 removes the table
and unit and restores the pre-sensor Alloy config. On log-server01, check out the previous
version, then run `update-alert-rules.sh` and reinstall the dashboard.

**Tests** (from Kali, inside the lab only):

1. `sudo nmap -sS -p 21,22,23,80,389,443,636,873,1433,3306,3389,5432,5900 192.168.20.10`:
   "Scan packets" above 0, "Events" (Trapster) unchanged, email "Honeypot scanned (packet level)".
2. Without the browser, on log-server01:
   `curl -sG http://127.0.0.1:3100/loki/api/v1/query --data-urlencode 'query=sum by (logtype) (count_over_time({job="trapster-sensor"}[15m]))'`
3. `sudo nmap -sN -p 22,80 192.168.20.10`, then `-sF`, then `-sX`. **From Kali these never reach the
   honeypot** (see the FortiGate limitation below): only nmap's host-discovery SYNs show, as `scan.syn`.
   To see `scan.null`, `scan.fin` and `scan.xmas`, scan from a machine in the Servers segment.
4. `sudo nmap -sS -p- -T4 192.168.20.10`: "Ports probed" large, packet count capped near
   25 per second; `journalctl --disk-usage` on linux-server01 stays small.
5. Regression: the `/alerttest` curl still sends "Honeypot touched"; `nmap -sT -sV` still fills
   the Trapster panels; `systemctl is-active trapster alloy hp-scan-sensor` prints `active` 3 times.
6. Idle: no traffic from Kali for 10 minutes means no sensor lines.

**Known limitations.**

- **In this lab, NULL, FIN and Xmas scans from the Users segment are stopped by the FortiGate.** It is
  a stateful firewall: a TCP packet that does not open a session with a SYN and belongs to no existing
  session is dropped. Tested on 30 November and 1 December: `nmap -sN/-sF/-sX` from Kali left no sensor
  line, and `diagnose sniffer packet any 'host 192.168.10.10 and tcp port 22' 4 20` during `nmap -sF`
  showed the FIN packets on `port2 in` and never on `port3 out`. Through this firewall only SYN scans
  reach the honeypot, and the sensor catches those (the case of finding N1). The NULL, FIN and Xmas
  rules still matter for an attacker in the same segment as the appliance, which no firewall separates.
- Counts are a rate-limited sample, not every packet.
- ACK scans (`-sA`) are not classified: an ACK-only packet cannot be told apart from stray packets
  of old connections without connection tracking.
- UDP probes of ports without a decoy are not logged (only DNS 53 and SNMP 161 are seen, by Trapster).
- If `nftables.service` is enabled and `/etc/nftables.conf` has `flush ruleset`, a
  `systemctl restart nftables` erases the sensor table. `sudo systemctl restart hp-scan-sensor`
  brings it back (the setup script warns when this applies).

## Log server hardening

**Incident (30 Nov to 1 Dec 2026).** The dashboard stopped loading. On log-server01 the root disk was
100 % full: `/var/log/syslog` had grown to 7.9 GB. Counting its lines per program showed 12.1 million
from Loki against 115 000 from Grafana; counting per hour showed about 3 500 lines an hour until
30 Nov 15:00 UTC, then up to 3.3 million an hour until the disk filled at about 20:30. Loki then
failed at every start (`mkdir /var/lib/loki/...: no space left on device`) and Grafana was restarted
74 times. Nobody was told. The flooding lines were lost in the cleanup, so the trigger is not proven;
it started when Kali froze and the lab network dropped out (with the old FortiGate, VM 101, found
running), most likely a client repeating queries that Loki logged one by one at `info`.

**Recovery:** `apt-get clean`, `journalctl --vacuum-size=200M`, a 20 000-line sample kept in
`~/syslog-sample-before-cleanup.txt`, `truncate -s 0 /var/log/syslog`, then Loki started (97 log
lines in its first minute: normal).

**Fix: `sudo bash logserver/harden-logserver.sh`** removes the causes instead of cleaning up again:

1. Loki logs at `warn` (`logserver/loki/config.yml`), so routine queries and pushes are not logged.
2. `/etc/rsyslog.d/10-honeypot-stack.conf` keeps Loki and Grafana out of `/var/log/syslog`, which
   has no size cap. Their logs stay in the journal: `journalctl -u loki`, `journalctl -u grafana-server`.
3. `/etc/systemd/journald.conf.d/50-honeypot-journal-size.conf` caps the journal at 500 MB and
   always leaves 2 GB free.
4. A heartbeat (`logserver-health.timer`, every 5 minutes) pushes the disk usage to Loki as
   `job="logserver-health"`. The rule **Log server disk or Loki problem** (`logserver-health`) emails
   when the disk passes 85 % or when no heartbeat arrived for 15 minutes (Loki down or timer stopped).

The script backs up the Loki config, restores it if Loki does not come up, refuses an rsyslog
drop-in that `rsyslogd -N1` rejects, checks that the first heartbeat reached Loki, and installs the
new rule through `update-alert-rules.sh`. Safe to run again.

Check later: `journalctl -u logserver-health -n 5 --no-pager`, `df -h /`, and in Grafana
Alerting → Honeypot: three rules.

## Management web page

A small web page on log-server01 that configures the honeypot without a shell. You change the
decoy's identity, services, network address and alert settings in a browser; the honeypot fetches
the result and applies it itself.

```
Kali --https 8443--> log-server01            linux-server01
                     the page                the pull agent
                     renders files   <--pull-- hp-pull, every minute
                     to /etc/honeypot-ui/current/
                                              hp-apply-honeypot
                                              validate, back up, apply, check, keep
```

The page never reaches into the honeypot. It only writes rendered files; the honeypot pulls them
over HTTPS, trusting one pinned certificate, and decides for itself whether to keep them.

**Install.** On log-server01, after `install-logserver.sh` and with Grafana running:

```
sudo bash logserver/install-webui.sh
```

It prints the certificate fingerprint at the end. Give that to the honeypot:

```
sudo bash honeypot/setup-pull-agent.sh SHA256:<fingerprint from above>
```

Then from Kali open `https://192.168.20.20:8443/`, accept the self-signed certificate, and create
the admin account on first use. ufw allows 8443 from Kali and the honeypot only.

**What it changes.** Three files reach the honeypot: `trapster.generated.conf` (the decoy's
services and banners), `netplan.yaml` (its network address) and `scan-allow.nft` (sources the scan
sensor ignores). Alert settings stay on the log server and are applied to Grafana by
`hp-apply-logserver`. Everything else the page renders is written but never installed.

**Safety.** Nothing is applied until it validates: the config must parse, `netplan generate` must
accept the new file alongside the existing ones, and `nft -c` must accept the allow list. The
previous files are backed up to `/var/backups/hp-pull/<timestamp>` first. A netplan change arms a
60-second rollback before it is written, so a config that cuts the honeypot off restores itself
without anyone at the console. After applying, the agent checks that Trapster, Alloy and the scan
sensor are active, that every configured port is listening, and that the log server is still
reachable; if any check fails it restores the backup and stops. A bundle that failed is not
retried until it changes, so a bad config cannot thrash once a minute.

Tested on the lab VMs (8 Dec 2026): a deliberately wrong address applied cleanly, failed the
reachability check, and the honeypot restored its own netplan and came back unattended.

**Checks:** `journalctl -u hp-pull -n 20 --no-pager` on linux-server01 — `no change` when the two
sides agree, `OK: applied ...` after a change. `systemctl is-active honeypot-ui` on log-server01.

**Undo:** `sudo bash logserver/rollback-webui.sh` removes the page (add `--purge` to drop the
settings, admin account and certificate too); `sudo bash honeypot/rollback-pull-agent.sh` removes
the agent and restores netplan and the scan allow list from before its first apply.

**Limits.** The agent is authenticated by source IP only, which is acceptable here because the
pulled files hold no secrets. The decoy's MAC and DNS servers have no field on the page and must be
edited in `/etc/honeypot-ui/appliance.json`. The apply's health check reaches the log server by IP,
so it cannot catch a broken DNS setting — check `resolvectl status` by hand after changing it.
"Send test email" is not implemented.

## Install

On **log-server01** (Ubuntu Server, 192.168.20.20), from the Proxmox console:

```
sudo apt-get install -y git
git clone https://github.com/<user>/<repo>.git
cd <repo>
sudo bash logserver/install-logserver.sh
```

On **linux-server01** (the honeypot VM):

```
sudo apt-get install -y git
git clone https://github.com/<user>/<repo>.git
cd <repo>
sudo bash honeypot/install-alloy.sh
```

Then from Kali open `http://192.168.20.20:3000`, log in with `admin` / `admin`, set a new
password, and open Dashboards → Honeypot → Trapster honeypot.

## Running on the appliance (Raspberry Pi)

The lab runs on two Ubuntu VMs; the appliance is one Raspberry Pi 4 running the same code. Four
things differ, and all four are handled in the repo rather than by hand.

**The netplan filename.** netplan reads every file in `/etc/netplan` in lexical order and the
last one wins. Ubuntu's Raspberry Pi image boots from `50-cloud-init.yaml`, which sorts *after*
the `00-installer-config.yaml` that `hp-apply-honeypot` writes — so without this, the decoy
address would be written, validated, applied, and then silently overridden by cloud-init's DHCP
with every check still passing. `setup-pull-agent.sh` now disables cloud-init's network config
and either renames that file to `00-installer-config.yaml` (when there is nothing of ours yet,
so the address in use does not change) or moves it aside, applies, and checks the log server is
still reachable — putting it back if it is not. `hp-apply-honeypot` refuses to apply at all if a
later-sorting file reappears.

**Interface names.** The VMs use `ens18`. On the Pi the built-in NIC is `eth0` and carries the
decoy; the USB adapter carries the management address. `webui/appliance.example.json` ships
`eth0` and `eth1` for that reason. The kernel names a USB adapter `enx<mac>`, so to make `eth1`
real, copy `honeypot/mgmt-nic.link.example` to `/etc/systemd/network/10-mgmt-nic.link`, put the
adapter's own MAC in it, `update-initramfs -u` and reboot. Check with `ip -br link`.

**The clock.** A Pi 4 has no real-time clock, so after a power cut it boots with the time in the
past. Trapster stamps every event itself and `config.alloy` ships events under that stamp, so
starting before NTP answers writes wrong times into Loki — and because the appliance is also the
log server, both ends are wrong together and nothing looks broken. `trapster.service` and Alloy
now start after `hp-wait-timesync.service`, which waits up to 120 seconds and then gives up with
a warning in the journal: a missing NTP server can never keep the honeypot down.

Test it once, deliberately: power the box off, unplug the network, power it on, plug the network
back in, and check `journalctl -u hp-wait-timesync` and the time on the first Trapster event in
Grafana.

**Boot media.** Prefer a USB 3.0 SSD: Loki and journald write continuously, which wears a microSD
card out. A card is acceptable for a short test if the results are copied off it. A Pi 4 only boots from USB once its bootloader EEPROM
has been updated, which is done once from Raspberry Pi OS on a card (`rpi-eeprom-update -a`,
then boot order USB).

Nothing above changes how the stack behaves on the lab VMs: there is no `50-cloud-init.yaml`
there, `ens18` keeps working because the name comes from the settings file, and
`hp-wait-timesync` returns at once on a machine whose clock is already synchronised.

### Installing everything on one box

In the lab the decoy and the log server are two VMs. On the Pi they are one machine, and
`appliance/setup-appliance.sh` prepares it. It writes `/etc/honeypot-appliance.env`; the other install
scripts read that file through `appliance/lib.sh`. Without the file they use the lab's addresses, so
nothing changes on the VMs.

| | Lab (two VMs) | One box |
|---|---|---|
| Alloy to Loki, agent to page | `192.168.20.20` | `127.0.0.1`; Loki listens on loopback only |
| Firewall | ufw on the log server | `hp-firewall`: 3000, 3100, 8443 and SSH answer "closed" on the decoy interface |
| SSH | Proxmox console | port 2222 on the management interface; 22 belongs to the decoy |
| Decoy's network file | default route | own routing table; the default route stays with management |
| Management network | separate VM | own file, `00-hp-management.yaml`, which the web page never rewrites |
| Scan sensor | every interface but `lo` | the decoy interface only |

Trapster binds to `0.0.0.0` when its interface has no address, which on one box would put the decoy on
the management network. `ignore-carrier` keeps the address while the cable is out, and
`hp-wait-decoy` refuses to start Trapster without one.

Order, from the cloned repo on the Pi:

```
sudo bash appliance/setup-appliance.sh --decoy-addr 192.168.0.50/24 --decoy-gw 192.168.0.1
# log in again with: ssh -p 2222 ..., then within 5 minutes:
sudo hp-setup-appliance --keep
sudo bash logserver/install-logserver.sh
sudo bash honeypot/install-alloy.sh
sudo bash honeypot/install-trapster.sh
sudo bash honeypot/setup-scan-sensor.sh
sudo bash logserver/install-webui.sh
sudo bash honeypot/setup-pull-agent.sh SHA256:<fingerprint printed by install-webui.sh>
```

`--mgmt-if` is `wlan0` unless given; use `eth1` with the USB adapter. Email alerts and
`harden-logserver.sh` follow as in the lab.

**Known limits.** Both the admin account and the SMTP password now sit on the machine attackers are
invited onto. Links in alert emails use the management address from the day of the setup, so give the
box a fixed address (or DHCP reservation) before relying on them. If decoy and management share one
network, as on a home bench, an attacker there can still scan the management address directly: only
separate networks hide it.

## Checks

- Loki ready: `curl -s http://127.0.0.1:3100/ready` on log-server01 → `ready`.
- Labels arriving: `curl -s 'http://127.0.0.1:3100/loki/api/v1/label/logtype/values'` on log-server01.
- Alloy: `systemctl status alloy --no-pager` on linux-server01; `journalctl -u alloy -n 20 --no-pager`.
- New events show up within seconds. Old history from the log file shows up after the first
  flush (a few minutes), because those chunks go straight to the store.

## Lab notes

- Loki has no authentication (`auth_enabled: false`). ufw on log-server01 allows port 3100
  only from the Servers segment and port 3000 (Grafana) from anywhere in the lab, because
  Kali is the only machine with a browser. In a real deployment Grafana belongs on a
  management network, not on a segment the attacker can reach.
- Grafana runs as a normal service; change the admin password at first login.
- Alloy runs as the `alloy` user with read access (ACL) to the Trapster log, and (for the scan
  sensor) membership of `systemd-journal` to read kernel messages. Trapster runs
  as `trapster` (see "Run Trapster without root").
- Timestamps are UTC (Trapster's own); the dashboard is set to UTC.
