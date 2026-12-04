"""Agent endpoints: the honeypot pulls its files from here.

These endpoints are for Phase C (live mode on VM 104). In dryrun mode
they return 503 with a message.
"""
from flask import Blueprint, abort, jsonify

agent_bp = Blueprint("agent", __name__, url_prefix="/agent")


@agent_bp.before_request
def check_live_mode():
    from app import MODE
    if MODE == "dryrun":
        return jsonify(error="Agent endpoints are not available in dryrun mode."), 503


@agent_bp.route("/<name>", methods=["GET"])
def get_file(name):
    abort(501)


@agent_bp.route("/result", methods=["POST"])
def post_result():
    abort(501)
