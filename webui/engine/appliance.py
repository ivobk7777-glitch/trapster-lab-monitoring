#!/usr/bin/env python3
"""Personality engine for the honeypot appliance (Phase E design prototype).

Turns one settings file (appliance.json) plus a persona template into the files the
lab already uses: Trapster's JSON config, the decoy's network config, the management
address config (dhcpcd with a static fallback), Grafana's SMTP lines (without the
password) and the alert recipients. Nothing here touches the system: it only validates
and renders. A separate root-owned apply script installs the result (see webui/README.md).

Usage:
  python3 engine/appliance.py validate  appliance.json
  python3 engine/appliance.py trapster  appliance.json            # print Trapster config
  python3 engine/appliance.py render    appliance.json OUT_DIR    # write every file to OUT_DIR

Standard library only, so it runs on the VMs without pip.
"""
import copy
import ipaddress
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PERSONA_DIR = os.path.join(HERE, "..", "personas")

RE_HOSTNAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,13}[A-Za-z0-9])?$")   # NetBIOS-safe: 1-15 chars
RE_DOMAIN = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
RE_IFACE = re.compile(r"^[a-z][a-z0-9]{1,14}$")
RE_MAC = re.compile(r"^(?i:[0-9a-f]{2}(:[0-9a-f]{2}){5})$")
RE_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}$")
RE_SMTP_HOST = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
RE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
RE_PRINTABLE = re.compile(r"^[\x20-\x7e]*$")              # printable ASCII, no quotes needed
RE_PERSONA = re.compile(r"^[a-z_]{1,32}$")
SHELL_UNSAFE = set("'\"\\`$|&;<>")                         # never allowed in values that end up in env files


class Invalid(ValueError):
    """A setting failed validation. The message is meant for the web page."""


def _load(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_catalog():
    return _load(os.path.join(PERSONA_DIR, "catalog.json"))


def load_persona(role):
    if not RE_PERSONA.match(role or ""):
        raise Invalid(f"decoy.role: unknown role {role!r}")
    path = os.path.join(PERSONA_DIR, role + ".json")
    if not os.path.isfile(path):
        raise Invalid(f"decoy.role: unknown role {role!r}")
    return _load(path)


def list_personas(selectable_only=True):
    out = []
    for name in sorted(os.listdir(PERSONA_DIR)):  # personas are files we ship, never user input
        if name.endswith(".json") and name != "catalog.json":
            p = _load(os.path.join(PERSONA_DIR, name))
            if p.get("selectable") or not selectable_only:
                out.append({"role": p["role"], "title": p["title"], "description": p["description"]})
    return out


# ---------- small validators ----------

def _cidr(value, field):
    try:
        iface = ipaddress.ip_interface(value)
    except ValueError:
        raise Invalid(f"{field}: {value!r} is not an address like 192.168.20.10/24")
    if iface.version != 4 or iface.ip in (iface.network.network_address, iface.network.broadcast_address):
        raise Invalid(f"{field}: {value!r} is not a usable IPv4 host address")
    return iface


def _ipv4(value, field):
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        raise Invalid(f"{field}: {value!r} is not an IPv4 address")
    return ip


def _port(value, field):
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
        raise Invalid(f"{field}: port must be a number from 1 to 65535")
    return value


def _text(value, field, maxlen, pattern=None):
    if not isinstance(value, str) or len(value) > maxlen or not RE_PRINTABLE.match(value):
        raise Invalid(f"{field}: text of at most {maxlen} plain characters expected")
    if pattern and not re.match(pattern, value):
        raise Invalid(f"{field}: {value!r} does not have the expected form")
    return value


def _check_setting(service, key, value, rule, field):
    t = rule["type"]
    if t == "enum":
        if value not in rule["values"]:
            raise Invalid(f"{field}: choose one of {', '.join(rule['values'])}")
    elif t == "bool":
        if not isinstance(value, bool):
            raise Invalid(f"{field}: true or false expected")
    elif t == "null":
        if value is not None:
            raise Invalid(f"{field}: cannot be set from the page")
    elif t == "text":
        _text(value, field, rule["max"], rule.get("pattern"))
    elif t == "text_or_null":
        if value is not None:
            _text(value, field, rule["max"], rule.get("pattern"))
    elif t == "ipv4":
        _ipv4(value, field)
    elif t == "hostname":
        if not isinstance(value, str) or not RE_HOSTNAME.match(value):
            raise Invalid(f"{field}: 1 to 15 letters, digits or hyphens")
    elif t == "name_list":
        if not isinstance(value, list) or not 1 <= len(value) <= 10 or not all(isinstance(v, str) and RE_NAME.match(v) for v in value):
            raise Invalid(f"{field}: 1 to 10 names of letters, digits, - or _")
    elif t == "users":
        if not isinstance(value, dict) or len(value) > 10:
            raise Invalid(f"{field}: at most 10 user names")
        for u, pw in value.items():
            if not RE_NAME.match(u) or not isinstance(pw, str):
                raise Invalid(f"{field}: user names are letters, digits, - or _")
            _text(pw, f"{field}.{u}", 32)
    else:
        raise Invalid(f"{field}: unknown rule type {t}")


# ---------- validation of the whole settings file ----------

def is_one_box(app):
    """True when decoy and management run on the same machine (the Raspberry Pi appliance)."""
    return app.get("layout") == "one_box"


def validate(app, catalog=None):
    """Raise Invalid on the first bad value; return the merged persona on success."""
    catalog = catalog or load_catalog()
    if app.get("schema_version") != 1:
        raise Invalid("schema_version: only version 1 is supported")

    if app.get("layout", "two_box") not in ("two_box", "one_box"):
        raise Invalid("layout: choose two_box or one_box")

    m = app.get("management") or {}
    if m.get("mode") not in ("dhcp_fallback", "static"):
        raise Invalid("management.mode: choose dhcp_fallback or static")
    if not RE_IFACE.match(m.get("interface", "")):
        raise Invalid("management.interface: not an interface name")
    mip = _cidr(m.get("fallback_address"), "management.fallback_address")
    gw = _ipv4(m.get("fallback_gateway"), "management.fallback_gateway")
    if gw not in mip.network:
        raise Invalid("management.fallback_gateway: must be in the same network as the address")
    for i, d in enumerate(m.get("fallback_dns", [])):
        _ipv4(d, f"management.fallback_dns[{i}]")

    d = app.get("decoy") or {}
    persona = load_persona(d.get("role"))
    if not RE_HOSTNAME.match(d.get("hostname", "")):
        raise Invalid("decoy.hostname: 1 to 15 letters, digits or hyphens")
    if not RE_DOMAIN.match(d.get("domain", "")):
        raise Invalid("decoy.domain: a domain like corp.local")
    if not RE_IFACE.match(d.get("interface", "")):
        raise Invalid("decoy.interface: not an interface name")
    if is_one_box(app) and d["interface"] == m["interface"]:
        raise Invalid("decoy.interface: must differ from the management interface")
    dip = _cidr(d.get("address"), "decoy.address")
    dgw = _ipv4(d.get("gateway"), "decoy.gateway")
    if dgw not in dip.network:
        raise Invalid("decoy.gateway: must be in the same network as the address")
    for i, x in enumerate(d.get("dns", [])):
        _ipv4(x, f"decoy.dns[{i}]")
    if d.get("mac") and not RE_MAC.match(d["mac"]):
        raise Invalid("decoy.mac: a MAC address like bc:24:11:84:f4:4c, or empty")
    if dip.ip == mip.ip:
        raise Invalid("decoy.address: must differ from the management address")
    vlan = d.get("vlan")
    if vlan is not None and (not isinstance(vlan, int) or isinstance(vlan, bool) or not 1 <= vlan <= 4094):
        raise Invalid("decoy.vlan: empty, or a number from 1 to 4094")

    for name, sel in (d.get("services") or {}).items():
        if name not in persona["services"]:
            raise Invalid(f"decoy.services.{name}: not offered by the {persona['title']} role")
        if "enabled" in sel and not isinstance(sel["enabled"], bool):
            raise Invalid(f"decoy.services.{name}.enabled: true or false expected")
        if "port" in sel:
            _port(sel["port"], f"decoy.services.{name}.port")

    a = app.get("alerts") or {}
    rcpt = a.get("recipients") or []
    if not 1 <= len(rcpt) <= 5 or not all(isinstance(r, str) and RE_EMAIL.match(r) for r in rcpt):
        raise Invalid("alerts.recipients: 1 to 5 email addresses")
    if not RE_SMTP_HOST.match(a.get("smtp_host", "")):
        raise Invalid("alerts.smtp_host: a mail server name like smtp.gmail.com")
    if a.get("smtp_port") not in (587, 465):
        raise Invalid("alerts.smtp_port: 587 (STARTTLS) or 465 (SSL/TLS)")
    for key in ("smtp_user", "from_address"):
        if not RE_EMAIL.match(a.get(key, "")):
            raise Invalid(f"alerts.{key}: an email address")
    _text(a.get("from_name", ""), "alerts.from_name", 40, r"^[A-Za-z0-9 ._-]+$")

    adv = app.get("advanced") or {}
    for name, settings in (adv.get("overrides") or {}).items():
        if name not in persona["services"]:
            raise Invalid(f"advanced.overrides.{name}: not offered by the {persona['title']} role")
        rules = catalog["services"].get(name, {})
        for key, value in settings.items():
            if key not in rules:
                raise Invalid(f"advanced.overrides.{name}.{key}: not a setting the page may change")
            _check_setting(name, key, value, rules[key], f"advanced.overrides.{name}.{key}")
    for i, ip in enumerate(adv.get("scan_allow_src") or []):
        _ipv4(ip, f"advanced.scan_allow_src[{i}]")

    # finally: build once and check the result as a whole
    cfg = build_trapster(app, catalog, _validated=True)
    _check_ports(cfg, catalog)
    return persona


def _check_ports(cfg, catalog):
    used = {}
    for name, entries in cfg["services"].items():
        protos = ["udp"] if name in catalog["udp_services"] else ["tcp", "udp"] if name in catalog["tcp_and_udp_services"] else ["tcp"]
        for e in entries:
            for proto in protos:
                key = (proto, e["port"])
                if key in used:
                    raise Invalid(f"decoy.services.{name}.port: {proto.upper()} {e['port']} is already used by {used[key]}")
                used[key] = name


# ---------- rendering ----------

def _fill(value, ctx):
    """Replace {fqdn}, {HOSTNAME}, {DOMAIN_SHORT} in persona strings."""
    if isinstance(value, str):
        for k, v in ctx.items():
            value = value.replace("{" + k + "}", v)
        return value
    if isinstance(value, list):
        return [_fill(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, ctx) for k, v in value.items()}
    return value


def build_trapster(app, catalog=None, _validated=False):
    if not _validated:
        validate(app, catalog)
    d = app["decoy"]
    persona = load_persona(d["role"])
    ctx = {"fqdn": f"{d['hostname']}.{d['domain']}".lower(),
           "HOSTNAME": d["hostname"].upper(),
           "DOMAIN_SHORT": d["domain"].split(".")[0].upper()[:15]}
    chosen = d.get("services") or {}
    overrides = (app.get("advanced") or {}).get("overrides") or {}
    services = {}
    for name, spec in persona["services"].items():
        sel = chosen.get(name, {})
        if not sel.get("enabled", spec["enabled"]):
            continue
        entry = {"port": sel.get("port", spec["port"])}
        entry.update(_fill(copy.deepcopy(spec["settings"]), ctx))
        entry.update(overrides.get(name, {}))
        services[name] = [entry]
    return {
        "id": app.get("trapster_id", "trapster-1"),
        "description": app.get("description", f"{persona['title']} decoy"),
        "whitelist_ips": ["127.0.0.1"],          # no effect in Trapster 1.2.3 (finding N9); kept for compatibility
        "interface": d["interface"],
        "hostname": d["hostname"],
        "domain": d["domain"],
        "trusted_proxies": [],
        "services": services,
        "logger": {"output": "file", "format": "default",
                   "kwargs": {"logfile": "/var/log/trapster-community.log", "mode": "a"}},
    }


NETPLAN_HEADER = "# Written by the honeypot management page: decoy address."


def render_decoy_netplan(app):
    """The file that replaces /etc/netplan/00-installer-config.yaml on the honeypot (same layout as the installer's)."""
    d = app["decoy"]
    nic = d["interface"]
    if is_one_box(app):
        return _render_one_box_netplan(d, nic)
    if d.get("vlan"):
        body = {"addresses": [d["address"]], "routes": [{"to": "default", "via": d["gateway"]}],
                "nameservers": {"addresses": d.get("dns", [])}, "dhcp4": False}
        name = f"{nic}.{d['vlan']}"
        net = {"network": {"version": 2, "ethernets": {nic: {"dhcp4": False}},
                           "vlans": {name: dict(body, id=d["vlan"], link=nic)}}}
        return NETPLAN_HEADER + "\n" + _yaml(net)
    lines = [NETPLAN_HEADER, "network:", "  ethernets:", f"    {nic}:",
             "      addresses:", f"      - {d['address']}"]
    if d.get("mac"):
        lines += ["      match:", f"        macaddress: {d['mac']}"]
    if d.get("dns"):
        lines += ["      nameservers:", "        addresses:"]
        lines += [f"        - {x}" for x in d["dns"]]
        lines += ["        search: []"]
    lines += ["      routes:", "      - to: default", f"        via: {d['gateway']}"]
    if d.get("mac"):
        lines += [f"      set-name: {nic}"]
    lines += ["  version: 2"]
    return "\n".join(lines) + "\n"


ONE_BOX_TABLE = 100


def _render_one_box_netplan(d, nic):
    """Decoy address when the same machine also has a management interface.

    The default route stays with the management network, so updates and alert emails never leave
    through the decoy. Only traffic from the decoy's own address uses the decoy's gateway (its own
    routing table). ignore-carrier keeps the address while the cable is out: without an address
    Trapster would listen on every interface, the management one included.
    """
    net = ipaddress.ip_interface(d["address"]).network
    body = {"dhcp4": False, "dhcp6": False, "accept-ra": False, "link-local": [], "ignore-carrier": True,
            "optional": True, "addresses": [d["address"]],
            "routes": [{"to": "default", "via": d["gateway"], "table": ONE_BOX_TABLE},
                       {"to": str(net), "scope": "link", "table": ONE_BOX_TABLE}],
            "routing-policy": [{"from": str(ipaddress.ip_interface(d["address"]).ip), "table": ONE_BOX_TABLE}]}
    nic_body = dict(body)
    if d.get("mac"):
        nic_body["macaddress"] = d["mac"]
    if not d.get("vlan"):
        return NETPLAN_HEADER + "\n" + _yaml({"network": {"version": 2, "ethernets": {nic: nic_body}}})
    name = f"{nic}.{d['vlan']}"
    parent = {"dhcp4": False, "dhcp6": False, "accept-ra": False, "link-local": [], "ignore-carrier": True, "optional": True}
    if d.get("mac"):
        parent["macaddress"] = d["mac"]
    return NETPLAN_HEADER + "\n" + _yaml({"network": {"version": 2, "ethernets": {nic: parent},
                                                      "vlans": {name: dict(body, id=d["vlan"], link=nic)}}})


def render_mgmt_dhcpcd(app):
    m = app["management"]
    dns = " ".join(m.get("fallback_dns", []))
    lines = ["# Written by the appliance page. Management address.",
             "# dhcpcd must own this interface alone: netplan marks it as not managed.",
             "noipv4ll", f"allowinterfaces {m['interface']}", ""]
    if m["mode"] == "static":
        lines += [f"interface {m['interface']}", f"static ip_address={m['fallback_address']}",
                  f"static routers={m['fallback_gateway']}", f"static domain_name_servers={dns}"]
    else:
        lines += ["profile static_mgmt", f"static ip_address={m['fallback_address']}",
                  f"static routers={m['fallback_gateway']}", f"static domain_name_servers={dns}", "",
                  f"interface {m['interface']}", "fallback static_mgmt", "fallback_time 10"]
    return "\n".join(lines) + "\n"


def render_grafana_smtp(app):
    """The GF_SMTP_* block, password excluded: the apply script keeps the stored one."""
    a = app["alerts"]
    for v in (a["smtp_host"], a["smtp_user"], a["from_address"], a["from_name"]):
        if SHELL_UNSAFE & set(v):
            raise Invalid("alerts: quotes and shell characters are not allowed")
    lines = ["# BEGIN honeypot email alerts", "GF_SMTP_ENABLED=true",
             f"GF_SMTP_HOST='{a['smtp_host']}:{a['smtp_port']}'"]
    if a["smtp_port"] != 465:          # 465 = implicit TLS, chosen by Grafana from the port
        lines.append("GF_SMTP_STARTTLS_POLICY='MandatoryStartTLS'")
    lines += [f"GF_SMTP_USER='{a['smtp_user']}'", "GF_SMTP_PASSWORD=<kept from the current file>",
              f"GF_SMTP_FROM_ADDRESS='{a['from_address']}'", f"GF_SMTP_FROM_NAME='{a['from_name']}'",
              "# END honeypot email alerts"]
    return "\n".join(lines) + "\n"


def render_alert_recipients(app):
    return ",".join(app["alerts"]["recipients"]) + "\n"


def render_scan_allow(app):
    ips = (app.get("advanced") or {}).get("scan_allow_src") or []
    out = ["#!/usr/sbin/nft -f", "# Written by the appliance page: sources the scan sensor does not log.",
           "flush set inet hp_scan_sensor allow_src"]
    if ips:
        out.append("add element inet hp_scan_sensor allow_src { " + ", ".join(ips) + " }")
    return "\n".join(out) + "\n"


def _yaml(obj, indent=0):
    """Tiny YAML writer for the netplan dict (no PyYAML on the VMs by default)."""
    pad = "  " * indent
    out = []
    for k, v in obj.items():
        if isinstance(v, dict):
            out.append(f"{pad}{k}:")
            out.append(_yaml(v, indent + 1).rstrip("\n"))
        elif isinstance(v, list):
            if not v:
                out.append(f"{pad}{k}: []")
            elif all(isinstance(x, dict) for x in v):
                out.append(f"{pad}{k}:")
                for x in v:
                    items = list(x.items())
                    out.append(f"{pad}  - {items[0][0]}: {items[0][1]}")
                    for kk, vv in items[1:]:
                        out.append(f"{pad}    {kk}: {vv}")
            else:
                out.append(f"{pad}{k}: [{', '.join(str(x) for x in v)}]")
        elif isinstance(v, bool):
            out.append(f"{pad}{k}: {'true' if v else 'false'}")
        else:
            out.append(f"{pad}{k}: {v}")
    return "\n".join(out) + "\n"


RENDERERS = {
    "trapster.generated.conf": lambda app: json.dumps(build_trapster(app), indent=2) + "\n",
    "netplan.yaml": render_decoy_netplan,
    "dhcpcd.conf": render_mgmt_dhcpcd,
    "grafana-smtp.env": render_grafana_smtp,
    "alert-recipients.txt": render_alert_recipients,
    "scan-allow.nft": render_scan_allow,
}


def main(argv):
    if len(argv) < 3 or argv[1] not in ("validate", "trapster", "render"):
        print(__doc__)
        return 2
    app = _load(argv[2])
    try:
        validate(app)
        if argv[1] == "validate":
            print("OK: settings are valid")
        elif argv[1] == "trapster":
            print(json.dumps(build_trapster(app), indent=2))
        else:
            out = argv[3]
            os.makedirs(out, exist_ok=True)
            for name, fn in RENDERERS.items():
                with open(os.path.join(out, name), "w", encoding="utf-8") as f:
                    f.write(fn(app))
                print(f"wrote {os.path.join(out, name)}")
    except Invalid as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
