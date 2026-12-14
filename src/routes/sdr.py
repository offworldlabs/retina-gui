import os
import subprocess
import time

from flask import Blueprint, jsonify, request

import compose
from node_platform import host_only, is_desktop

bp = Blueprint('mode', __name__)

# When the last POST /api/mode {spectrum} arrived (time.monotonic()). The leave
# beacon compares it with its own arrival to tell a reload from a departure.
_spectrum_requested_at = None

# How long the leave beacon waits before acting, so a reload's new page can ask
# for spectrum first. See docs/features/sdr-mode.md#the-leave-beacon.
LEAVE_BEACON_GRACE_SECONDS = 5

_mode_cache = 'radar'  # default mode if file read fails (e.g. dev environment without /data OR on startup before mode is set at least once)

# Gap between the sdrplay_apiService restart and the container recreate.
# Running them back to back has repeatedly wedged the device on real hardware.
# See docs/features/sdr-mode.md#settle-window.
SDRPLAY_RESTART_SETTLE_SECONDS = 30

# Budget for the stack recreate: ~20x the measured 13.5s on a loaded Pi, since
# killing the CLI mid-recreate does real damage (see stack_reconcile).
# See docs/features/sdr-mode.md#recreate-timeout-and-repair.
RECREATE_TIMEOUT_SECONDS = 300


def get_current_mode():
    """Read persisted mode. Returns 'radar', 'spectrum', or 'sdrconnect'."""
    from app import DATA_DIR
    try:
        with open(os.path.join(DATA_DIR, 'mode.txt')) as f:
            mode = f.read().strip()
            return mode if mode in ('radar', 'spectrum', 'sdrconnect') else 'radar'
    except (FileNotFoundError, OSError):
        return _mode_cache


def _write_mode(mode):
    global _mode_cache
    _mode_cache = mode
    from app import DATA_DIR
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, 'mode.txt'), 'w') as f:
            f.write(mode)
    except OSError:
        pass  # dev: no /data — in-memory cache is the fallback


def restart_sdrplay_service(on_phase=None):
    """Restart sdrplay_apiService, forcing it if the unit will not stop.

    A plain restart hangs forever when the device has wedged, because
    sdrplay_apiService ignores SIGTERM. The fallback SIGKILLs it, then
    reset-fails and starts the unit.
    See docs/features/sdr-mode.md#why-a-plain-restart-is-not-enough.

    Never raises: callers treat the restart as best-effort, and a node
    without sdrplay.service (dev machines) must stay a no-op.
    Returns None normally, or a short description of what it had to do.
    A desktop node restarts the sdrplay-api container instead.
    """
    if is_desktop():
        return _restart_sdrplay_container(on_phase)
    if on_phase is not None:
        on_phase('restarting_sdr', None)
    try:
        result = subprocess.run(['systemctl', 'restart', 'sdrplay.service'],
                                capture_output=True, timeout=30)
        if result.returncode == 0:
            return None
        detail = 'systemctl restart returned non-zero'
    except subprocess.TimeoutExpired:
        detail = 'systemctl restart hung (service stuck stopping)'
    except (FileNotFoundError, OSError):
        return None  # no systemd/sdrplay here — dev machine

    if on_phase is not None:
        on_phase('resetting_sdr', None)
    try:
        # -f, not -x: comm is truncated to 15 chars, so -x never matches.
        # Bracketed so it cannot match (and kill) a shell carrying the pattern.
        # See docs/features/sdr-mode.md#the-forced-reset.
        subprocess.run(['pkill', '-9', '-f', '[s]drplay_apiService'],
                       capture_output=True, timeout=15)
        # Killing the process is what releases the stuck job, but systemd
        # needs a moment to reap it before the unit is actionable again.
        time.sleep(3)
        subprocess.run(['systemctl', 'reset-failed', 'sdrplay.service'],
                       capture_output=True, timeout=15)
        # Often a no-op: the restart queued above usually completes on its own
        # once the process dies. Harmless when it already has.
        subprocess.run(['systemctl', 'start', 'sdrplay.service'],
                       capture_output=True, timeout=30)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        return f'{detail}; forced reset also failed ({type(e).__name__})'
    return f'{detail}; forced a reset of sdrplay_apiService'


def _restart_sdrplay_container(on_phase):
    """Desktop: restart the sdrplay-api container, recreating it if that fails.

    Same contract as restart_sdrplay_service (callers hold the restart lock,
    never raises), except that no docker CLI is a failure, not a dev no-op.
    See docs/features/desktop-mode.md#sdr-api-restart.
    """
    from app import RETINA_NODE_PATH

    if on_phase is not None:
        on_phase('restarting_sdr', None)
    try:
        result = compose.run(['restart', compose.SDRPLAY_SERVICE], cwd=RETINA_NODE_PATH,
                             capture_output=True, text=True, timeout=60)
        if result.returncode == 0:
            return None
        detail = f'restart failed ({_output(result)})'
    except subprocess.TimeoutExpired:
        detail = 'restart failed (timed out)'
    except OSError as e:
        return f'restart failed ({type(e).__name__}: {e})'

    if on_phase is not None:
        on_phase('resetting_sdr', None)
    try:
        # The container form of the Pi's forced reset; compose.run adds --no-deps.
        result = compose.run(['up', '-d', '--force-recreate', compose.SDRPLAY_SERVICE],
                             cwd=RETINA_NODE_PATH, capture_output=True, text=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError) as e:
        return f'{detail}; forced reset also failed: {type(e).__name__}'
    if result.returncode != 0:
        return f'{detail}; forced reset also failed: {_output(result)}'
    return f'{detail}; forced a recreate of the sdrplay-api container'


def _output(result):
    """What a failed compose call said, or its exit code if it said nothing."""
    return (result.stderr or result.stdout or '').strip() or f'exit {result.returncode}'


def _stop_blah2(retina_node_path):
    """Stop blah2 so nothing holds the RSPduo. Best effort; never raises.

    Must run before restart_sdrplay_service(): stopping the service while
    blah2 streams from the device segfaults it, and the device can then stay
    unavailable. See docs/features/sdr-mode.md#stop-blah2-first.
    """
    try:
        compose.run(['stop', 'blah2'],
                    cwd=retina_node_path, capture_output=True, timeout=60)
    except Exception:
        pass


def _stop_sdrconnect():
    """Stop the host's SDRconnect. A desktop node has none, nor systemctl to ask.

    See docs/features/desktop-mode.md#hidden-features.
    """
    if is_desktop():
        return
    subprocess.run(['systemctl', 'stop', 'sdrconnect.service'],
                   capture_output=True, timeout=30)


def _radar_up_args():
    """The `up` that recreates the radar; a desktop node names config-merger first.

    compose.run adds --no-deps there, so the merge the radar depends on runs only
    when named. See docs/features/desktop-mode.md#compose-calls.
    """
    merger = ['config-merger'] if is_desktop() else []
    return ['up', '-d', '--force-recreate', *merger,
            'blah2', 'blah2_api', 'blah2_web', 'blah2_host', 'retina-tracker']


def _settle(seconds, on_phase):
    """Sleep out the SDRplay settle window, reporting the remaining time.

    Chunked only so callers can show a countdown: a silent 30s looks like a
    hang and drove users to click Apply twice. See docs/features/sdr-mode.md#settle-window.
    """
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        on_phase('settling', int(remaining) + 1)
        time.sleep(min(1.0, remaining))


def run_config_merger_and_restart(retina_node_path: str, on_phase=None,
                                  lock_timeout=None) -> str | None:
    """Run config-merger then, in radar mode, restart services.

    Holds the stack-restart lock (see restart_lock.py) for the whole
    operation, settle window included, so the cron watchdog and every other
    caller queue behind it instead of interleaving `docker compose` runs
    against the same project.

    lock_timeout: how long to wait for that lock. Defaults to the short,
    request-shaped wait. ApplyService, the only caller, runs off-request and
    passes the long one.

    on_phase: optional callback(phase, detail) for progress reporting.
    Returns an error string on failure, None on success.
    Lets TimeoutExpired and FileNotFoundError propagate — callers handle them.
    """
    from app import DATA_DIR
    from restart_lock import DEFAULT_TIMEOUT_SECONDS, RestartBusy, restart_lock

    on_phase = on_phase or (lambda phase, detail=None: None)
    if lock_timeout is None:
        lock_timeout = DEFAULT_TIMEOUT_SECONDS

    on_phase('waiting_for_lock', None)
    try:
        with restart_lock(DATA_DIR, timeout=lock_timeout):
            return _run_config_merger_and_restart_locked(
                retina_node_path, on_phase)
    except RestartBusy as e:
        return str(e)


def _run_config_merger_and_restart_locked(retina_node_path, on_phase):
    """The body of run_config_merger_and_restart, with the lock held."""
    on_phase('merging', None)
    result = compose.run(
        ['run', '--rm', 'config-merger'],
        cwd=retina_node_path,
        capture_output=True, text=True, timeout=60
    )
    if result.returncode != 0:
        return f'config-merger failed: {result.stderr or result.stdout}'

    if get_current_mode() in ('spectrum', 'sdrconnect'):
        return None

    # Defensive: ensure retina-spectrum is stopped before bringing the radar stack up.
    # Non-fatal — retina-spectrum may already be stopped.
    on_phase('stopping_spectrum', None)
    try:
        compose.run(['stop', 'retina-spectrum'],
                    cwd=retina_node_path, capture_output=True, timeout=60)
        compose.run(['rm', '-sf', 'retina-spectrum'],
                    cwd=retina_node_path, capture_output=True, timeout=30)
    except Exception:
        pass

    # Stop blah2, then re-initialise the USB device before the recreate starts
    # it again, as the watchdog does. Both non-fatal; the restart reports its
    # own phases. See docs/features/sdr-mode.md#stop-blah2-first.
    on_phase('stopping_radar', None)
    _stop_blah2(retina_node_path)
    restart_sdrplay_service(on_phase)

    # See SDRPLAY_RESTART_SETTLE_SECONDS: skipping this wedges the device.
    _settle(SDRPLAY_RESTART_SETTLE_SECONDS, on_phase)

    on_phase('recreating', None)
    try:
        result = compose.run(
            ['up', '-d', '--force-recreate'],
            cwd=retina_node_path,
            capture_output=True, text=True, timeout=RECREATE_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired:
        # The CLI has just been SIGKILLed, quite possibly between renaming a
        # container and removing the old one. Repair before returning, or
        # every later apply fails on the name conflict it leaves behind.
        return _repair(retina_node_path, on_phase,
                       'Restarting the radar services timed out.')

    if result.returncode != 0:
        output = result.stderr or result.stdout
        if _is_name_conflict(output):
            return _repair(retina_node_path, on_phase,
                           'Restarting the radar services hit a container name conflict.')
        return f'restart failed: {output}'

    return None


def _is_name_conflict(output):
    """Compose failing because a half-recreated container still holds a name."""
    lowered = (output or '').lower()
    return 'already in use' in lowered or 'error when allocating new name' in lowered


def _repair(retina_node_path, on_phase, reason):
    """Clear half-recreated containers and restore the stack.

    Runs with the restart lock still held (every caller of this is inside
    _run_config_merger_and_restart_locked), which is what makes it safe to
    remove containers here.
    """
    from stack_reconcile import reconcile

    on_phase('repairing', None)
    removed, error = reconcile(retina_node_path)
    if error:
        return f'{reason} Automatic repair also failed: {error}'
    if removed:
        return (f'{reason} Cleaned up {len(removed)} half-created '
                f'container(s) and restarted. Check the radar is running.')
    return f'{reason} No half-created containers were left behind.'


@bp.route('/api/mode', methods=['GET'])
def get_mode():
    return jsonify({'mode': get_current_mode()})


@bp.route('/api/mode', methods=['POST'])
def set_mode():
    from app import RETINA_NODE_PATH, calibrator, config_mgr, device_state

    data = request.get_json(silent=True) or {}
    mode = data.get('mode')
    # Before anything is written or locked. See docs/features/desktop-mode.md#hidden-features.
    if mode == 'sdrconnect' and is_desktop():
        return jsonify({'error': 'SDRconnect is not available on a desktop node'}), 409
    if mode not in ('radar', 'spectrum', 'sdrconnect'):
        return jsonify({'success': False, 'error': 'Invalid mode'}), 400
    if mode == 'spectrum':
        global _spectrum_requested_at
        _spectrum_requested_at = time.monotonic()

    # Every branch stops or restarts blah2, which would pull the SDR from a
    # calibration run. is_running() is checked too because an ADS-B run can
    # outlive the lock file's staleness window. See docs/features/sdr-mode.md#switching-modes.
    if calibrator.is_running() or device_state.is_calibration_locked()[0]:
        return jsonify({'success': False,
                        'error': 'Auto-calibration is running. Cancel it before switching modes'}), 409

    # Same reasoning as /config/apply: a Mender install is replacing the very
    # containers and manifests every branch below manipulates, and
    # mender-update's own docker commands are outside the restart lock.
    in_progress, reason = device_state.is_any_update_in_progress()
    if in_progress:
        return jsonify({'success': False,
                        'error': f'{reason}. Switch modes once it finishes.'}), 409

    node_installed = config_mgr.is_retina_node_installed()
    current_mode = get_current_mode()

    try:
        if not node_installed:
            # Dev / pre-deployment: persist mode but skip docker/systemctl commands
            _write_mode(mode)
            return jsonify({'success': True, 'mode': mode})

        from app import DATA_DIR
        from restart_lock import RestartBusy, restart_lock
        try:
            with restart_lock(DATA_DIR):
                return _set_mode_locked(mode, current_mode, RETINA_NODE_PATH)
        except RestartBusy as e:
            return jsonify({'success': False, 'error': str(e)}), 409

    except subprocess.TimeoutExpired:
        return jsonify({'success': False, 'error': 'Command timed out'}), 500
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _set_mode_locked(mode, current_mode, retina_node_path):
    """The Docker/systemd half of set_mode, with the restart lock held.

    The lock must cover the whole transition, not just one command, because a
    config apply or the watchdog may be recreating the same containers.
    """
    if mode == 'spectrum':
        # Write mode first so the watchdog guard fires immediately and cannot
        # see blah2 stopped mid-transition and trigger a spurious stack restart.
        _write_mode(mode)

        if current_mode == 'sdrconnect':
            _stop_sdrconnect()
        else:
            result = compose.run(
                ['stop', 'blah2', 'blah2_api', 'blah2_web', 'blah2_host'],
                cwd=retina_node_path,
                capture_output=True, text=True, timeout=60
            )
            if result.returncode != 0:
                return jsonify({'success': False,
                                'error': f'Failed to stop blah2: {result.stderr or result.stdout}'}), 500

        result = compose.run(
            ['--profile', 'spectrum', 'up', '-d', 'retina-spectrum'],
            cwd=retina_node_path,
            capture_output=True, text=True, timeout=120
        )
        if result.returncode != 0:
            return jsonify({'success': False,
                            'error': f'Failed to start retina-spectrum: {result.stderr or result.stdout}'}), 500

    elif mode == 'sdrconnect':
        # Write mode first, same reasoning as the spectrum transition above.
        _write_mode(mode)

        if current_mode == 'spectrum':
            compose.run(['stop', 'retina-spectrum'],
                        cwd=retina_node_path, capture_output=True, timeout=60)
            compose.run(['rm', '-sf', 'retina-spectrum'],
                        cwd=retina_node_path, capture_output=True, timeout=30)
        else:
            result = compose.run(
                ['stop', 'blah2', 'blah2_api', 'blah2_web', 'blah2_host'],
                cwd=retina_node_path,
                capture_output=True, text=True, timeout=60
            )
            if result.returncode != 0:
                return jsonify({'success': False,
                                'error': f'Failed to stop blah2: {result.stderr or result.stdout}'}), 500

        # Force a clean sdrplay_apiService restart so the USB device is
        # properly re-initialised before SDRconnect claims it.  Non-fatal.
        restart_sdrplay_service()

        result = subprocess.run(['systemctl', 'start', 'sdrconnect.service'],
                                capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            return jsonify({'success': False,
                            'error': f'Failed to start sdrconnect.service: {result.stderr or result.stdout}'}), 500

    else:  # radar
        if current_mode == 'sdrconnect':
            _stop_sdrconnect()
        else:
            result = compose.run(
                ['stop', 'retina-spectrum'],
                cwd=retina_node_path,
                capture_output=True, text=True, timeout=60
            )
            if result.returncode != 0:
                return jsonify({'success': False,
                                'error': f'Failed to stop retina-spectrum: {result.stderr or result.stdout}'}), 500

            # Remove the stopped container so it cannot be auto-restarted and
            # so the SDR device is cleanly released before blah2 starts.
            compose.run(
                ['rm', '-sf', 'retina-spectrum'],
                cwd=retina_node_path,
                capture_output=True, text=True, timeout=30
            )

        # Force a clean sdrplay_apiService restart so the USB device is
        # properly re-initialised before blah2 claims it.  Non-fatal.
        # blah2 is stopped first: it is still running when radar is selected
        # while already in radar mode. See docs/features/sdr-mode.md#stop-blah2-first.
        _stop_blah2(retina_node_path)
        restart_sdrplay_service()

        result = compose.run(
            _radar_up_args(),
            cwd=retina_node_path,
            capture_output=True, text=True, timeout=120
        )
        if result.returncode != 0:
            return jsonify({'success': False,
                            'error': f'Failed to start blah2: {result.stderr or result.stdout}'}), 500

        _write_mode(mode)

    return jsonify({'success': True, 'mode': mode})


@bp.route('/api/spectrum/ready', methods=['GET'])
def spectrum_ready():
    """Probe retina-spectrum to see if it is serving yet.

    Returns {ready: true} as soon as the container responds on its port,
    regardless of HTTP status code.
    """
    import urllib.error
    import urllib.request

    from app import RETINA_SPECTRUM_URL
    try:
        urllib.request.urlopen(RETINA_SPECTRUM_URL, timeout=2)
        return jsonify({'ready': True})
    except urllib.error.HTTPError:
        return jsonify({'ready': True})  # server responded — it's up
    except Exception:
        return jsonify({'ready': False})


@bp.route('/api/sdrconnect/ready', methods=['GET'])
@host_only('SDRconnect')
def sdrconnect_ready():
    """Probe sdrconnect.service to see if it is up yet.

    SDRconnect has no HTTP port to probe, so this checks systemd unit state.
    """
    result = subprocess.run(['systemctl', 'is-active', 'sdrconnect.service'],
                            capture_output=True, timeout=5)
    return jsonify({'ready': result.returncode == 0})


def enforce_radar_mode(retina_node_path: str) -> None:
    """Stop retina-spectrum/sdrconnect and bring the radar stack up unconditionally.

    Called on wizard completion and, from a background thread, to recover a
    failed Mender install (see mender_routes), so it must take the restart lock.
    Never raises, including when the lock is busy: the holder is already
    restarting the stack. See docs/features/sdr-mode.md#returning-to-radar.
    """
    from app import DATA_DIR, app
    from restart_lock import RestartBusy, restart_lock

    try:
        with restart_lock(DATA_DIR):
            _enforce_radar_mode_locked(retina_node_path)
    except RestartBusy:
        # Nobody waits on the callers, so say so: the wizard's completion
        # otherwise answers success with no container restarted.
        app.logger.warning("Return to radar skipped: restart lock busy; the holder's "
                           "restart decides the mode")
    except Exception as e:
        app.logger.error(f"Return to radar failed: {e}")


def _enforce_radar_mode_locked(retina_node_path: str) -> None:
    """The body of enforce_radar_mode, with the lock held. Raises on a timeout."""
    from app import app

    compose.run(
        ['stop', 'retina-spectrum'],
        cwd=retina_node_path, capture_output=True, timeout=60
    )
    compose.run(
        ['rm', '-sf', 'retina-spectrum'],
        cwd=retina_node_path, capture_output=True, timeout=30
    )
    _stop_sdrconnect()
    # See docs/features/sdr-mode.md#stop-blah2-first.
    _stop_blah2(retina_node_path)
    restart_sdrplay_service()
    # `up` runs config-merger first: retina-node's compose makes blah2, blah2_api
    # and retina-tracker depend on it completing, so a failed merge leaves them
    # (and blah2_host, behind blah2) stopped.
    # See docs/features/sdr-mode.md#returning-to-radar.
    result = compose.run(
        _radar_up_args(),
        cwd=retina_node_path, capture_output=True, text=True, timeout=120
    )
    if result.returncode != 0:
        app.logger.error(f"Return to radar: docker compose up exited {result.returncode}. "
                         f"stderr: {(result.stderr or '').strip()}")


@bp.route('/api/mode/release-spectrum', methods=['POST'])
def release_spectrum():
    """Return to radar when the owner leaves the wizard's location step.

    Sent by navigator.sendBeacon on pagehide; nobody reads the 204, so every
    way it declines is logged. Acts only when the mode is still spectrum and
    no spectrum request arrived after it (a reload's new page asks again).
    See docs/features/sdr-mode.md#the-leave-beacon.
    """
    from app import DATA_DIR, RETINA_NODE_PATH, app, calibrator, config_mgr, device_state
    from restart_lock import RestartBusy, restart_lock

    sent_at = time.monotonic()
    if not config_mgr.is_retina_node_installed():
        return '', 204
    time.sleep(LEAVE_BEACON_GRACE_SECONDS)
    try:
        # The default wait, not the opportunistic one: the location step's own
        # switch into spectrum may still hold the lock when the owner leaves.
        with restart_lock(DATA_DIR):
            reason = _release_spectrum_refusal(sent_at, calibrator, device_state)
            if reason:
                app.logger.warning(f"Leave beacon: not returning to radar, {reason}")
                return '', 204
            try:
                _enforce_radar_mode_locked(RETINA_NODE_PATH)
            except Exception as e:
                app.logger.error(f"Leave beacon: return to radar failed: {e}")
            # Written even after a failure, so the watchdog (idle outside
            # radar mode) repairs what is left.
            _write_mode('radar')
    except RestartBusy:
        app.logger.warning("Leave beacon: restart lock still busy, node left in spectrum")
    return '', 204


def _release_spectrum_refusal(sent_at, calibrator, device_state):
    """Why the leave beacon must not act, or None. Called with the restart lock held."""
    if get_current_mode() != 'spectrum':
        return 'the node is not in spectrum mode'
    if _spectrum_requested_at is not None and _spectrum_requested_at > sent_at:
        return 'a newer request for spectrum arrived (the location step was reopened)'
    if calibrator.is_running() or device_state.is_calibration_locked()[0]:
        return 'auto-calibration is running'
    in_progress, reason = device_state.is_any_update_in_progress()
    if in_progress:
        return reason
    return None
