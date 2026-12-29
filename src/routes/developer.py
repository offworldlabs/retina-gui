"""The Developer tab: developer tooling that is not part of the customer product.

It exists only in developer mode (the developer-mode flag file); without it
every route here is a 404 and the tab is not drawn. See
docs/features/config-editor.md#developer-mode.

It holds the Drone Testing group (detection profiles and the Processing section)
the approach warning switch, the detections download and the raw signal
recorder. retina-gui records nothing itself: the iq-recorder service in the retina-node dev build does, on its own
port. This module is a thin, same-origin front for it, so the button works on
every pathway the Tracker does (the recorder's own port is LAN only) and sits
behind retina-gui's CSRF protection.
"""

import json
import os
import re
import time
from datetime import datetime, timezone

import requests
from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, stream_with_context
from pydantic import ValidationError

from config_schema import ProcessingFormConfig, model_values
from form_utils import schema_to_form_fields

bp = Blueprint('developer', __name__, url_prefix='/developer')

RECORDER_TIMEOUT_S = 5
# Mirrors iq-recorder's NAME_RE (retina-node, another repo); it checks again.
# rec-<node id>-<UTC time>, or rec-<UTC time> for a recording made before the
# recorder put the node id in the name.
RECORDING_NAME = re.compile(r"rec-(?:[A-Za-z0-9]{1,32}-)?\d{8}T\d{6}Z")
_UNLABELLED = re.compile(r"rec-(\d{8}T\d{6}Z)")


def _node_label():
    """This node's id as it goes into a recording's name: letters and digits only.

    The recorder's container cannot see the node's identity file, so the id is
    handed to it with each start. Empty when the node has no id to give."""
    from app import get_node_id
    node_id = get_node_id()
    if not node_id or node_id == 'Unknown':   # what get_node_id answers when there is none
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", str(node_id))[:32]


def _download_name(name):
    """The file name a download is saved under. A recording whose own name has
    no node id (an older recording, or an older recorder) gets this node's, so
    two nodes' downloads never share a name."""
    label, old = _node_label(), _UNLABELLED.fullmatch(name)
    return f"rec-{label}-{old.group(1)}.tar" if old and label else f"{name}.tar"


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


# Detection profiles: named sets of Processing values, filled into the form by
# the page and saved through the Processing save, never written from here.
# Each value must pass ProcessingFormConfig (tests check it). A None clears an
# optional field. See docs/features/config-editor.md#detection-profiles
DETECTION_PROFILES = (
    {
        "id": "drone",
        "name": "Drone",
        "summary": "Small, slow and close. Tests the slow Doppler rows and the nearest delays, "
                   "and looks only at the near field so the lower threshold stays affordable.",
        "values": {
            "detection_minDoppler": 2, "detection_maxReportedDoppler": 100,
            "detection_minDelay": 1, "ambiguity_delayMax": 60,
            "detection_pfa": 1e-4, "detection_nCentroid": 3,
            "ambiguity_dopplerWindow": "hann",
        },
    },
    {
        "id": "plane",
        "name": "Plane",
        "summary": "Fast and far. The released settings: slow clutter and the noise beside the "
                   "direct signal are kept out, and the full range is processed.",
        "values": {
            "detection_minDoppler": 15, "detection_maxReportedDoppler": None,
            "detection_minDelay": 5, "ambiguity_delayMax": 400,
            "detection_pfa": 1e-5, "detection_nCentroid": 6,
            "ambiguity_dopplerWindow": "none",
        },
    },
    {
        "id": "all",
        "name": "All-round",
        "summary": "A compromise that keeps the full range and opens up most of the slow, near "
                   "corner. Expect more clutter than Plane and a weaker drone picture than Drone.",
        "values": {
            "detection_minDoppler": 4, "detection_maxReportedDoppler": None,
            "detection_minDelay": 2, "ambiguity_delayMax": 400,
            "detection_pfa": 1e-5, "detection_nCentroid": 4,
            "ambiguity_dopplerWindow": "hann",
        },
    },
)


def _render_page(config_errors=None, processing_flat=None):
    """The page from the merged config. A rejected Processing save passes its
    errors and submitted values, so the section shows the submission."""
    from app import DEV_MODE, config_mgr
    from config_manager import ConfigManager

    try:
        config = config_mgr.load_merged_config() or {}
    except Exception:
        config = {}
    if processing_flat is None:
        processing_flat = ConfigManager.flatten_processing_for_form(config.get('process', {}) or {})
    capture = config.get('capture', {}) or {}
    return render_template(
        'developer.html', active_page='developer',
        processing_fields=schema_to_form_fields(ProcessingFormConfig, processing_flat),
        config_errors=config_errors,
        profiles=DETECTION_PROFILES,
        capture_fc=capture.get('fc'), capture_fs=capture.get('fs'),
        retina_installed=config_mgr.is_retina_node_installed() or DEV_MODE or request.args.get('demo') == '1')


@bp.route('')
def page():
    _require_developer_mode()
    return _render_page()


def _processing_errors(values):
    """Per-field errors for Processing values that pass on their own but not
    together. blah2 refuses to start on the first, so it must not be saved."""
    errors = {}
    max_reported = values.get('detection_maxReportedDoppler')
    if max_reported is not None and max_reported < values['detection_minDoppler']:
        errors['process.detection_maxReportedDoppler'] = "must be at least Minimum Doppler"
    if values['detection_minDelay'] >= values['ambiguity_delayMax']:
        errors['process.detection_minDelay'] = "must be below Maximum Delay, or nothing is tested"
    return errors


@bp.route('/processing/save', methods=['POST'])
def save_processing():
    """Save the Processing section to user.yml, then let the page apply it.

    Refuses before writing, with the checks the Configuration pages use.
    See docs/features/config-editor.md#processing-section.
    """
    from app import DEV_MODE, apply_service, calibrator, config_mgr, device_state
    from config_manager import ConfigManager

    _require_developer_mode()
    if device_state.is_setup_wizard_in_progress():
        return redirect('/set-up')

    processing_flat = ConfigManager.parse_processing_form(request.form.to_dict())
    errors = {}

    # Same guards as /config/save. See docs/features/config-editor.md#guards
    if calibrator.is_running() or device_state.is_calibration_locked()[0]:
        errors['_form'] = "Auto-calibration is running. Cancel it before changing configuration."
    else:
        updating, reason = device_state.is_any_update_in_progress()
        if updating and not DEV_MODE:
            errors['_form'] = reason or "A software update is in progress. Try again when it has finished."
        else:
            allowed, reason = apply_service.check()
            if not allowed:
                errors['_form'] = reason

    values = None
    try:
        values = model_values(ProcessingFormConfig(**processing_flat))
    except ValidationError as e:
        errors.update(ConfigManager.format_validation_errors(e, 'process'))
    if values is not None:
        errors.update(_processing_errors(values))

    if errors:
        return _render_page(config_errors=errors, processing_flat=processing_flat)

    merged_config = config_mgr.load_merged_config()
    existing_user = config_mgr.load_user_config()
    nested = ConfigManager.unflatten_processing_from_form(values)
    overrides = config_mgr.compute_user_overrides(nested, merged_config, existing_user, 'process')
    process = ConfigManager.merge_processing_overrides(existing_user.get('process'), overrides)

    new_user_config = dict(existing_user)
    if process:
        new_user_config['process'] = process
    else:
        new_user_config.pop('process', None)
    config_mgr.save_user_config(new_user_config)
    return redirect('/developer?saved=1')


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
    form = {"minutes": minutes, "delay": delay}
    label = _node_label()
    if label:
        form["node"] = label   # a recorder that predates this ignores it
    return _post('/start', form)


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
    headers = {"Content-Disposition": f'attachment; filename="{_download_name(name)}"', "Cache-Control": "no-store"}
    if upstream.headers.get("Content-Length"):
        headers["Content-Length"] = upstream.headers["Content-Length"]
    return Response(stream_with_context(upstream.iter_content(256 * 1024)), mimetype="application/x-tar",
                    headers=headers)


# ── Detections download ────────────────────────────────────────

# A four-hour snapshot is megabytes the sidecar has to build before its first
# byte, so this waits longer than the page's control calls. Used both as the
# read timeout and as the limit on the whole wait for a snapshot.
DOWNLOAD_TIMEOUT_S = 60


def _first_message(upstream, deadline_s):
    """The `data:` payload of a stream's first message, as bytes, or None.

    Cut at the blank line that ends a message, so the stream going quiet after
    its snapshot does not hold the answer back. Gives up after `deadline_s` in
    all: keepalives satisfy a read timeout for ever.
    """
    give_up = time.monotonic() + deadline_s
    buffer = b""
    for chunk in upstream.iter_content(chunk_size=None):
        buffer += chunk.replace(b"\r\n", b"\n")
        while b"\n\n" in buffer:
            message, buffer = buffer.split(b"\n\n", 1)
            for line in message.split(b"\n"):
                if line.startswith(b"data: "):
                    return line[6:]
        if time.monotonic() > give_up:
            return None
    return None


@bp.route('/detections/download')
def detections_download():
    """The tracker's record for ?window= seconds, as a JSON file to keep.

    The snapshot goes into the file as the sidecar sent it, under a header
    saying what was asked for and what the detector was set to.
    See docs/features/config-editor.md#detections-download.
    """
    from app import app, config_mgr, get_node_id
    from routes.tracker import CONNECT_TIMEOUT_S, _tracker_url, _view_window

    _require_developer_mode()
    window_s = _view_window()
    params = {"window": window_s} if window_s else None
    try:
        with requests.get(_tracker_url("/events"), params=params, stream=True,
                          timeout=(CONNECT_TIMEOUT_S, DOWNLOAD_TIMEOUT_S)) as upstream:
            upstream.raise_for_status()
            snapshot = _first_message(upstream, DOWNLOAD_TIMEOUT_S)
    except requests.RequestException as e:
        return jsonify({"error": f"tracker unreachable: {e.__class__.__name__}"}), 502
    if snapshot is None:
        return jsonify({"error": "no snapshot"}), 502
    try:
        json.loads(snapshot)
    except ValueError:
        return jsonify({"error": "the tracker's snapshot was not JSON"}), 502

    try:
        config = config_mgr.load_merged_config() or {}
    except Exception as e:
        app.logger.warning(f"Detections download has no settings, config did not load: {e}")
        config = {}
    capture = config.get("capture", {}) or {}
    now = datetime.now(timezone.utc)
    node_id = get_node_id() or "node"
    header = {
        "format": "retina-gui tracker download",
        "version": 1,
        "node_id": node_id,
        "exported_at": now.isoformat(timespec="seconds"),
        # None is "whatever the sidecar sends when not asked for a window".
        "requested_window_s": window_s,
        "units": {"t": "ms since the Unix epoch, node clock", "delay": "km, bistatic",
                  "doppler": "Hz", "snr": "dB"},
        "settings": {"capture": {"fc": capture.get("fc"), "fs": capture.get("fs")},
                     "process": config.get("process")},
    }
    label = f"{window_s}s" if window_s else "default"
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", str(node_id)) or "node"
    filename = f"detections-{safe_id}-{now.strftime('%Y%m%dT%H%M%SZ')}-{label}.json"
    # Spliced, not re-encoded: the snapshot stays byte for byte what the sidecar sent.
    body = json.dumps(header)[:-1].encode() + b', "snapshot": ' + snapshot + b"}"
    return Response(body, content_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
    })
