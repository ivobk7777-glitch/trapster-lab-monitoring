#!/usr/bin/env python3
"""Honeypot appliance management web page.

Run from the repo root:
  python3 -m flask --app webui/app/app.py run --port 8443
  python3 -m flask --app webui/app/app.py run --cert adhoc --port 8443

Set HP_UI_MODE=live for the deployed version (default: dryrun).
"""
import copy
import json
import os
import secrets
import shutil
import subprocess
import sys
from datetime import datetime
from difflib import unified_diff
from functools import wraps

from flask import (
    Flask, abort, flash, g, redirect, render_template,
    request, session, url_for,
)

HERE = os.path.dirname(os.path.abspath(__file__))
WEBUI_DIR = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(WEBUI_DIR, "engine"))
import appliance as eng  # noqa: E402

import auth  # noqa: E402

MODE = os.environ.get("HP_UI_MODE", "dryrun")

if MODE == "dryrun":
    DATA_DIR = os.path.join(WEBUI_DIR, ".dryrun")
else:
    DATA_DIR = "/etc/honeypot-ui"

ADMIN_FILE = os.path.join(DATA_DIR, "admin.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "appliance.json")
PENDING_FILE = os.path.join(DATA_DIR, "pending.json")
CURRENT_DIR = os.path.join(DATA_DIR, "current")

SERVICE_LABELS = {
    "ssh": "Remote login (SSH)",
    "http": "Web page (HTTP)",
    "https": "Secure web page (HTTPS)",
    "ftp": "File transfer (FTP)",
    "telnet": "Terminal (Telnet)",
    "snmp": "Network monitoring (SNMP)",
    "ldap": "Directory (LDAP)",
    "ldaps": "Secure directory (LDAPS)",
    "rsync": "File backup (rsync)",
    "mssql": "Database (MSSQL)",
    "mysql": "Database (MySQL)",
    "postgres": "Database (PostgreSQL)",
    "rdp": "Remote desktop (RDP)",
    "vnc": "Remote screen (VNC)",
    "dns": "DNS relay",
}

SKIN_LABELS = {
    "default_apache": "Apache default page",
    "default_iis": "IIS default page",
    "demo_api": "Demo API",
    "demo_ai": "Demo AI",
    "fortigate": "FortiGate login",
}

FIELD_LABELS = {
    "version": "Version banner",
    "banner": "Login message",
    "skin": "Page look",
    "common_name": "Certificate name",
    "modules": "Shared folder names",
    "basic_auth": "Require login",
    "username": "Username",
    "password": "Password",
    "level": "Directory level",
    "ntlm_hostname": "NTLM hostname",
    "ntlm_domain": "NTLM domain",
    "hostname": "Server hostname",
    "auth_plugin": "Auth plugin",
    "target_dns": "Forward to",
    "users": "Login accounts",
}

# Services grouped for the Advanced page
ADVANCED_GROUPS = {
    "web": {
        "label": "Web pages (HTTP and HTTPS)",
        "services": ["http", "https"],
        "shared_fields": {"skin"},
    },
}

app = Flask(
    __name__,
    template_folder=os.path.join(HERE, "templates"),
    static_folder=os.path.join(HERE, "static"),
)
app.secret_key = secrets.token_bytes(32)
app.config["PERMANENT_SESSION_LIFETIME"] = 1800

if MODE != "dryrun":
    app.config.update(
        SESSION_COOKIE_NAME="__Host-session",
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_PATH="/",
    )
else:
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
    )

app.config.update(
    HP_UI_MODE=MODE,
    AGENT_DIR=CURRENT_DIR,
    # install-webui.sh sets this; on the one-box appliance the agent comes from 127.0.0.1.
    AGENT_CLIENTS=tuple(os.environ.get("HP_AGENT_CLIENTS", "192.168.20.10").split()),
    AGENT_RESULT_FILE=os.path.join(DATA_DIR, "agent-result.json"),
    MAX_CONTENT_LENGTH=16 * 1024,
)

from agent import agent_bp  # noqa: E402
app.register_blueprint(agent_bp)


# ---- helpers ----

def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(32)
    return session["_csrf"]


def load_settings():
    if os.path.isfile(SETTINGS_FILE):
        with open(SETTINGS_FILE) as f:
            return json.load(f)
    example = os.path.join(WEBUI_DIR, "appliance.example.json")
    with open(example) as f:
        return json.load(f)


def save_settings(cfg):
    os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
    with open(SETTINGS_FILE, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")


def save_pending(cfg, smtp_password=""):
    os.makedirs(os.path.dirname(PENDING_FILE), exist_ok=True)
    data = {"config": cfg, "smtp_password": smtp_password}
    fd = os.open(PENDING_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)


def load_pending():
    if not os.path.isfile(PENDING_FILE):
        return None, ""
    with open(PENDING_FILE) as f:
        data = json.load(f)
    return data.get("config"), data.get("smtp_password", "")


def clear_pending():
    if os.path.isfile(PENDING_FILE):
        os.remove(PENDING_FILE)


def render_files(cfg):
    """Render all output files from a config. Returns {name: content}."""
    rendered = {}
    for name, fn in eng.RENDERERS.items():
        rendered[name] = fn(cfg)
    return rendered


def compute_diff(old_files, new_files):
    """Compute unified diffs between two sets of rendered files."""
    diffs = []
    all_names = sorted(set(list(old_files.keys()) + list(new_files.keys())))
    for name in all_names:
        old = old_files.get(name, "").splitlines(keepends=True)
        new = new_files.get(name, "").splitlines(keepends=True)
        diff_lines = list(unified_diff(old, new, fromfile=name, tofile=name))
        if diff_lines:
            diffs.append({"name": name, "lines": diff_lines})
    return diffs


def load_current_rendered():
    """Load the last-applied rendered files."""
    files = {}
    if os.path.isdir(CURRENT_DIR):
        for name in os.listdir(CURRENT_DIR):
            path = os.path.join(CURRENT_DIR, name)
            if os.path.isfile(path):
                with open(path) as f:
                    files[name] = f.read()
    return files


def save_current_rendered(rendered):
    """Save rendered files as the new current baseline."""
    os.makedirs(CURRENT_DIR, exist_ok=True)
    for name, content in rendered.items():
        with open(os.path.join(CURRENT_DIR, name), "w") as f:
            f.write(content)


APPLY_DIR = "/var/lib/honeypot-ui/apply"
APPLY_UNIT = "hp-apply-logserver.service"


def apply_alerts_live(cfg, smtp_password):
    """Hand the alert settings to the root helper. Returns (ok, message)."""
    os.makedirs(APPLY_DIR, mode=0o700, exist_ok=True)
    with open(os.path.join(APPLY_DIR, "alerts.json"), "w") as f:
        json.dump({"alerts": cfg["alerts"]}, f)
    pw_path = os.path.join(APPLY_DIR, "smtp_password")
    result_path = os.path.join(APPLY_DIR, "result.txt")
    if os.path.exists(result_path):
        os.remove(result_path)
    try:
        if smtp_password:
            fd = os.open(pw_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(smtp_password)
        proc = subprocess.run(
            ["sudo", "-n", "/usr/bin/systemctl", "start", APPLY_UNIT],
            capture_output=True, text=True, timeout=300,
        )
    finally:
        if os.path.exists(pw_path):
            os.remove(pw_path)
    try:
        with open(result_path) as f:
            message = f.read().strip()[-300:]
    except OSError:
        message = f"no result from the helper (exit {proc.returncode})"
    if proc.returncode != 0:
        return False, f"Alert settings not applied: {message}"
    return True, f"Alert settings applied: {message}"


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapper


def get_persona_safe(role):
    try:
        return eng.load_persona(role)
    except eng.Invalid:
        return eng.load_persona("linux_server")


def build_advanced_sections(persona, catalog, cfg):
    """Build the data structure for the Advanced page template."""
    overrides = cfg.get("advanced", {}).get("overrides", {})
    sections = []
    grouped = set()

    for group_key, group in ADVANCED_GROUPS.items():
        group_fields = []
        shared_done = set()
        for svc_name in group["services"]:
            if svc_name not in persona["services"]:
                continue
            cat_svc = catalog["services"].get(svc_name, {})
            svc_settings = persona["services"][svc_name]["settings"]
            for key, rule in cat_svc.items():
                if rule["type"] == "null":
                    continue
                if key in group.get("shared_fields", set()):
                    if key in shared_done:
                        continue
                    shared_done.add(key)
                cur = overrides.get(svc_name, {}).get(key)
                if cur is None:
                    cur = svc_settings.get(key, "")
                group_fields.append({
                    "service": svc_name,
                    "key": key,
                    "label": FIELD_LABELS.get(key, key.replace("_", " ").title()),
                    "rule": rule,
                    "value": cur,
                    "form_name": f"adv__{svc_name}__{key}",
                })
            grouped.add(svc_name)
        if group_fields:
            sections.append({
                "id": group_key,
                "label": group["label"],
                "fields": group_fields,
                "open": True,
            })

    for svc_name, svc_spec in persona["services"].items():
        if svc_name in grouped:
            continue
        cat_svc = catalog["services"].get(svc_name, {})
        fields = []
        for key, rule in cat_svc.items():
            if rule["type"] == "null":
                continue
            cur = overrides.get(svc_name, {}).get(key)
            if cur is None:
                cur = svc_spec["settings"].get(key, "")
            fields.append({
                "service": svc_name,
                "key": key,
                "label": FIELD_LABELS.get(key, key.replace("_", " ").title()),
                "rule": rule,
                "value": cur,
                "form_name": f"adv__{svc_name}__{key}",
            })
        if fields:
            sections.append({
                "id": svc_name,
                "label": SERVICE_LABELS.get(svc_name, svc_name),
                "fields": fields,
                "open": svc_name in ("ssh",),
            })

    return sections


def parse_advanced_form(form, persona, catalog, cfg):
    """Parse the Advanced form into config updates."""
    overrides = {}
    for svc_name in persona["services"]:
        cat_svc = catalog["services"].get(svc_name, {})
        svc_overrides = {}
        for key, rule in cat_svc.items():
            if rule["type"] == "null":
                continue
            form_name = f"adv__{svc_name}__{key}"
            raw = form.get(form_name)
            if raw is None:
                continue
            raw = raw.strip()
            if rule["type"] == "bool":
                svc_overrides[key] = form_name in form
            elif rule["type"] == "name_list":
                svc_overrides[key] = [s.strip() for s in raw.split(",") if s.strip()]
            elif rule["type"] == "hostname":
                svc_overrides[key] = raw
            elif rule["type"] == "users":
                continue
            else:
                svc_overrides[key] = raw
        if svc_overrides:
            overrides[svc_name] = svc_overrides

    for svc_name in persona["services"]:
        cat_svc = catalog["services"].get(svc_name, {})
        for key, rule in cat_svc.items():
            if rule["type"] != "bool":
                continue
            form_name = f"adv__{svc_name}__{key}"
            overrides.setdefault(svc_name, {})[key] = form_name in form

    scan_raw = form.get("scan_allow_src", "").strip()
    scan_allow = [s.strip() for s in scan_raw.split(",") if s.strip()] if scan_raw else []

    vlan_raw = form.get("vlan", "").strip()
    vlan = int(vlan_raw) if vlan_raw else None

    cfg = copy.deepcopy(cfg)
    cfg.setdefault("advanced", {})["overrides"] = overrides
    cfg["advanced"]["scan_allow_src"] = scan_allow
    cfg["decoy"]["vlan"] = vlan
    return cfg


# ---- middleware ----

def is_agent_request():
    return (request.endpoint or "").startswith("agent.")


@app.before_request
def enforce_setup():
    if request.endpoint in ("static",) or is_agent_request():
        return
    if not auth.admin_exists(ADMIN_FILE):
        if request.endpoint != "firstrun":
            return redirect(url_for("firstrun"))
    elif "user" not in session:
        if request.endpoint not in ("login", "firstrun"):
            return redirect(url_for("login"))


@app.before_request
def check_csrf():
    if request.method == "POST" and not is_agent_request():
        token = request.form.get("_csrf", "")
        expected = session.get("_csrf", "")
        if not token or not expected or not secrets.compare_digest(token, expected):
            abort(403)


@app.before_request
def refresh_session():
    session.permanent = True


@app.before_request
def set_globals():
    if "user" in session:
        cfg = load_settings()
        d = cfg.get("decoy", {})
        persona = get_persona_safe(d.get("role", "linux_server"))
        g.hostname = d.get("hostname", "honeypot")
        g.role_title = persona.get("title", "")
        g.cfg = cfg


@app.after_request
def security_headers(resp):
    resp.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.context_processor
def inject_helpers():
    return {"csrf_token": csrf_token, "mode": MODE}


# ---- routes ----

@app.route("/")
def index():
    if not auth.admin_exists(ADMIN_FILE):
        return redirect(url_for("firstrun"))
    if "user" not in session:
        return redirect(url_for("login"))
    return redirect(url_for("status"))


@app.route("/firstrun", methods=["GET", "POST"])
def firstrun():
    if auth.admin_exists(ADMIN_FILE):
        return redirect(url_for("login"))
    error = None
    username = ""
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        password2 = request.form.get("password2", "")
        if password != password2:
            error = "The passwords do not match."
        else:
            error = auth.create_admin(ADMIN_FILE, username, password)
        if not error:
            if not os.path.isfile(SETTINGS_FILE):
                example = os.path.join(WEBUI_DIR, "appliance.example.json")
                with open(example) as f:
                    save_settings(json.load(f))
            session.clear()
            session["user"] = username
            session["_csrf"] = secrets.token_hex(32)
            return redirect(url_for("status"))
    return render_template("firstrun.html", error=error, username=username)


@app.route("/login", methods=["GET", "POST"])
def login():
    if not auth.admin_exists(ADMIN_FILE):
        return redirect(url_for("firstrun"))
    error = None
    username = ""
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        ok, error = auth.verify_login(ADMIN_FILE, username, password)
        if ok:
            session.clear()
            session["user"] = username
            session["_csrf"] = secrets.token_hex(32)
            return redirect(url_for("status"))
    return render_template("login.html", error=error, username=username)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/status")
@login_required
def status():
    cfg = load_settings()
    d = cfg.get("decoy", {})
    persona = get_persona_safe(d.get("role", "linux_server"))
    services = []
    built = eng.build_trapster(cfg)
    for svc_name, entries in built["services"].items():
        cat = eng.load_catalog()
        proto = "UDP" if svc_name in cat["udp_services"] else ""
        for entry in entries:
            services.append({
                "label": SERVICE_LABELS.get(svc_name, svc_name),
                "port": entry["port"],
                "proto": proto,
                "state": "Listening",
            })
    services.sort(key=lambda s: s["port"])
    return render_template(
        "status.html",
        active_page="status",
        cfg=cfg,
        persona=persona,
        services=services,
        sample=MODE == "dryrun",
    )


@app.route("/decoy", methods=["GET", "POST"])
@login_required
def decoy():
    cfg = load_settings()
    catalog = eng.load_catalog()
    error = None

    if request.method == "POST":
        old_role = cfg["decoy"]["role"]
        new_role = request.form.get("role", old_role)
        cfg["decoy"]["role"] = new_role
        cfg["decoy"]["hostname"] = request.form.get("hostname", "").strip()
        cfg["decoy"]["domain"] = request.form.get("domain", "").strip()
        cfg["decoy"]["address"] = request.form.get("address", "").strip()
        cfg["decoy"]["gateway"] = request.form.get("gateway", "").strip()

        try:
            persona = eng.load_persona(new_role)
        except eng.Invalid:
            persona = eng.load_persona("linux_server")
            cfg["decoy"]["role"] = "linux_server"

        services = {}
        # The submitted form was rendered for the role the page was loaded with. When
        # the role changes, a service the new role enables by default has no checkbox
        # in that form, and reading its absence as "unticked" would silently switch it
        # off (Linux Server -> Network Appliance lost telnet this way). On a role
        # change, take the new persona's defaults and let the user adjust them after.
        if cfg["decoy"]["role"] == old_role:
            for svc_name in persona["services"]:
                enabled = f"svc_{svc_name}_on" in request.form
                port_raw = request.form.get(f"svc_{svc_name}_port", "").strip()
                svc = {}
                if not enabled and persona["services"][svc_name]["enabled"]:
                    svc["enabled"] = False
                elif enabled and not persona["services"][svc_name]["enabled"]:
                    svc["enabled"] = True
                if port_raw:
                    try:
                        svc["port"] = int(port_raw)
                    except ValueError:
                        error = f"decoy.services.{svc_name}.port: not a number"
                if svc:
                    services[svc_name] = svc
        cfg["decoy"]["services"] = services

        if request.form.get("action") == "review" and not error:
            try:
                eng.validate(cfg, catalog)
            except eng.Invalid as e:
                error = str(e)
            else:
                save_pending(cfg)
                return redirect(url_for("review"))
    else:
        try:
            persona = eng.load_persona(cfg["decoy"]["role"])
        except eng.Invalid:
            persona = eng.load_persona("linux_server")

    svc_display = []
    chosen = cfg["decoy"].get("services", {})
    for svc_name, svc_spec in persona["services"].items():
        sel = chosen.get(svc_name, {})
        svc_display.append({
            "name": svc_name,
            "label": SERVICE_LABELS.get(svc_name, svc_name),
            "enabled": sel.get("enabled", svc_spec["enabled"]),
            "port": sel.get("port", svc_spec["port"]),
            "default_enabled": svc_spec["enabled"],
        })

    personas = eng.list_personas()
    return render_template(
        "decoy.html",
        active_page="decoy",
        cfg=cfg,
        persona=persona,
        personas=personas,
        services=svc_display,
        error=error,
    )


@app.route("/alerts", methods=["GET", "POST"])
@login_required
def alerts():
    cfg = load_settings()
    error = None
    smtp_password = ""
    test_result = session.pop("test_result", None)

    if request.method == "POST":
        action = request.form.get("action", "")
        rcpt_raw = request.form.get("recipients", "").strip()
        cfg["alerts"]["recipients"] = [r.strip() for r in rcpt_raw.split(",") if r.strip()]
        cfg["alerts"]["smtp_host"] = request.form.get("smtp_host", "").strip()
        port_raw = request.form.get("smtp_port", "587")
        cfg["alerts"]["smtp_port"] = 465 if port_raw == "465" else 587
        smtp_user = request.form.get("smtp_user", "").strip()
        cfg["alerts"]["smtp_user"] = smtp_user
        cfg["alerts"]["from_address"] = smtp_user
        cfg["alerts"]["from_name"] = cfg["alerts"].get("from_name", "Honeypot appliance")
        smtp_password = request.form.get("smtp_password", "")

        if action == "test":
            if MODE == "dryrun":
                session["test_result"] = {
                    "ok": True,
                    "message": f"(sample) Would send through {cfg['alerts']['smtp_host']}:{cfg['alerts']['smtp_port']}.",
                }
            else:
                session["test_result"] = {"ok": False, "message": "Live test not implemented yet."}
            return redirect(url_for("alerts"))

        if action == "review":
            try:
                eng.validate(cfg)
            except eng.Invalid as e:
                error = str(e)
            else:
                save_pending(cfg, smtp_password)
                return redirect(url_for("review"))

    return render_template(
        "alerts.html",
        active_page="alerts",
        cfg=cfg,
        error=error,
        test_result=test_result,
    )


@app.route("/network", methods=["GET", "POST"])
@login_required
def network():
    cfg = load_settings()
    error = None

    if request.method == "POST":
        cfg["management"]["mode"] = request.form.get("mode", "dhcp_fallback")
        cfg["management"]["fallback_address"] = request.form.get("fallback_address", "").strip()
        cfg["management"]["fallback_gateway"] = request.form.get("fallback_gateway", "").strip()
        dns_raw = request.form.get("fallback_dns", "").strip()
        cfg["management"]["fallback_dns"] = [d.strip() for d in dns_raw.split(",") if d.strip()]

        if request.form.get("action") == "review":
            try:
                eng.validate(cfg)
            except eng.Invalid as e:
                error = str(e)
            else:
                save_pending(cfg)
                return redirect(url_for("review"))

    return render_template(
        "network.html",
        active_page="network",
        cfg=cfg,
        error=error,
    )


@app.route("/advanced", methods=["GET", "POST"])
@login_required
def advanced():
    cfg = load_settings()
    catalog = eng.load_catalog()
    error = None

    role = cfg["decoy"].get("role", "linux_server")
    try:
        persona = eng.load_persona(role)
    except eng.Invalid:
        persona = eng.load_persona("linux_server")

    if request.method == "POST":
        action = request.form.get("action", "")

        if action == "reset":
            cfg["advanced"] = {"overrides": {}, "scan_allow_src": []}
            cfg["decoy"]["vlan"] = None
            save_settings(cfg)
            return redirect(url_for("advanced"))

        cfg = parse_advanced_form(request.form, persona, catalog, cfg)

        if action == "review":
            try:
                eng.validate(cfg, catalog)
            except eng.Invalid as e:
                error = str(e)
            else:
                save_pending(cfg)
                return redirect(url_for("review"))

    sections = build_advanced_sections(persona, catalog, cfg)
    scan_allow = cfg.get("advanced", {}).get("scan_allow_src", [])
    vlan = cfg.get("decoy", {}).get("vlan")

    return render_template(
        "advanced.html",
        active_page="advanced",
        cfg=cfg,
        persona=persona,
        sections=sections,
        scan_allow=", ".join(scan_allow),
        vlan=vlan if vlan else "",
        error=error,
        SKIN_LABELS=SKIN_LABELS,
    )


@app.route("/review")
@login_required
def review():
    pending, smtp_password = load_pending()
    if not pending:
        return redirect(url_for("status"))
    try:
        new_rendered = render_files(pending)
    except eng.Invalid as e:
        flash(str(e))
        clear_pending()
        return redirect(url_for("status"))
    old_rendered = load_current_rendered()
    diffs = compute_diff(old_rendered, new_rendered)
    return render_template(
        "review.html",
        active_page=None,
        diffs=diffs,
        no_changes=len(diffs) == 0,
    )


@app.route("/review/apply", methods=["POST"])
@login_required
def apply_changes():
    pending, smtp_password = load_pending()
    if not pending:
        return redirect(url_for("status"))

    try:
        rendered = render_files(pending)
    except eng.Invalid as e:
        flash(str(e))
        clear_pending()
        return redirect(url_for("status"))

    if MODE == "dryrun":
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = os.path.join(WEBUI_DIR, ".dryrun", stamp)
        os.makedirs(out_dir, exist_ok=True)
        for name, content in rendered.items():
            with open(os.path.join(out_dir, name), "w") as f:
                f.write(content)
        save_current_rendered(rendered)
        save_settings(pending)
        clear_pending()
        flash(f"Applied (dryrun). Files written to .dryrun/{stamp}/")
    else:
        if smtp_password or pending.get("alerts") != load_settings().get("alerts"):
            ok, message = apply_alerts_live(pending, smtp_password)
            if not ok:
                flash(message)
                return redirect(url_for("alerts"))
        else:
            message = "Settings saved."
        save_current_rendered(rendered)
        save_settings(pending)
        clear_pending()
        flash(f"{message} The honeypot picks up decoy changes on its next check.")

    return redirect(url_for("status"))
