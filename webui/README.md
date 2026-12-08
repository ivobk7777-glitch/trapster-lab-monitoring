# Appliance web page: design prototype (Phase E)

Status: **design**, not deployed. Nothing in this folder changes a VM yet.

This folder holds the parts of the management web page that do not need a browser:

| File | What it is |
|---|---|
| `appliance.example.json` | The one settings file the page edits. Every field on the page is a key here. |
| `personas/*.json` | One template per decoy role. `lab_current.json` reproduces today's 15-service lab config. |
| `personas/catalog.json` | Allowed values for every Trapster setting the page may change (from Trapster 1.2.3). |
| `engine/appliance.py` | Validates `appliance.json` and renders the files below. Standard library only. |
| `tests/test_engine.py` | Lab regression, persona checks and refusal of bad input. |

```
cd webui
python3 -m unittest discover -s tests -v          # 9 checks
python3 engine/appliance.py validate appliance.example.json
python3 engine/appliance.py render   appliance.example.json /tmp/preview
```

## What `render` writes, and where the apply script installs it

| Rendered file | Installed to | On | Restart |
|---|---|---|---|
| `trapster.generated.conf` | `/opt/trapster-community/trapster.generated.conf` (same as `deploy-config.sh`) | honeypot | `trapster` |
| `netplan.yaml` | `/etc/netplan/00-installer-config.yaml` | honeypot | `netplan apply`, with the script's own 60-second rollback timer (`netplan try` waits for a key press, so it does not suit a script) |
| `scan-allow.nft` | loaded with `nft -f` | honeypot | none |
| `dhcpcd.conf` | `/etc/dhcpcd.conf` | management side | `dhcpcd` |
| `grafana-smtp.env` | block in `/etc/default/grafana-server` (password kept) | log server | `grafana-server` |
| `alert-recipients.txt` | `addresses:` in the alert rule YAML, via `update-alert-rules.sh` logic | log server | `grafana-server` |

In the lab the page runs on the log server (decision D1, option a), so the honeypot's three files are
pulled by the honeypot and the other three are applied on the log server. On the final appliance
management and decoy are two network ports of one box.

## The apply flow

Every change goes through the same five steps, like `deploy-config.sh` and `update-alert-rules.sh`:

1. **Validate** `appliance.json` with `engine/appliance.py validate`. Refused: nothing happens, the page shows the message.
2. **Back up** each target file with a timestamp.
3. **Apply** the rendered files and restart only the services that changed.
4. **Check health**: the service is active, the expected ports listen (`ss`), Grafana answers `/api/health`, and for network changes the page is reached again from the new address.
5. **Keep or roll back**: if a check fails, or nobody confirms a network change within 60 seconds, the backups are put back and the services restarted.

## Findings from the research step

- **Trapster listens on the first IPv4 address of `interface`** (`trapster/trapster.py`, `get_ip`). The decoy IP is therefore set in netplan, not in Trapster.
- **N9: `whitelist_ips` has no effect.** Trapster 1.2.3 sets the logger's whitelist to an empty list after reading the config. The admin's address is excluded with the scan sensor's `allow_src` set and, if needed, in the Grafana queries.
- **The lab's Trapster commit is not yet recorded.** Run `git -C /opt/trapster-community log -1 --oneline` on VM 102 and compare it with `a5825d4`.
