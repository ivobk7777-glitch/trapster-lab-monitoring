"""Agent endpoints: the honeypot pulls its rendered files from here.

Only the honeypot's address may call these. Dryrun mode answers 503.
"""
import json
import os

from flask import Blueprint, abort, current_app, jsonify, request, send_from_directory

agent_bp = Blueprint("agent", __name__, url_prefix="/agent")

PULLABLE_FILES = ("trapster.generated.conf", "60-decoy.yaml", "scan-allow.nft")


@agent_bp.before_request
def only_honeypot():
    if current_app.config["HP_UI_MODE"] == "dryrun":
        return jsonify(error="Agent endpoints are not available in dryrun mode."), 503
    if request.remote_addr not in current_app.config["AGENT_CLIENTS"]:
        abort(403)


@agent_bp.route("/<name>", methods=["GET"])
def get_file(name):
    if name not in PULLABLE_FILES:
        abort(404)
    return send_from_directory(current_app.config["AGENT_DIR"], name, mimetype="text/plain")


@agent_bp.route("/result", methods=["POST"])
def post_result():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    record = {
        "status": str(data.get("status", ""))[:200],
        "detail": str(data.get("detail", ""))[:2000],
    }
    path = current_app.config["AGENT_RESULT_FILE"]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(record, f, indent=2)
        f.write("\n")
    return jsonify(ok=True)
