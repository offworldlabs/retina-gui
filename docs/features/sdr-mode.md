# SDR mode and stack restarts

On a desktop node there is no SDRconnect mode and the SDR API is the `sdrplay-api` container; see [desktop-mode.md](desktop-mode.md).

The node's single SDRplay RSPduo can be owned by one of three consumers at a time: the blah2 radar stack (`radar`), the retina-spectrum container (`spectrum`), or the SDRconnect systemd service (`sdrconnect`). `routes/sdr.py` switches between them, persists the choice, and also owns the shared "merge config and restart the radar stack" path used by config apply, tower selection and Auto-Calibrate. Every transition except the one into spectrum mode restarts `sdrplay_apiService` before handing the device over, and that restart needs more than a plain `systemctl restart`.

## Where it lives

| File | Role |
| --- | --- |
| [routes/sdr.py](../../src/routes/sdr.py) | Mode routes, `restart_sdrplay_service`, `run_config_merger_and_restart`, `enforce_radar_mode` |
| [restart_lock.py](../../src/restart_lock.py) | Cross-process lock every `docker compose` caller must hold |
| [stack_reconcile.py](../../src/stack_reconcile.py) | Repairs half-recreated containers after a failed recreate |
| [apply_service.py](../../src/apply_service.py) | Background config apply, calls `run_config_merger_and_restart` with the long lock timeout |
| [routes/mender_routes.py](../../src/routes/mender_routes.py) | Calls `enforce_radar_mode` to recover a failed install |

## Persisted mode

The mode lives in `mode.txt` in the data dir. `get_current_mode` returns `radar` if the file holds anything else. If the file cannot be read (a dev machine with no `/data`, or before a mode has ever been written) it returns an in-memory cache, which defaults to `radar`. `_write_mode` updates the cache first, so dev machines still behave consistently.

The blah2-arm watchdog reads this file: it leaves blah2 alone when the mode is not `radar`.

## Switching modes

`POST /api/mode` with `{"mode": "radar" | "spectrum" | "sdrconnect"}`.

It refuses with 409 when:

- Auto-Calibrate is running. Every transition stops or restarts blah2, which would take the SDR away from a calibration run. `calibrator.is_running()` is checked as well as the lock file, because an ADS-B calibration run has no time limit and can outlive the lock file's 20-minute staleness window.
- A Mender install is in progress. It replaces the very containers and manifests the transition manipulates, and `mender-update`'s docker commands are outside the restart lock. See [ota-updates.md](ota-updates.md).
- The restart lock is busy past its default timeout.

If retina-node is not installed (dev or pre-deployment), it just persists the mode and runs nothing.

Otherwise `_set_mode_locked` runs the transition with the restart lock held for the whole transition, not just one command, because every branch stops or starts containers that a config apply or the watchdog might be recreating at the same moment.

| Target | Order of operations |
| --- | --- |
| `spectrum` | Write mode first. Stop `sdrconnect.service` or the blah2 containers. Start `retina-spectrum` (compose profile `spectrum`). |
| `sdrconnect` | Write mode first. Stop and remove `retina-spectrum`, or stop the blah2 containers. `restart_sdrplay_service`. Start `sdrconnect.service`. |
| `radar` | Stop `sdrconnect.service`, or stop and remove `retina-spectrum`. Stop blah2 ([why](#stop-blah2-first)). `restart_sdrplay_service`. Force-recreate blah2, blah2_api, blah2_web, blah2_host and retina-tracker. Write mode last. |

Leaving radar, the mode is written first so the watchdog's guard applies immediately and it cannot see blah2 stopped mid-transition and trigger a spurious stack restart. Returning to radar, the mode is written only once the stack is up.

`retina-spectrum` is removed, not just stopped, so it cannot be auto-restarted and so the SDR is cleanly released before the next owner claims it.

### Readiness probes

On a desktop node `POST /api/mode` with `sdrconnect` answers 409 and `/api/sdrconnect/ready` is 404. See [desktop-mode.md](desktop-mode.md#hidden-features).

| Route | Ready when |
| --- | --- |
| `GET /api/spectrum/ready` | retina-spectrum answers on its URL with any HTTP response, including an error status |
| `GET /api/sdrconnect/ready` | `systemctl is-active sdrconnect.service` succeeds (SDRconnect has no HTTP port to probe) |

### Returning to radar

- `enforce_radar_mode` stops spectrum, SDRconnect and blah2, restarts the SDRplay service and force-recreates the radar containers. It is called on wizard completion, so the node is always left in radar mode whatever happened during the wizard, and by the Mender install path to recover a failed install from a background thread, where nothing else coordinates it with a concurrent apply. It takes the restart lock and never raises, including when it fails to get the lock: whoever holds the lock is already restarting the stack. Because nobody waits on its callers, it logs each way it can fall short: a busy lock, an exception such as a timed-out `docker` command, and a non-zero exit from the final `up`.
- That `up` also merges the config. retina-node's compose makes blah2, blah2-api and retina-tracker (and tar1090, which this `up` does not recreate) depend on `config-merger` with `condition: service_completed_successfully`, so `up` runs the merger first and picks up whatever `user.yml` holds at that moment. Nothing that returns to radar needs a separate merge. The flip side: when the merger fails, blah2, blah2-api, retina-tracker and blah2-host (which waits for blah2) do not start at all, and the `up` exit code is the only sign of it.
- `POST /api/mode/release-spectrum`, the wizard's leave beacon, does the same return when the owner leaves the location step. See [The leave beacon](#the-leave-beacon).

### The leave beacon

The wizard's location step switches the node into spectrum for its RF scan and switches back when the owner moves on. When the owner leaves the page instead (closes the tab, reloads, navigates away), the page sends `navigator.sendBeacon` to `POST /api/mode/release-spectrum` from `pagehide` (see [setup-wizard.md](setup-wizard.md#leaving-the-page)). Nobody reads its 204, so every way it declines or fails is logged.

It does the whole return to radar (`_enforce_radar_mode_locked`, the radar switch's steps) and then writes `radar`. It used to stop and remove retina-spectrum, write `radar`, and leave the radar containers stopped: blah2 was still down from the switch into spectrum, and the node stayed off the air until the watchdog's next run.

In order, it:

1. Waits `LEAVE_BEACON_GRACE_SECONDS` (5 s) without the lock. A reload sends the beacon and then, about a second later, the new page asks for spectrum again. The wait lets that request arrive first, so a reload does not tear the scan down and start it again.
2. Takes the restart lock with the default 90 s wait, not the opportunistic 10 s. The location step's own switch into spectrum (2.4 s on a test node), an apply (about a minute) or the watchdog can hold the lock when the owner leaves, and a beacon that gives up leaves the node in spectrum with nobody there and the watchdog idle. If the lock is still busy after 90 s it logs and leaves the mode alone.
3. With the lock held, declines (and logs why) when:
   - the mode is not `spectrum`: demo mode never left radar, or the step already switched back;
   - a `POST /api/mode` for spectrum arrived after the beacon (`_spectrum_requested_at`, set by `set_mode`): the location step is open again, in a reloaded page or another tab;
   - auto-calibration is running, or an update is in progress: the same refusals as `set_mode`, because the return stops blah2 and restarts sdrplay.
4. Runs the return. A step that raises (a `docker compose` timeout) is logged, and `radar` is still written afterwards, so the watchdog (which leaves blah2 alone outside radar mode) repairs what is left rather than the node sitting in spectrum with blah2 stopped.

Sent half a second into the location step's switch, the beacon waits the switch out and then returns to radar, because that spectrum request arrived before it.

A reload whose new page takes more than 5 s to ask for spectrum (a very slow page load) still gets the full return to radar and then a switch back into spectrum. The result is correct, only slower.

One window is left open. An owner who closes the tab within moments of entering the step can send the beacon before the step's own spectrum request reaches the server (they travel on separate connections). The beacon then sees a newer spectrum request, declines, and the node stays in spectrum until the wizard is finished, the GUI restarts or the node reboots.

## Restarting sdrplay_apiService

`restart_sdrplay_service` restarts `sdrplay.service` so the USB device is re-initialised before blah2 or SDRconnect claims it. Every caller first makes sure nothing holds the device, as the watchdog does by stopping the stack.

On a desktop node it restarts the `sdrplay-api` container instead (`docker compose restart sdrplay-api`, then `up -d --force-recreate sdrplay-api` if that fails), with no `systemctl` and no `pkill`. The sections below describe the Pi. See [desktop-mode.md](desktop-mode.md#sdr-api-restart).

### Stop blah2 first

Stopping `sdrplay_apiService` while blah2 is streaming from the RSPduo makes the service segfault on the way down (`status=11/SEGV` in `journalctl -u sdrplay`). systemd restarts it within a second, and usually the new service works. Sometimes it never hands the device out: every API client hangs before device enumeration, blah2 stops after `Setting up device RspDuo`, and the radar is down until the watchdog's next run. The apply cannot tell, and reports `done`.

Measured on a test node with an apply-shaped sequence (restart, 30 s settle, recreate): with blah2 streaming for a couple of minutes the service segfaulted in 4 of 4 rounds; with blah2 stopped first, 0 of 4. None of those rounds left the device unavailable, but in the field the segfault was followed by an outage after applies on 2026-08-25 (two of three) and 2026-10-07 (6.5 minutes).

So every path that calls `restart_sdrplay_service` stops blah2 first, through `_stop_blah2` (`docker compose stop blah2`):

- the config apply restart path, as its own `stopping_radar` phase
- switching to radar, including selecting radar while already in radar mode, when blah2 is running
- `enforce_radar_mode`.

Switching to SDRconnect already stops the blah2 containers before its restart, and switching to spectrum does not restart the service. `_stop_blah2` is best effort and never raises: if the stop fails, the restart goes ahead as before. It costs no radar time, because restarting the service stops blah2's data anyway. blah2 releases the device on SIGTERM; a wedged blah2 is killed by Docker after its 10 s stop timeout.

### Why a plain restart is not enough

`systemctl restart sdrplay.service` is not reliable on the failure that matters most. When the SDRplay device has wedged (the state Auto-Calibrate exists to recover from), the unit hangs in `deactivating (stop-sigterm)` because `sdrplay_apiService` ignores SIGTERM, and the restart never returns.

This used to be a bare `subprocess.run(..., timeout=30)`. On a real node with a wedged RSPduo (blah2 crash-looping on `MaxDevs=1023 NumDevs=0 / Error: No devices found`), the timeout fired, `TimeoutExpired` propagated out of `run_config_merger_and_restart` and reached `ApplyService` as "Command timed out", and the container recreate never ran. The one path that can recover the device aborted half-way, and Auto-Calibrate's preflight reported that it could not restart the radio.

### The forced reset

If the restart times out or returns non-zero, the function falls back to the sequence that worked by hand on that node:

1. `pkill -9 -f '[s]drplay_apiService'`. Killing the process is what releases the stuck systemd job.
2. Sleep 3 s so systemd can reap the process before the unit is actionable again.
3. `systemctl reset-failed sdrplay.service`.
4. `systemctl start sdrplay.service`. Often a no-op, since the restart queued earlier usually completes on its own once the process dies.

The device stays enumerated on USB throughout, so no USB unbind/rebind is needed: only the API service is stuck.

Two details of the `pkill` call matter:

- It uses `-f` (full command line), not `-x`. The kernel truncates a process's `comm` to 15 characters, so the 18-character name never matches an `-x` pattern. That bug is why blah2-arm's own `sdrplay-restart.sh` is a silent no-op, while `script/blah2_rspduo_restart.bash` works.
- The pattern is bracketed so it cannot match a shell command line that merely contains it. Running the unbracketed form over ssh matches the invoking shell and kills the session.

### Contract

- Never raises. Every caller treats the restart as best-effort, and a node without `sdrplay.service` (a dev machine) must be a no-op.
- Returns `None` normally, or a short description of what it had to do (for example that it forced a reset, or that the forced reset also failed).
- Reports the phases `restarting_sdr` and, if it has to force a reset, `resetting_sdr` through the optional `on_phase` callback.

## Config apply restart path

`run_config_merger_and_restart` is shared by config apply (through `ApplyService`), tower selection and calibrate apply. It holds the restart lock for the whole operation, settle window included, so the watchdog and every other caller queue behind it instead of interleaving `docker compose` runs against the same project.

`lock_timeout` defaults to the short, request-shaped wait, because `/towers/select` and `/calibrate/apply` still call this inline on a Flask request thread and must not hang a browser for minutes. `ApplyService` runs off-request and passes the long timeout.

Phases reported through `on_phase(phase, detail)`:

| Phase | Step |
| --- | --- |
| `waiting_for_lock` | Waiting for the restart lock |
| `merging` | `docker compose run --rm config-merger`. Stops here in spectrum or SDRconnect mode |
| `stopping_spectrum` | Defensive stop and remove of retina-spectrum, non-fatal |
| `stopping_radar` | Stop blah2 so nothing holds the device ([Stop blah2 first](#stop-blah2-first)), non-fatal |
| `restarting_sdr`, `resetting_sdr` | `restart_sdrplay_service` |
| `settling` | Settle window, `detail` is the seconds remaining |
| `recreating` | `docker compose up -d --force-recreate` |
| `repairing` | Only after a failed recreate |

It returns an error string or `None`. `TimeoutExpired` and `FileNotFoundError` from the config-merger step propagate to the caller.

### Settle window

`SDRPLAY_RESTART_SETTLE_SECONDS` (30 s) separates the SDRplay service restart from the container recreate. The two used to run back to back with no settle time, and that race was found on a real node to be a repeated cause of the SDRplay device wedging outright (not just a bad gain candidate). The window gives the service time to finish reinitialising the USB device before blah2 claims it again.

`_settle` sleeps in 1 s chunks only so callers can show a countdown. The window is about two thirds of a whole apply's wall time, and a progress display that sits silent through it looks like a hang. That is what led users to click Apply a second time and collide two `docker compose` runs in the first place.

### Recreate timeout and repair

`RECREATE_TIMEOUT_SECONDS` is 300 s. The recreate measured 13.5 s on a loaded 4-core Pi (load average 4.3), so this is about 20x headroom. The earlier 120 s was also generous: what actually blew it was two compose runs contending, which the restart lock now prevents. The remaining reasons to exceed the budget are a genuinely stuck device or daemon, where killing the CLI mid-recreate does real damage, so it is worth waiting longer before doing so.

When the recreate times out, the compose CLI has just been killed, possibly between renaming a container and removing the old one. When it fails with a name conflict ("already in use" or "error when allocating new name"), a half-recreated container still holds the name. In both cases `_repair` runs `stack_reconcile.reconcile` before returning, otherwise every later apply fails on the same conflict. It runs with the restart lock still held, which is what makes removing containers there safe. The returned message says whether containers were cleaned up or the repair failed.
