"""Authentication helpers for the honeypot appliance web page."""
import json
import os
import secrets
import time

from werkzeug.security import check_password_hash, generate_password_hash

RESERVED_NAMES = {"admin", "root", "administrator", "superuser"}
MIN_PASSWORD_LENGTH = 15
MAX_FAILURES = 10
LOCKOUT_SECONDS = 900

_attempts = {}


def admin_exists(admin_file):
    return os.path.isfile(admin_file)


def create_admin(admin_file, username, password):
    """Create the admin account. Returns an error string or None on success."""
    username = username.strip()
    if not username or len(username) > 32:
        return "Choose a user name of 1 to 32 characters."
    if username.lower() in RESERVED_NAMES:
        return f"The name {username!r} is not allowed. Pick something else."
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"The password must be at least {MIN_PASSWORD_LENGTH} characters."
    os.makedirs(os.path.dirname(admin_file), exist_ok=True)
    data = {
        "username": username,
        "password_hash": generate_password_hash(password),
    }
    fd = os.open(admin_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    return None


def verify_login(admin_file, username, password):
    """Return (success, error_message)."""
    locked, remaining = check_lockout(username)
    if locked:
        mins = int(remaining // 60) + 1
        return False, f"Too many failed attempts. Try again in {mins} minute{'s' if mins != 1 else ''}."

    try:
        with open(admin_file) as f:
            admin = json.load(f)
    except (OSError, json.JSONDecodeError):
        return False, "Internal error reading credentials."

    if username != admin.get("username") or not check_password_hash(
        admin.get("password_hash", ""), password
    ):
        record_failure(username)
        failures = count_recent_failures(username)
        delay = min(2 ** (failures - 1), 30)
        time.sleep(delay)
        return False, "Wrong user name or password."

    clear_failures(username)
    return True, None


def check_lockout(username):
    info = _attempts.get(username)
    if not info:
        return False, 0
    cutoff = time.time() - LOCKOUT_SECONDS
    recent = [t for t in info if t > cutoff]
    if len(recent) >= MAX_FAILURES:
        remaining = LOCKOUT_SECONDS - (time.time() - min(recent))
        return True, max(0, remaining)
    return False, 0


def count_recent_failures(username):
    cutoff = time.time() - LOCKOUT_SECONDS
    return len([t for t in _attempts.get(username, []) if t > cutoff])


def record_failure(username):
    _attempts.setdefault(username, []).append(time.time())
    cutoff = time.time() - LOCKOUT_SECONDS
    _attempts[username] = [t for t in _attempts[username] if t > cutoff]


def clear_failures(username):
    _attempts.pop(username, None)


def get_admin_username(admin_file):
    try:
        with open(admin_file) as f:
            return json.load(f).get("username", "")
    except (OSError, json.JSONDecodeError):
        return ""
