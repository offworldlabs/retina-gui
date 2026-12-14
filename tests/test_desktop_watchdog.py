"""The desktop RSPduo watchdog: one check at a time, with docker recorded and blah2's map answer replaced.
See docs/features/desktop-mode.md#rspduo-watchdog."""
import io
import logging
import subprocess
import threading
import time
import urllib.request
from unittest.mock import patch

import pytest

import desktop_watchdog
import services
from restart_lock import is_locked

COMPOSE = ['docker', 'compose', '-p', 'retina-node']
RECOVERY = [
    COMPOSE + ['rm', '-s', '-f', 'config-merger', 'blah2', 'retina-tracker'],
    COMPOSE + ['stop', 'sdrplay-api'],
    COMPOSE + ['up', '--no-deps', '-d', 'sdrplay-api'],
    COMPOSE + ['up', '--no-deps', '-d', 'config-merger', 'blah2', 'retina-tracker'],
]


@pytest.fixture
def docker_calls(tmp_path, monkeypatch):
    """A desktop node with an RSPduo on USB; yields every subprocess argv with whether the restart lock was held."""
    env_file = tmp_path / 'desktop.env'
    env_file.write_text(f'DATA_DIR={tmp_path}/retina-node\n')
    monkeypatch.setenv('RETINA_PLATFORM', 'desktop')
    monkeypatch.setenv('RETINA_DESKTOP_ENV', str(env_file))
    monkeypatch.setattr(services, 'DATA_DIR', str(tmp_path / 'retina-gui'))
    monkeypatch.setattr(services, 'RETINA_NODE_PATH', str(tmp_path / 'manifests'))
    monkeypatch.setattr(desktop_watchdog, '_recoveries', 0)
    monkeypatch.setattr(desktop_watchdog, '_last_blah2', None)
    monkeypatch.setattr(desktop_watchdog, '_rspduo_missing', False, raising=False)
    device = tmp_path / 'usb' / '1-1'
    device.mkdir(parents=True)
    for name, value in {'idVendor': '1df7', 'idProduct': '3020', 'authorized': '1'}.items():
        (device / name).write_text(f'{value}\n')
    monkeypatch.setenv('RSPDUO_WATCHDOG_USB_DIR', str(tmp_path / 'usb'))
    calls = []

    def record(argv, **kwargs):
        calls.append((argv, is_locked(services.DATA_DIR)))
        stdout = ''
        if argv[:2] == ['docker', 'inspect']:
            stdout = '0123456789abcdef' * 4 + ' 0 2026-01-01T00:00:00.123456789Z\n'
        elif argv[4:] == ['config', '--services']:
            stdout = 'node-identity\nconfig-merger\nsdrplay-api\nblah2\nretina-tracker\nmender-auth\nretina-gui\n'
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    with patch('subprocess.run', side_effect=record):
        yield calls


def serve_map(monkeypatch, age_seconds):
    body = f'{{"timestamp":{(int(time.time()) - age_seconds) * 1000},"detections":[]}}'.encode()
    monkeypatch.setattr(urllib.request, 'urlopen', lambda url, timeout: io.BytesIO(body))


def compose_calls(calls):
    return [argv for argv, _ in calls if argv[:2] == ['docker', 'compose'] and argv[4:] != ['config', '--services']]


def test_stale_map_data_restarts_the_sdr_api_and_radar_but_never_the_gui(docker_calls, monkeypatch):
    serve_map(monkeypatch, age_seconds=600)
    desktop_watchdog.check_once()

    assert compose_calls(docker_calls) == RECOVERY
    assert all(locked for argv, locked in docker_calls if argv[:2] == ['docker', 'compose'])
    assert not [argv for argv, _ in docker_calls if {'retina-gui', 'mender-auth', 'node-identity'} & set(argv)]


def test_fresh_map_data_does_nothing(docker_calls, monkeypatch):
    serve_map(monkeypatch, age_seconds=5)
    desktop_watchdog.check_once()
    assert not [argv for argv, _ in docker_calls if argv[:2] == ['docker', 'compose']]

    monkeypatch.delenv('RETINA_PLATFORM')
    assert desktop_watchdog.start() is False
    assert 'rspduo-watchdog' not in [t.name for t in threading.enumerate()]


def test_a_read_only_rspduo_is_not_reset(docker_calls, monkeypatch, tmp_path, caplog):
    device = tmp_path / 'usb' / '1-1'
    (device / 'authorized').chmod(0o444)
    serve_map(monkeypatch, age_seconds=600)
    caplog.set_level(logging.INFO, logger='desktop_watchdog')

    desktop_watchdog.check_once()
    desktop_watchdog.check_once()

    assert (device / 'authorized').read_text() == '1\n'
    # The skip is the reset's only line: a read-only file is not even tried.
    assert caplog.messages[-3].endswith(', recovery 2 in a row: restarting the stack and resetting the RSPduo on USB')
    skip = 'RSPduo (vendor 1df7) is on USB but /sys is read-only here, skipping the USB reset'
    assert caplog.messages[-2:] == [skip, 'restarted the stack (recovery 2)']
    assert compose_calls(docker_calls) == RECOVERY * 2


def test_no_rspduo_on_usb_restarts_nothing(docker_calls, monkeypatch, tmp_path, caplog):
    (tmp_path / 'usb' / '1-1' / 'idVendor').write_text('1d6b\n')
    serve_map(monkeypatch, age_seconds=600)
    caplog.set_level(logging.INFO, logger='desktop_watchdog')

    desktop_watchdog.check_once()
    desktop_watchdog.check_once()

    assert compose_calls(docker_calls) == []
    assert desktop_watchdog._recoveries == 0
    assert caplog.messages == ['map data is stale but no RSPduo (vendor 1df7) is on USB, waiting for one']


def test_checks_missed_during_a_long_recovery_are_skipped(monkeypatch):
    starts = []

    def check():
        starts.append(time.monotonic())
        time.sleep(0.7 if len(starts) == 1 else 0)
        if len(starts) == 3:
            desktop_watchdog._stop.set()

    monkeypatch.setattr(desktop_watchdog, '_stop', threading.Event())
    monkeypatch.setattr(desktop_watchdog, 'INTERVAL_SECONDS', 0.2)
    monkeypatch.setattr(desktop_watchdog, 'check_once', check)
    loop = threading.Thread(target=desktop_watchdog._run, daemon=True)
    loop.start()
    loop.join(timeout=5)

    # Slots every 0.2 s: the three the first check overran are skipped, not run back to back once it ends.
    assert len(starts) == 3
    assert min(b - a for a, b in zip(starts, starts[1:])) > 0.1
