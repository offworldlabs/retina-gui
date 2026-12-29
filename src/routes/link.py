"""Linking a desktop node to its owner's account: the page, its status and the ask.

retina-telemetry talks to the server. This side shows what its status document
says and leaves it one file, the ask for a code.
See docs/features/desktop-mode.md#linking-to-an-account.
"""

from flask import Blueprint, abort, jsonify, render_template

from link_view import view_name
from node_platform import is_desktop
from routes.fleet import HELP

bp = Blueprint("link", __name__)

# States in which telemetry ignores an ask, and what to say instead of leaving
# one. It never acts on that ask later, so nobody would answer it.
ASK_REFUSED = {
    "linked": "This computer is already linked to an account.",
    "approved": "The link is already confirmed on the website. This computer gets its node ID next.",
}

# How telemetry starts its sentence for a server it can't reach. The panel has a
# notice of its own for that.
NO_CONNECTION = "There is no connection to the server."


@bp.before_request
def _desktop_only():
    if not is_desktop():
        abort(404)


@bp.app_template_filter("linked_account")
def linked_account(telemetry):
    """The address of the account that has this computer, or None.

    Only an `owned` claim names an owner: in any other the address was merely offered.
    """
    telemetry = telemetry or {}
    claim = telemetry.get("claim")
    if (telemetry.get("link") or {}).get("state") != "linked" or not isinstance(claim, dict):
        return None
    return claim.get("email") if claim.get("state") == "owned" else None


def link_status(telemetry):
    """What /link/status answers, from what TelemetryStatus.read() returned."""
    telemetry = telemetry or {}
    link = telemetry.get("link") or {}
    state = link.get("state")
    told = state in ("linked", "approved") or (state == "refused" and link.get("reason") == "config")
    detail = telemetry.get("detail") if told else None
    if link.get("offline") and (detail or "").startswith(NO_CONNECTION):
        detail = None
    return {
        "link": telemetry.get("link"),
        "node_id": telemetry.get("node_id"),
        "telemetry": "absent" if not telemetry else "stale" if telemetry["stale"] else "running",
        "detail": detail,
        "account": linked_account(telemetry),
    }


@bp.app_template_global("link_panel")
def link_panel():
    """The view and the status _link_panel.html starts from, read when a page includes it."""
    from app import telemetry_status

    telemetry = telemetry_status.read()
    # HELP's first card is the Retina Discord.
    return {"view": view_name(telemetry), "status": link_status(telemetry), "discord": HELP[0]["url"]}


@bp.route("/link")
def page():
    from app import device_state

    in_setup = device_state.is_setup_wizard_in_progress()
    return render_template("link.html", setup_in_progress=in_setup,
                           setup_finished=device_state.has_completed_setup_wizard() and not in_setup)


@bp.route("/link/status")
def status():
    from app import telemetry_status

    response = jsonify(link_status(telemetry_status.read()))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.route("/link/request", methods=["POST"])
def request_code():
    """Ask telemetry for a code. 202 with the ask's `requested_at`, which the
    status repeats as `asked_at` once telemetry answers this ask."""
    from app import app, device_state, telemetry_status

    link = (telemetry_status.read() or {}).get("link") or {}
    # A stale document counts too: telemetry comes back in the state it last
    # reported and ignores the ask then.
    refusal = ASK_REFUSED.get(link.get("state"))
    if refusal:
        return jsonify({"success": False, "error": refusal}), 409
    try:
        requested_at = device_state.save_link_request()
    except OSError as e:
        app.logger.error(f"Could not write the ask for a link code: {e}")
        return jsonify({"success": False,
                        "error": "This computer could not save the request. Check that its disk is not full, "
                                 "then try again."}), 500
    return jsonify({"success": True, "requested_at": requested_at}), 202
