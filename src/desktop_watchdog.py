"""RSPduo watchdog for a desktop node: owl-os's blah2_rspduo_restart.bash, run inside the GUI container.

A thread in the GUI process, not a bash loop: it shares restart_lock and compose.run (overlay env,
protected services) with every GUI restart, and the one-process container needs no cron or supervisor.
Unlike a Pi, a desktop may have no RSPduo plugged in: blah2 then waits for one, so stale map data with no
vendor 1df7 device on USB restarts nothing. See docs/features/desktop-mode.md#rspduo-watchdog.
"""

import http.client
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime

import compose
import services
from compose import SDRPLAY_SERVICE, desktop_services
from device_state import CALIBRATE_LOCK_TIMEOUT
from node_platform import is_desktop
from restart_lock import RestartBusy, restart_lock

log = logging.getLogger(__name__)

# The values below mirror the Pi script's; keep them equal.
INTERVAL_SECONDS = 300
GRACE_PERIOD_SECONDS = 60
STALE_SECONDS = 60
# The recovery that reaches this count, and every one after it, also resets the RSPduo on USB.
USB_RESET_FROM_RECOVERY = 2
SDRPLAY_VENDOR = "1df7"
USB_DEVICES_DIR = "/sys/bus/usb/devices"
AUTHORIZE_PAUSE_SECONDS = 2
REAPPEAR_TIMEOUT_SECONDS = 10
# blah2 is stopped on purpose in these modes.
RADAR_OFF_MODES = ("spectrum", "sdrconnect")

# In memory, as the Pi keeps them in /run: a GUI restart clears them as a reboot does there.
_recoveries = 0
_last_blah2 = None  # (container id, RestartCount) seen by the previous check
_rspduo_missing = False  # a check logged that it is waiting for an RSPduo on USB

_start_lock = threading.Lock()
_started = False
_stop = threading.Event()


def start():
    """Start the check thread once per process, on a desktop node only. True if this call started it."""
    global _started
    if not is_desktop():
        return False
    with _start_lock:
        if _started:
            return False
        _started = True
    # The app configures no logging, so INFO would be dropped: these lines go to stdout, as the script echoes them.
    if not log.handlers:
        log.addHandler(logging.StreamHandler(sys.stdout))
        log.setLevel(logging.INFO)
        log.propagate = False
    threading.Thread(target=_run, name="rspduo-watchdog", daemon=True).start()
    log.info("RSPduo watchdog started (every %d s)", INTERVAL_SECONDS)
    return True


def _run():
    """Check every INTERVAL_SECONDS on a fixed cadence, as cron does; a failed check never ends the thread.

    A check that overruns skips the slots it missed, as cron's runs under flock -n do, instead of
    running them back to back."""
    next_check = time.monotonic() + INTERVAL_SECONDS
    while not _stop.wait(max(0.0, next_check - time.monotonic())):
        try:
            check_once()
        except Exception:
            log.exception("RSPduo watchdog check failed")
        missed = max(0, (time.monotonic() - next_check) // INTERVAL_SECONDS)
        next_check += INTERVAL_SECONDS * (missed + 1)


def check_once():
    """Check blah2's map data once, and restart the SDR API and the radar when it is stale."""
    global _recoveries, _last_blah2, _rspduo_missing
    data_dir = services.DATA_DIR
    # Earlier failures say nothing about the radar the owner returns to.
    if _read(data_dir, "mode.txt") in RADAR_OFF_MODES:
        _recoveries = 0
        return
    # Auto-Calibrate owns the SDR for its whole run, and a restart reverts the gains it applied.
    if _age(os.path.join(data_dir, "calibrate.lock")) < CALIBRATE_LOCK_TIMEOUT.total_seconds():
        return

    blah2 = _inspect_blah2()
    if blah2:
        container_id, restart_count, started_at = blah2
        crash_looping = False
        if _last_blah2:
            # A new container counts from 0: Docker's backoff can climb back to exactly the stored number.
            previous = _last_blah2[1] if _last_blah2[0] == container_id else 0
            if restart_count > previous:
                crash_looping = True
                log.warning("blah2 is crash-looping (RestartCount %d -> %d since last check), "
                            "bypassing grace period", previous, restart_count)
        _last_blah2 = (container_id, restart_count)
        # Give a freshly (re)started blah2 time to acquire the RSPduo.
        if not crash_looping and started_at is not None and time.time() - started_at < GRACE_PERIOD_SECONDS:
            return

    # The map starts {"timestamp":<13-digit ms>. No answer, or not a number, is stale.
    head = _fetch_map_head(services.BLAH2_API_URL.rstrip("/") + "/api/map")
    seconds = head[13:23]
    timestamp = int(seconds) if seconds.isdigit() else 0
    age = int(time.time()) - timestamp
    if head[:1] == b"{" and age <= STALE_SECONDS:
        if _recoveries:
            log.info("map data is fresh again after %d recovery attempt(s)", _recoveries)
        _recoveries = 0
        _rspduo_is_back()  # blah2 makes no data without one
        return

    problem = f"map data is stale (age {age}s)" if timestamp else "no map data"
    # blah2 waits for an RSPduo, so without one its data is stale by design and a restart cannot help.
    # Presence is enough here: a read-only /sys still lists the devices.
    if not _sdrplay_devices(_usb_dir()):
        _recoveries = 0
        if not _rspduo_missing:
            log.info("map data is stale but no RSPduo (vendor %s) is on USB, waiting for one", SDRPLAY_VENDOR)
            _rspduo_missing = True
        return
    _rspduo_is_back()
    # Not waited for: a restart in flight will likely fix this, and a skipped check is not a recovery.
    try:
        with restart_lock(data_dir, timeout=0):
            # A mode switch writes mode.txt under this lock, so it may have changed since the read above.
            if _read(data_dir, "mode.txt") in RADAR_OFF_MODES:
                _recoveries = 0
                return
            _recover(problem)
    except RestartBusy:
        log.warning("map data is stale but a stack restart is already in flight, skipping")


def _rspduo_is_back():
    """End a wait for the RSPduo, with one line."""
    global _rspduo_missing
    if _rspduo_missing:
        log.info("an RSPduo (vendor %s) is on USB again", SDRPLAY_VENDOR)
        _rspduo_missing = False


def _recover(problem):
    """One numbered recovery. The caller holds the restart lock."""
    global _recoveries
    names = desktop_services(services.RETINA_NODE_PATH)
    radar = [name for name in names or () if name != SDRPLAY_SERVICE]
    if not radar:
        log.error("%s, but the stack's services could not be listed, so nothing was restarted", problem)
        return
    _recoveries += 1
    recovery = _recoveries
    if recovery >= USB_RESET_FROM_RECOVERY:
        log.warning("%s, recovery %d in a row: restarting the stack and resetting the RSPduo on USB",
                    problem, recovery)
    else:
        log.warning("%s: restarting the stack", problem)

    # The per-service form of the Pi's `down`: the radar comes back in fresh containers.
    _compose(["rm", "-s", "-f", *radar], timeout=120)
    # SIGTERM, then SIGKILL after compose's stop timeout: the Pi's systemctl stop and pkill -9.
    _compose(["stop", SDRPLAY_SERVICE], timeout=60)
    if recovery >= USB_RESET_FROM_RECOVERY:
        reset_rspduo()
    _compose(["up", "-d", SDRPLAY_SERVICE], timeout=120)
    _compose(["up", "-d", *radar], timeout=300)
    log.info("restarted the stack (recovery %d)", recovery)


def _compose(args, timeout):
    """Run one recovery step. A failure is logged and the recovery carries on, as the script does."""
    try:
        result = compose.run(args, cwd=services.RETINA_NODE_PATH, capture_output=True, text=True,
                             timeout=timeout)
    except Exception as e:
        log.error("docker compose %s failed: %s", " ".join(args), e)
        return
    if result.returncode != 0:
        log.error("docker compose %s failed (rc %d): %s", " ".join(args), result.returncode,
                  (result.stderr or "").strip())


def reset_rspduo():
    """Toggle `authorized` and port-reset every SDRplay device on USB this process may write to."""
    usb_dir = _usb_dir()
    present = _sdrplay_devices(usb_dir)
    devices = []
    for dev in present:
        if _set_authorized(dev, "0"):
            log.warning("resetting SDRplay device %s:%s at USB %s",
                        SDRPLAY_VENDOR, _read(dev, "idProduct"), os.path.basename(dev))
            devices.append(dev)
    if not devices:
        # In the usual unprivileged GUI container /sys is read-only, so this is the expected path.
        if present:
            log.warning("RSPduo (vendor %s) is on USB but /sys is read-only here, skipping the USB reset",
                        SDRPLAY_VENDOR)
        else:  # unplugged since this check found it
            log.warning("no RSPduo (vendor %s) is on USB any more, skipping the USB reset", SDRPLAY_VENDOR)
        return

    time.sleep(AUTHORIZE_PAUSE_SECONDS)
    installed = shutil.which("usbreset") is not None
    for dev in devices:
        name = os.path.basename(dev)
        if not _set_authorized(dev, "1"):
            log.warning("could not reauthorise USB %s", name)
        if not installed:
            log.warning("usbreset is not installed, so USB %s got no port reset", name)
            continue
        try:
            port = f"{int(_read(dev, 'busnum')):03d}/{int(_read(dev, 'devnum')):03d}"
            result = subprocess.run(["usbreset", port], capture_output=True, text=True, timeout=15)
            if result.returncode != 0:
                log.warning("usbreset failed for USB %s: %s", name, (result.stderr or "").strip())
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            log.warning("usbreset failed for USB %s: %s", name, e)

    deadline = time.monotonic() + REAPPEAR_TIMEOUT_SECONDS
    while not _sdrplay_devices(usb_dir):
        if time.monotonic() >= deadline:
            log.warning("the SDRplay device did not come back after the USB reset")
            return
        time.sleep(1)


def _usb_dir():
    return os.environ.get("RSPDUO_WATCHDOG_USB_DIR", USB_DEVICES_DIR)


def _sdrplay_devices(usb_dir):
    """Device directories under `usb_dir` with idVendor 1df7 and an `authorized` file."""
    try:
        names = sorted(os.listdir(usb_dir))
    except OSError:
        return []
    paths = (os.path.join(usb_dir, name) for name in names)
    return [p for p in paths
            if _read(p, "idVendor") == SDRPLAY_VENDOR and os.path.isfile(os.path.join(p, "authorized"))]


def _set_authorized(dev, value):
    """Write `value` to the device's `authorized` file. False if it is not writable or the write fails."""
    path = os.path.join(dev, "authorized")
    if not os.access(path, os.W_OK):
        return False
    try:
        with open(path, "w") as f:
            f.write(value)
    except OSError as e:
        log.warning("could not write %s to %s: %s", value, path, e)
        return False
    return True


def _inspect_blah2():
    """(container id, RestartCount, StartedAt epoch or None) of blah2, or None if docker cannot say."""
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.Id}} {{.RestartCount}} {{.State.StartedAt}}", "blah2"],
            capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            return None
        container_id, restart_count, started_at = result.stdout.split()
        restart_count = int(restart_count)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    try:
        started = datetime.fromisoformat(started_at).timestamp()
    except ValueError:
        started = None
    return container_id, restart_count, started


def _fetch_map_head(url):
    """The first 23 bytes of blah2's map, or b"" when it does not answer."""
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.read(23)
    except (OSError, ValueError, http.client.HTTPException):
        return b""


def _read(directory, name):
    """A small file's stripped text, or "" if it cannot be read."""
    try:
        with open(os.path.join(directory, name), encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _age(path):
    """Seconds since `path` was modified; infinite if it does not exist."""
    try:
        return time.time() - os.path.getmtime(path)
    except OSError:
        return float("inf")
