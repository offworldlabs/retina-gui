import subprocess
import threading
import time

from flask import Blueprint, jsonify, request

from node_platform import host_only, is_desktop

bp = Blueprint('mender', __name__, url_prefix='/mender')


@bp.route("/check")
def check():
    """Check for available retina-node updates and install status."""
    from app import DEV_MODE, device_state, mender
    from mender import DEV_VERSIONS, get_all_stable_versions_from_github

    if is_desktop():
        # Reported, never offered: the RETINA Node app installs and updates the
        # stack. See docs/features/desktop-mode.md#setup-wizard.
        _, current = mender.get_versions()
        return jsonify({"current_version": current, "managed_by_app": True})

    if DEV_MODE:
        in_progress, reason = device_state.is_any_update_in_progress()
        if in_progress:
            locked, lock_info = device_state.is_install_locked()
            return jsonify({
                "installing": True,
                "stage": "pulling",
                "version": lock_info["version"] if lock_info else "retina-node",
                "reason": reason,
            })
        current = mender.dev_get_node_version()
        if current and device_state.has_completed_setup_wizard():
            # Installed and wizard completed once: updates are the server's job.
            return jsonify({"installing": False, "current_version": current})
        return jsonify({
            "installing": False,
            "latest_version": DEV_VERSIONS[0],
            "current_version": current,
        })

    _, current = mender.get_versions()

    in_progress, reason = device_state.is_any_update_in_progress()
    if in_progress:
        locked, lock_info = device_state.is_install_locked()
        mender_status = device_state._get_mender_update_status()
        if mender_status:
            stage = mender_status.get("state")
        elif lock_info:
            stage = lock_info.get("stage", "downloading")
        else:
            stage = "downloading"
        return jsonify({
            "installing": True,
            "stage": stage,
            "version": lock_info["version"] if lock_info else "system update",
            "started_at": lock_info["started_at"] if lock_info else None,
            "reason": reason,
        })

    if current and device_state.has_completed_setup_wizard():
        # Installed and wizard completed once: updates are the server's job.
        # See docs/features/ota-updates.md#mendercheck-responses.
        return jsonify({"installing": False, "current_version": current})

    # Nothing installed yet, or first wizard run on a node that shipped with
    # retina-node: offer the latest version.
    all_versions, error = get_all_stable_versions_from_github()
    if error:
        return jsonify({"error": error})

    latest_meta = all_versions[0] if all_versions else None
    latest = latest_meta["version"] if latest_meta else None
    latest_size_bytes = latest_meta["size_bytes"] if latest_meta else None

    return jsonify({
        "installing": False,
        "latest_version": latest,
        "latest_size_bytes": latest_size_bytes,
        "current_version": current,
    })


@bp.route("/install", methods=["POST"])
def install():
    """Install a retina-node artifact from Mender.

    Accepts an optional 'version' in the JSON body (e.g. {"version": "v0.3.11"}).
    Defaults to the latest stable release if omitted. Refused on a desktop
    node, before anything is read or written.
    """
    from app import DEV_MODE, app, calibrator, device_state, mender
    from mender import APP_MANAGED_UPDATES, DEV_VERSIONS, get_latest_stable_from_github

    if is_desktop():
        return jsonify({"error": APP_MANAGED_UPDATES}), 409

    body = request.get_json() or {}
    requested_version = body.get("version")

    # Checked directly, not only via can_start_install()'s lock file: an
    # ADS-B run has no time limit and can outlive the lock's staleness window.
    if calibrator.is_running():
        return jsonify({"success": False,
                        "error": "Auto-calibration is running. Cancel it before installing an update"}), 409

    if DEV_MODE:
        version_tag = requested_version or DEV_VERSIONS[0]
        can_install, reason = device_state.can_start_install()
        if not can_install:
            return jsonify({"success": False, "error": reason}), 409
        release_name = f"retina-node-{version_tag}"
        if not device_state.acquire_install_lock(release_name):
            return jsonify({"success": False, "error": "Install already in progress"}), 409

        def _dev_install():
            time.sleep(8)
            mender.dev_set_node_version(version_tag)
            device_state.release_install_lock()

        threading.Thread(target=_dev_install, daemon=True).start()
        return jsonify({"success": True, "version": release_name})

    success, error = device_state.ensure_cloud_services_enabled(mender.get_jwt)
    if not success:
        return jsonify({"success": False, "error": error})

    from mender import get_retina_node_version_from_docker
    already_installed = get_retina_node_version_from_docker() is not None

    can_install, reason = device_state.can_start_install()
    if not can_install:
        return jsonify({"success": False, "error": reason}), 409

    if requested_version:
        version_tag = requested_version
    else:
        version_tag, error = get_latest_stable_from_github()
        if error:
            return jsonify({"success": False, "error": f"Failed to get version: {error}"})

    release_name = f"retina-node-{version_tag}"
    if not device_state.acquire_install_lock(release_name):
        return jsonify({"success": False, "error": "Install already in progress"}), 409

    artifacts, error = mender.list_artifacts(release_name=release_name)
    if error:
        device_state.release_install_lock()
        return jsonify({"success": False, "error": error})

    if not artifacts:
        device_state.release_install_lock()
        return jsonify({"success": False, "error": f"No artifact found for {release_name}"})

    artifact = artifacts[0]
    url, error = mender.get_download_url(artifact["id"])
    if error:
        device_state.release_install_lock()
        return jsonify({"success": False, "error": error})

    def _run_install(download_url):
        from app import RETINA_NODE_PATH
        from mender import get_retina_node_version_from_docker
        from routes.sdr import _write_mode, enforce_radar_mode

        def _recover():
            # Backstop to the Update Module's own rollback: bring the previous
            # stack back up. enforce_radar_mode is idempotent and takes the
            # restart lock. See docs/features/ota-updates.md#recovery-after-a-failed-install.
            if already_installed:
                enforce_radar_mode(RETINA_NODE_PATH)
            _write_mode('radar')

        # Do not stop the stack here: owl-os's forked Update Module does the
        # swap under the restart lock. Relies on retina-gui shipping inside
        # owl-os. See docs/features/ota-updates.md#the-update-module-owns-the-stack-swap.
        try:
            try:
                subprocess.run(
                    ["mender-update", "rollback"],
                    capture_output=True, timeout=30
                )
            except Exception:
                pass
            success, error = mender.install_from_url(download_url)
            if not success:
                app.logger.error(f"Background install failed: {error}")
                _recover()
            else:
                device_state.update_install_stage("starting")
                deadline = time.time() + 120
                while time.time() < deadline:
                    if get_retina_node_version_from_docker():
                        _write_mode('radar')
                        break
                    time.sleep(3)
                else:
                    app.logger.warning("Containers did not come up within 2 minutes after install")
                    _recover()
        except Exception as e:
            app.logger.error(f"Background install crashed: {e}")
            _recover()
        finally:
            device_state.release_install_lock()

    threading.Thread(target=_run_install, args=(url,), daemon=True).start()
    return jsonify({"success": True, "version": release_name})


@bp.route("/cloud-services", methods=["GET"])
@host_only("Mender cloud services")
def cloud_services_status():
    """Check if Mender cloud services are enabled."""
    from app import device_state
    return jsonify(device_state.get_cloud_services_status())


@bp.route("/cloud-services", methods=["POST"])
@host_only("Mender cloud services")
def cloud_services_toggle():
    """Enable or disable Mender cloud services."""
    from app import device_state

    data = request.get_json()
    if not data or "enabled" not in data:
        return jsonify({"success": False, "error": "Missing 'enabled' field"}), 400

    success, error = device_state.set_cloud_services(data["enabled"])
    if not success:
        return jsonify({"success": False, "error": error}), 409

    return jsonify({"success": True})


@bp.route("/check-os")
@host_only("OS updates")
def check_os():
    """Check for owl-os updates and install status."""
    from app import DEV_MODE, device_state, mender
    from mender import get_latest_owl_os_from_github, parse_os_version

    if DEV_MODE:
        return jsonify({
            "installing": False,
            "current_version": "2.4.1-dev",
            "update_available": False,
        })

    owl_os_current, _ = mender.get_versions()

    in_progress, reason = device_state.is_any_update_in_progress()
    if in_progress:
        locked, lock_info = device_state.is_install_locked()
        mender_status = device_state._get_mender_update_status()
        if mender_status:
            stage = mender_status.get("state")
        elif lock_info:
            stage = lock_info.get("stage", "downloading")
        else:
            stage = "downloading"
        return jsonify({
            "installing": True,
            "stage": stage,
            "version": lock_info["version"] if lock_info else "system update",
            "started_at": lock_info["started_at"] if lock_info else None,
            "reason": reason,
        })

    latest, error = get_latest_owl_os_from_github()
    if error:
        return jsonify({"error": error})

    update_available = False
    if latest:
        latest_tuple = parse_os_version(latest)
        current_tuple = parse_os_version(owl_os_current) if owl_os_current else None
        if not current_tuple or (latest_tuple and latest_tuple > current_tuple):
            update_available = True

    return jsonify({
        "installing": False,
        "latest_version": latest,
        "current_version": owl_os_current,
        "update_available": update_available,
    })
