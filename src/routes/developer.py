"""The Developer tab: developer tooling that is not part of the customer product.

It exists only in developer mode (the developer-mode flag file); without it
every route here is a 404 and the tab is not drawn. See
docs/features/config-editor.md#developer-mode.

Today it holds one thing, the raw signal recorder. retina-gui records nothing
itself: the iq-recorder service in the retina-node dev build does, on its own
port. This module is a thin, same-origin front for it, so the button works on
every pathway the Tracker does (the recorder's own port is LAN only) and sits
behind retina-gui's CSRF protection.
"""

import os
import re

import requests
from flask import Blueprint, Response, abort, jsonify, render_template, request, stream_with_context

bp = Blueprint('developer', __name__, url_prefix='/developer')

RECORDER_TIMEOUT_S = 5
# Mirrors iq-recorder's NAME_RE (retina-node, another repo); it checks again.
RECORDING_NAME = re.compile(r"rec-\d{8}T\d{6}Z")


def _recorder_url() -> str:
    return os.environ.get('IQ_RECORDER_URL', 'http://127.0.0.1:8091').rstrip('/')


def _require_developer_mode():
    from app import device_state

    if not device_state.is_developer_mode():
        abort(404)


def _status():
    """The recorder's status, or a body that says it could not be reached."""
    try:
        r = requests.get(f"{_recorder_url()}/status", timeout=RECORDER_TIMEOUT_S)
        if r.status_code != 200:
            return {"available": False, "error": f"The recorder answered {r.status_code}."}
        return {"available": True, **r.json()}
    except (requests.RequestException, ValueError):
        return {"available": False,
                "error": "The recorder is not running. It ships with the retina-node drone dev build."}


def _post(path: str, data: dict):
    """Send one action to the recorder and return its status afterwards.

    The recorder answers a form post with a redirect to its own page, which is
    not followed: success or refusal is read from the status that comes back.
    """
    try:
        requests.post(f"{_recorder_url()}{path}", data=data, timeout=RECORDER_TIMEOUT_S, allow_redirects=False)
    except requests.RequestException:
        pass  # _status() reports it
    return jsonify(_status())


@bp.route('')
def page():
    _require_developer_mode()
    return render_template('developer.html', active_page='developer')


@bp.route('/recorder/status')
def recorder_status():
    _require_developer_mode()
    return jsonify(_status())


@bp.route('/recorder/start', methods=['POST'])
def recorder_start():
    _require_developer_mode()
    body = request.get_json(silent=True) or {}
    minutes, delay = body.get('minutes', 'max'), body.get('delay', 0)
    if minutes != 'max':
        try:
            minutes = float(minutes)
        except (TypeError, ValueError):
            return jsonify({"available": True, "refusals": ["Length must be a number of minutes."]}), 400
    try:
        delay = float(delay)
    except (TypeError, ValueError):
        return jsonify({"available": True, "refusals": ["Delay must be a number of minutes."]}), 400
    return _post('/start', {"minutes": minutes, "delay": delay})


@bp.route('/recorder/cancel', methods=['POST'])
def recorder_cancel():
    _require_developer_mode()
    return _post('/cancel', {})


@bp.route('/recorder/delete', methods=['POST'])
def recorder_delete():
    _require_developer_mode()
    name = (request.get_json(silent=True) or {}).get('name', '')
    if not isinstance(name, str) or not RECORDING_NAME.fullmatch(name):
        return jsonify({"available": True, "refusals": ["Not a recording name."]}), 400
    return _post('/delete', {"name": name})


@bp.route('/recorder/download')
def recorder_download():
    """One recording as a single .tar, passed straight through from the recorder.

    Nothing is held here: the recorder writes the tar as it reads the files and
    this hands the bytes on, so a 13 GB recording costs no memory or disk. The
    length is passed on too, so the browser shows progress and notices a cut-off.
    """
    _require_developer_mode()
    name = request.args.get('name', '')
    if not RECORDING_NAME.fullmatch(name):
        abort(404)
    try:
        upstream = requests.get(f"{_recorder_url()}/download", params={"name": name}, stream=True,
                                timeout=RECORDER_TIMEOUT_S)
    except requests.RequestException:
        abort(502)
    if upstream.status_code != 200:
        upstream.close()
        abort(409 if upstream.status_code == 409 else 404)
    headers = {"Content-Disposition": f'attachment; filename="{name}.tar"', "Cache-Control": "no-store"}
    if upstream.headers.get("Content-Length"):
        headers["Content-Length"] = upstream.headers["Content-Length"]
    return Response(stream_with_context(upstream.iter_content(256 * 1024)), mimetype="application/x-tar",
                    headers=headers)
