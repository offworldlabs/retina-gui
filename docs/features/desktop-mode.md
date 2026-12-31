# Desktop mode

On a Pi, retina-gui runs on the host as a systemd unit and drives the retina-node compose
project from outside it. On a desktop node (Linux, macOS or Windows with Docker) the GUI is a
container inside that project, started by the RETINA Node desktop app from the retina-node
`docker-compose.desktop.yml`. The same code serves both. Desktop mode changes what the GUI may
run, what it hides, how it restarts the SDR API, and how the wizard treats updates. A Pi node
behaves as before. A desktop node also has no identity of its own, so its owner
[links it to an account](#linking-to-an-account).

## Where it lives

| File | Role |
| --- | --- |
| [src/node_platform.py](../../src/node_platform.py) | `is_desktop` (the switch) and `host_only` (a decorator that makes a route a 404 on desktop) |
| [src/compose.py](../../src/compose.py) | `run` and `desktop_services`: the only place a `docker compose -p retina-node` command line is built. `PROTECTED_SERVICES`. |
| [src/desktop_watchdog.py](../../src/desktop_watchdog.py) | The RSPduo watchdog: a thread in the GUI process |
| [src/routes/sdr.py](../../src/routes/sdr.py) | `_restart_sdrplay_container` (the desktop `restart_sdrplay_service`), `_radar_up_args`, `_stop_sdrconnect`, the 409 on SDRconnect mode |
| [src/stack_reconcile.py](../../src/stack_reconcile.py) | Repair that never touches a protected service on desktop |
| [src/mender.py](../../src/mender.py) | `installed_stack_version`, and the Mender client calls that do nothing on desktop |
| [src/routes/mender_routes.py](../../src/routes/mender_routes.py) | `/mender/check` answer for desktop, the 409 on `/mender/install`, `host_only` routes |
| [src/routes/setup.py](../../src/routes/setup.py) | `DESKTOP_SKIPPED_STEPS` and `resume_point`. `POST /set-up/claim` is `host_only`. |
| [src/routes/link.py](../../src/routes/link.py) | `/link`, `/link/status`, `/link/request` |
| [src/link_view.py](../../src/link_view.py) | `view_name`: what a page says for each state of the link |
| [src/device_state.py](../../src/device_state.py) | `save_link_request` (the ask for a code), `DESKTOP_CONSENT_VERSION` |
| [src/telemetry_status.py](../../src/telemetry_status.py) | The `link` object of retina-telemetry's status document |
| [src/node_name.py](../../src/node_name.py) | `NOT_LINKED`, and the receiver's name before there is an ID |
| [src/app.py](../../src/app.py) | Startup steps skipped on desktop, the watchdog start, `desktop_mode` template variable, `bind_host` and the loopback Host check |
| [templates/setup.html](../../templates/setup.html), [templates/setup/_packages.html](../../templates/setup/_packages.html), [templates/setup/_agreements.html](../../templates/setup/_agreements.html), [static/setup.js](../../static/setup.js) | The wizard without its System and Name steps, with its own third agreement box, the Packages step that only reports a version, and the link step in place of the email step |
| [templates/setup/_link.html](../../templates/setup/_link.html), [templates/link.html](../../templates/link.html), [templates/_link_panel.html](../../templates/_link_panel.html), [static/link.js](../../static/link.js), [static/link.css](../../static/link.css) | The link panel, as the wizard's step and as the page at `/link` |
| [templates/_link_card.html](../../templates/_link_card.html) | The account card on the home page |
| [templates/config.html](../../templates/config.html), [templates/base.html](../../templates/base.html), [templates/index.html](../../templates/index.html) | Sections, buttons and footer text left out on desktop |
| [Dockerfile](../../Dockerfile), [.dockerignore](../../.dockerignore), [.github/workflows/build-retina-gui.yml](../../.github/workflows/build-retina-gui.yml) | The container image and its build |

The compose file that runs the GUI (`docker-compose.desktop.yml`, installed next to the release
compose file as `docker-compose.override.yaml`) and the desktop environment file live in
retina-node.

## Turning it on

Set `RETINA_PLATFORM=desktop`. The default is `pi`. `node_platform.is_desktop()` reads the
variable on every call, not at import, so a test can switch it per case. Templates get
`desktop_mode` from `inject_globals` in `app.py`.

The desktop compose runs the GUI like this:

| Setting | Value |
| --- | --- |
| `network_mode` | `host` |
| Data root | `${RETINA_DATA_ROOT}`, mounted at the same absolute path inside the container |
| Docker socket | `/var/run/docker.sock` |
| `PORT` | `${RETINA_GUI_PORT}` (8079 by default) |
| `SESSION_COOKIE_SECURE` | empty |
| `RETINA_DESKTOP_ENV` | Path of the node's environment file |
| `DATA_DIR` | `${GUI_DATA_DIR}` |
| `NODE_ID_FILE` | `${TELEMETRY_DATA_DIR}/node_id`, which retina-telemetry writes once the computer is [linked](#linking-to-an-account) |
| Other paths | `USER_CONFIG_PATH`, `MERGED_CONFIG_PATH`, `RETINA_NODE_PATH`, `RETINA_TRACKER_EVENTS_PATH`, `TELEMETRY_STATUS_PATH` |

The data root is mounted at the same path as on the host so that a path the GUI passes to
`docker compose` means the same thing to the Docker daemon.

## Compose calls

Every `docker compose -p retina-node` command in the GUI goes through `compose.run`. The
exceptions are the plain `docker` calls that are not compose (`ps`, `inspect`, `rm -f`). On a Pi, `run` is a
plain `subprocess.run` with the argument list unchanged.

On desktop the GUI runs inside the project it drives. A project-wide `up`, a recreate or a
`down` would stop the GUI's own container in the middle of the command. So `run` rewrites or
refuses what it is given:

| Rule | Detail |
| --- | --- |
| Environment | `os.environ` overlaid with the `KEY=VALUE` lines of the file named by `RETINA_DESKTOP_ENV`. The GUI's own `DATA_DIR` is not the node's, so the file must set a non-empty `DATA_DIR`. If the variable is unset, the file cannot be read or it has no `DATA_DIR` line, nothing runs and the call returns a failed `CompletedProcess`. `DOCKER_HOST` and `DOCKER_CONTEXT` lines in the file are ignored: they are for the desktop app's own Docker CLI on the host, and the GUI uses the socket mounted into its container. |
| Protected services | `retina-gui` (`PROTECTED_SERVICES`). A call that names it raises `ValueError`. |
| `down` | Always a `ValueError`. |
| `--no-deps` | Added to `up` and `run`. Without it compose also starts or recreates a service's dependencies. `sdrplay-api` is one, and it is restarted only on purpose. |
| `--remove-orphans` | Dropped. |
| Bare `up` | Expanded to the services from `config --services` minus the protected ones (`desktop_services`). With `--force-recreate` it also leaves out `sdrplay-api`: only `restart_sdrplay_service` restarts the SDR API, before its settle window. |
| Any other bare lifecycle command | `stop`, `restart`, `rm`, `start`, `kill`, `create`, `pause` and `unpause` with no service named raise `ValueError`. |

`desktop_services` lists through `run`, so it uses the overlay too. Services behind a compose
profile that is not active are left out, so `retina-spectrum` is not listed unless the options
carry `--profile spectrum`. It returns `None` on any failure and logs why.

Two callers adapt to these rules:

- `_radar_up_args` in `routes/sdr.py` names `config-merger` first on desktop. `--no-deps` stops
  the radar services from running the merge they depend on, so the merge runs only when named.
  See [sdr-mode.md](sdr-mode.md#returning-to-radar).
- `stack_reconcile.reconcile` runs its plain `up -d --remove-orphans` through `run`, so on
  desktop it becomes an `up` of the named services. `find_stale_containers` never lists a
  renamed container of a protected service on desktop: the renamed `retina-gui` may be the
  process doing the repair. See [architecture.md](../architecture.md#stack-reconcile).

## SDR API restart

On a Pi, `restart_sdrplay_service` restarts `sdrplay.service`, and falls back to `pkill` and a
unit reset. A desktop node has no systemd unit for the SDR API: it is the `sdrplay-api`
container. `restart_sdrplay_service` calls `_restart_sdrplay_container`, which runs
`docker compose -p retina-node restart sdrplay-api` with a 60 s timeout. It uses no `systemctl`
and no `pkill`.

If the restart fails, times out or returns non-zero, it runs `up -d --force-recreate
sdrplay-api`, the container form of the Pi's forced reset. The `resetting_sdr` phase is reported
for it, as on a Pi.

The contract is the Pi's: callers already hold the restart lock, the function never raises and
returns `None` or a short description of what it had to do. One difference: a missing `docker`
command is a reported failure on desktop, not a no-op, because the container is the only way to
restart the SDR API. Every caller still stops blah2 first (see
[sdr-mode.md](sdr-mode.md#stop-blah2-first)).

## Hidden features

A desktop node has no Pi host under the GUI, so features that need the host are left out. So is
the claim by email, because a desktop node is [linked with a code](#linking-to-an-account). A
route marked `host_only` answers 404 with `{"error": "<feature> is not available on a desktop
node"}`.

| Feature | What is hidden | Route response |
| --- | --- | --- |
| SDRconnect | The Mode button and its description on Radar Settings, the SDRconnect section on Home, every `systemctl stop sdrconnect.service` | `GET /api/sdrconnect/ready` 404. `POST /api/mode` with `{"mode": "sdrconnect"}` 409, before anything is written or locked. |
| Wi-Fi setup | The Network section on Node Settings and its side-nav link | `/network/*` 404 |
| The fleet view | The fleet bar (the setup wizard's too), the Summary page, the mDNS peer browser (never started) | `GET /summary` and `GET /api/fleet/peers` 404 |
| Node naming | The Name field under Identifiers. The friendly name only labels mDNS fleet tabs. | `POST /node-name` and `POST /node-name/apply` 404 |
| The node's own address | The Address row under Identifiers: there is no mDNS, so no `.local` name | No route of its own |
| Claim by email | The Node Claim section and its side-nav link on Node Settings, the wizard's email step, and the contact step's sentence about it | `POST /set-up/claim` 404 |
| SSH keys | The SSH Access section | `POST /ssh-keys` and `POST /ssh-keys/delete` 404 |
| Remote access controls | The Remote Support section, and the support switches on the wizard's contact step | `POST /remote-access/password`, `/generate`, `/shell` and `/toggle` 404. `/login` and `/logout` stay. |
| Mender cloud services and OS updates | The Cloud Services section, the Cloud Services heading and box on the wizard's agreements step (a [Data publication box](#setup-wizard) takes their place), the owl-os version in the footer | `/mender/cloud-services` (GET and POST) and `/mender/check-os` 404 |
| Stack install | The install controls on the Packages step | `POST /mender/install` 409 with "Updates come from the RETINA Node desktop app" |

No password can be set on desktop, so the login form is never offered and there is no owner
login. See [remote-access.md](remote-access.md#owner-password).

Other pages change without a route response. The tutorial leaves out the Wi-Fi and SSH steps,
drops the SDRconnect mention from the Mode step, and closes on Home. See
[tutorial.md](tutorial.md#which-steps-run). `/healthz` stays, because the image `HEALTHCHECK` uses it.

At startup `app.py` skips what belongs to the Pi: `apply_startup_preferences`, the shell
agreement re-apply, the remote access marker, `systemctl stop sdrconnect.service` and the mDNS
peer browser. It keeps the mode reset, the calibration lock release, the setup-completed
backfill, and the spectrum stop and stale-container repair under the restart lock. See
[architecture.md](../architecture.md#startup-sequence).

## Setup wizard

Home shows the Start Setup banner until the wizard completes. On a Pi the banner follows the
missing stack, but the desktop app installs the stack before the GUI runs, so there it follows
the setup-completed flag.

The wizard drops two steps. `setup.html` leaves out the System and Name panels, and the step
list is built from the panels in the page, so nothing else changes. The order is agreements,
contact, radar (Packages), location, towers, calibrate, account (Link this computer), complete.

The page has no fleet bar on desktop, and its title reads "RETINA Node Setup" instead of
"OWL-OS Setup".

A node that saved a dropped step resumes at the next one. `DESKTOP_SKIPPED_STEPS` in
`routes/setup.py` maps `system` to `radar` and `name` to `account`, and `resume_point` applies it
after the legacy map, so an old saved `claim` goes to `system` and then to `radar`.

| Step | On desktop |
| --- | --- |
| Agreements | Three boxes. The third is "Send and publish this radar's data", under Data publication, in place of the cloud services box, and nothing is posted to `/mender/cloud-services`. The record holds `licence` and `publication` only, under `DESKTOP_CONSENT_VERSION`. See [device-state-and-telemetry.md](device-state-and-telemetry.md#consent-version-and-wording). |
| Contact | The remote-support switches are hidden, and so is the sentence saying the email is asked for at the end. |
| Packages | Shows "RETINA packages" with the installed version, or "version unknown", and "Updates come from the RETINA Node desktop app." Continue is available at once. The page makes no `/mender/check` or `/mender/install` call. |
| Account | "Link this computer" in place of "Your email". See [In the setup](#in-the-setup). |

The installed stack version is the tag of `services.config-merger.image` in
`<RETINA_NODE_PATH>/docker-compose.yaml`, read by `mender.installed_stack_version`. A tag written
`${VAR:-default}` reads as its default. `MenderClient.get_versions` returns it as the retina-node
version, with no owl-os version. `GET /mender/check` answers
`{"current_version": ..., "managed_by_app": true}`. Installing and updating the stack on desktop
belong to the RETINA Node desktop app: the GUI is inside the stack, and recreating its own
container is not safe. See [setup-wizard.md](setup-wizard.md) and [ota-updates.md](ota-updates.md).

## Linking to an account

A Pi has an identity before anyone owns it: Mender makes it from the board's serial. A desktop
computer has none. Its owner signs in on retina.fm and confirms a short code, and the server
then gives the computer a node ID, `dsk` and 8 hex digits, when retina-telemetry registers it.
A Pi keeps its claim by email (see [config-editor.md](config-editor.md#node-claim)).

| Part | Does |
| --- | --- |
| retina-gui | Leaves an ask for a code in `link-request.json`, and shows what `status.json` reports. |
| retina-telemetry | Talks to the server: gets the code, waits for the owner's answer and registers. Writes `status.json`. |
| retina.fm | The signed-in owner compares the code, then links the computer or refuses. |

retina-telemetry keeps the long device code and the node's token in files of its own
(`link.json`, `identity.json`). The GUI reads neither.

A linked computer says whose account it is on, on the link page, in the setup's account step
and on the home card: the address in the status document's `claim`, shown while the link state
is `linked` and the claim's is `owned`. It arrives with the first heartbeat, up to a minute after
the link. The panel also says what to do if the account is somebody else's.

A link ends when the node is unlinked, another computer takes its place, a copy of the node runs
on another computer, or the account is gone. The computer then shows `link_again`.

### The ask

`DeviceState.save_link_request` writes `{"requested_at": "2026-12-29T11:59:00.123Z"}` (UTC, to
the millisecond) to `link-request.json` in the data dir, atomically. retina-telemetry handles
each value once and compares them as text, so:

- The value written always differs from the one in the file, even when the clock was set back.
- No ask is written while the status document says `linked` or `approved`, stale or not:
  `POST /link/request` answers 409 and says why. retina-telemetry ignores an ask in those states.
- A file that cannot be written answers 500.

In any other state a new ask starts over with a new code.

### Routes

All three are in `routes/link.py` and answer 404 on a Pi. The global CSRF check covers the POST
(see [architecture.md](../architecture.md#csrf-tokens)), and the loopback
[Host check](#port-binding-and-cookies) covers all three.

| Route | Answer |
| --- | --- |
| `GET /link` | A page with the link panel. While the setup is in progress it has no sub-nav and leads back to the setup. |
| `GET /link/status` | 200 JSON with `Cache-Control: no-store`, keys below. |
| `POST /link/request` | 202 `{"success": true, "requested_at": ...}`, or 409 or 500 `{"success": false, "error": ...}`. |

| Key of `/link/status` | Value |
| --- | --- |
| `link` | The status document's `link` object, or null. |
| `node_id` | The document's `node_id`, or null. |
| `account` | The owner's address while the link state is `linked` and `claim.state` is `owned`. Null otherwise. |
| `telemetry` | `running`, `stale`, or `absent` when there is no readable document. |
| `detail` | The document's `detail` while the link state is `approved`, `linked`, or `refused` with reason `config`. Null otherwise, and when `offline` is true and the sentence only says there is no connection to the server: the panel's notice says that. |

### Views

`view_name` in `link_view.py` is the one mapping from the status document to what a page shows.
The page, the setup step and the home card use it. `viewOf` in `static/link.js` repeats it for a
page that is already open, so change both together.

| Status document | View | The panel says | It offers |
| --- | --- | --- | --- |
| None, or stale | `not_running` | Part of the node isn't running | Nothing: restart the node if it stays |
| No `link`, or an unknown state | `checking` | Waiting for the node to report | Nothing |
| `unlinked` | `unlinked` | This computer isn't linked yet | Get a code |
| `starting` | `starting` | Getting a code | Nothing |
| `waiting` | `waiting` | Confirm this code on the website | The code and Copy, Open the website, the address for another device, the time left |
| `approved` | `approved` | Confirmed on the website, and `detail` in place of the lines about being registered | Nothing: the node ID follows, after the setup if that is not finished. With a `detail`, Open the Radar settings |
| `linked` | `linked` | This computer is linked, and `detail` in place of "There is nothing more to do here." | The node ID, and the owner's address with what to do if it is somebody else's (a link to the Retina Discord). With a `detail`, Open the Radar settings |
| `denied` | `denied` | The code was refused | Get a new code |
| `expired` | `expired` | The code ran out | Get a new code |
| `link_again` | `link_again` | This computer isn't linked any more | Link again |
| `other_computer` | `other_computer` | This node belongs to another computer | Link this computer |
| `unavailable`, reason `no_machine_id` | `no_machine_id` | This computer couldn't be recognised | Nothing: restart the node in the app |
| `unavailable`, any other reason | `server_off` | Linking isn't available at the moment | Try again |
| `refused`, reason `desktop_limit` | `desktop_limit` | Your account has no room for another desktop | Unlink one on the website. Second choice: Get a new code, to use another account |
| `refused`, any other reason | `config` | The settings weren't accepted, and `detail` | Open the Radar settings (not during the setup). Second choice: Get a new code |

In `approved` and `linked` the sentence may be routine or name a setting to correct, and the
document does not say which, so Open the Radar settings comes with any of them. As in `config`,
it is left out during the setup. While the setup is not finished, `approved` keeps its own line
about the node ID and shows no `detail`.

In `desktop_limit` and `config` retina-telemetry keeps the owner's confirmation and goes on by
itself: a few minutes after a desktop is unlinked, or once the setting is corrected.

The page has one view of its own, `no_answer` ("No answer yet", with Try again), for an ask
that nothing took up.

### The page

The server renders the current view and `static/link.js` (`window.RetinaLink`) takes over.

- It polls `/link/status` every 2 s, only while the page is visible and, in the setup, while the
  step is shown. One request is in flight at a time, and it is given up after 6 s.
- After a press it shows "Getting a code" until the status names that ask in `asked_at` (or a
  later one, from another tab), for up to 30 s. Without this an old refusal would flash back.
- After three failed polls in a row it says it can't reach the node on this computer, and keeps
  trying. While `link.offline` is true it says there is no connection to retina.fm.
- The time left is counted by the page's own clock from `expires_at`. It is only a hint: the
  state decides when a code is over.
- One live region announces a new view, a new code (spelled out) and the notices.
- Focus moves only when the element that had it goes away, and then to the panel's title.
- The website's addresses become links only when they are http(s): `TelemetryStatus.read`
  returns null for anything else.

### In the setup

The `account` step (`templates/setup/_link.html`) is the same panel in place of the email step.
Its footer button reads "Do it later", or "Continue" once the computer is confirmed or linked.
Either one only moves on, and writes nothing. The last step says when the computer is confirmed
but not registered yet, or that it isn't linked and the home page offers it again.

retina-telemetry registers only once the setup is finished (`setup-wizard-completed`), so a
computer confirmed during the setup gets its node ID after the last step.

### On the home page

`templates/_link_card.html` is the "Your retina.fm account" card, above the Telemetry card.

| Rule | Detail |
| --- | --- |
| Hidden | While the setup is not completed, unless the computer has been linked before (`linked`, `link_again`, `other_computer`). Also when retina-telemetry stopped and last reported `linked`: the Telemetry card says it is not running. |
| Telemetry card | Shown only while the document's link state is `linked`. It shows `detail` in every state, so a routine sentence appears there while the node starts. |
| Once confirmed | In `approved` the card shows `detail` in place of the line about being registered. |
| Button | Leads to `/link`. None in `linked`, `checking` and `not_running`. |
| Pill | Only while something is going on: Waiting, Registering or Not running. |
| Account | In `linked`, "Linked to" and the owner's address, once the document has it. |
| Refresh | In `starting`, `waiting`, `approved`, `checking` and `not_running`, and in `linked` while it has no address, it asks `/link/status` every 3 s while the page is visible, and reloads when the state, the node ID or `telemetry` changes, or the address arrives. |

### The node ID on pages

retina-telemetry writes the ID to the `node_id` file that `NODE_ID_FILE` points to, and keeps it
there after an unlink. Until there is one, `get_node_id` returns "Not linked yet", and the Node
ID row under Identifiers links to `/link`. `/healthz` still says "Unknown". The receiver's name
in the config is "This computer" (`node_name.receiver_name`). A name written that way stays
until the next save that writes the receiver name after there is an ID.

The link page and its status stay reachable during a calibration run (see
[architecture.md](../architecture.md#calibration-hold)).

## RSPduo watchdog

On a Pi, a cron script (`blah2_rspduo_restart.bash`) restarts the stack when blah2 stops
producing data. See [architecture.md](../architecture.md#coupling-with-blah2-arm). The desktop
equivalent is `desktop_watchdog`, a daemon thread in the GUI process. It is a thread rather than
a shell loop because it shares the restart lock (the same `flock` file the Pi script uses) and the
rules of `compose.run`, it needs no supervisor in the container, and pytest can test it.

`app.py` starts it on desktop only, not in `DEV_MODE` and not under pytest. `start()` is
idempotent because the module body of `app.py` runs twice. The first check is 300 s after start,
then every 300 s on a fixed cadence. A check that falls due while a recovery is still running is
skipped, not run as soon as the recovery ends, as cron with `flock -n` skips it on a Pi. Logs go
to stdout. State (the recovery count and the last blah2 `RestartCount`) is in memory, so a GUI
restart clears it as a reboot does on a Pi.

Each check follows the Pi script:

| Check | Rule |
| --- | --- |
| Mode | `mode.txt` is `spectrum` or `sdrconnect`: stop, and reset the recovery count. |
| Calibration | `calibrate.lock` is younger than 1200 s (`CALIBRATE_LOCK_TIMEOUT`): skip. |
| Grace | blah2 started under 60 s ago: skip, unless its `RestartCount` rose since the last check (a crash loop). |
| Fresh data | The map at `BLAH2_API_URL/api/map` starts with `{` and its timestamp is at most 60 s old. No answer counts as stale. |
| Restart lock | Taken without waiting. If busy the check is skipped and not counted: a restart in flight will likely fix it. |

Two rules are the desktop's own:

- When the map is stale but no USB device with `idVendor` `1df7` is listed under the USB
  directory, the watchdog restarts nothing and resets the recovery count. blah2 and
  `sdrplay-api` are waiting for the device too (blah2's `wait-for-rspduo.sh`), so a restart
  would not help. It logs "map data is stale but no RSPduo (vendor 1df7) is on USB, waiting for
  one" once, when it enters that state.
- Under the restart lock, `mode.txt` is read again before a recovery, so a switch to spectrum or
  SDRconnect made since the check began is seen.

Otherwise a stale map starts a recovery. The radar services are `desktop_services` minus
`sdrplay-api`. Recovery runs, in order:

1. `rm -s -f` of the radar services.
2. `stop sdrplay-api`.
3. From the second recovery in a row on, a USB reset of the RSPduo.
4. `up -d sdrplay-api`.
5. `up -d` of the radar services.

A failed step is logged and the recovery carries on. If the service list cannot be read, nothing
is restarted.

The USB reset toggles `authorized` on a device with vendor `1df7` under `/sys/bus/usb/devices`,
then runs `usbreset` when it is installed. It only acts on a device whose `authorized` file is
writable. In the usual unprivileged GUI container `/sys` is read-only, so it logs "RSPduo
(vendor 1df7) is on USB but /sys is read-only here, skipping the USB reset" and goes on.
`RSPDUO_WATCHDOG_USB_DIR` points it at another directory (tests use this).

## Port, binding and cookies

`PORT` is 80 by default. The desktop compose sets it to `RETINA_GUI_PORT`, 8079 by default.

`BIND_HOST` is the address the server binds, read by `bind_host()` in `app.py`. A set value
wins. Unset or empty means `::` (every interface) on a Pi and `127.0.0.1` on a desktop node. A
desktop stack shares its host's network (`network_mode: host`), the LAN pathway needs no login,
and the GUI holds the Docker socket. Bound to every interface, anyone on the same network could
change the radar settings and restart the stack.

Loopback alone does not stop a web page. A page can rebind its own hostname to 127.0.0.1 (DNS
rebinding) and call the GUI from the owner's browser, but its requests still carry that
hostname in `Host`. So while a desktop node binds a loopback address (`127.0.0.1`, `::1` or
`localhost`), `_answer_only_on_this_computer` answers 403 with the plain text "This node only
answers on this computer." to any request whose Host hostname is not `127.0.0.1`, `localhost`
or `::1`. The port and IPv6 brackets are stripped first. It is the first `before_request` hook,
so nothing else runs for that request. See
[architecture.md](../architecture.md#request-hooks).

To open the GUI to the LAN on purpose, set `BIND_HOST=::` or another address in the desktop
environment. The Host check is then off and the LAN pathway works as on a Pi, with no login.
The image `HEALTHCHECK` probes `http://127.0.0.1:<PORT>/healthz`, which passes the Host check,
so the bind must still answer on 127.0.0.1.

On macOS the GUI runs in Docker Desktop's VM. Whether a host-network container answers on the
Mac itself depends on a Docker Desktop setting, not on `BIND_HOST`.

On desktop the pathway is the owner reaching `127.0.0.1:8079` or `localhost:8079`, which the
gate classifies as LAN. The session cookie is the plain `session` cookie, not Secure, and CSRF
works over plain http. `SESSION_COOKIE_SECURE=` (empty) in the desktop compose is a backstop:
no request gets a Secure cookie whatever its Host header says. See
[architecture.md](../architecture.md#session-cookies).

## Container image

The [Dockerfile](../../Dockerfile) builds `ghcr.io/offworldlabs/retina-gui`:

| Part | Detail |
| --- | --- |
| Base | `python:3.12-slim` |
| Docker client | `docker-ce-cli` and `docker-compose-plugin` from Docker's Debian apt repository. No daemon: the GUI uses the host's through the mounted socket. |
| Code | `src/`, `static/`, `templates/` and `LICENSE` under `/opt/retina-gui`, and `pip install -r requirements.txt` |
| User | root. The group that owns the Docker socket differs per host, and the other stack containers write the same data root as root. |
| Health | `HEALTHCHECK` fetches `http://127.0.0.1:${PORT:-80}/healthz` |
| Command | `python src/app.py` |

`.dockerignore` keeps the git history, tests, docs, dev data, the systemd units and local env
files out of the build context.

`.github/workflows/build-retina-gui.yml` builds it. It runs on dispatch with the inputs `tag`
and `publish`, and as a `workflow_call` with the same two inputs. Each architecture builds on a
native runner, `ubuntu-24.04` for amd64 and `ubuntu-24.04-arm` for arm64.

| `publish` | What the workflow does |
| --- | --- |
| `false` | Builds each architecture, loads it, and smoke-tests it: `docker compose version`, then the app started in desktop mode on port 8079 must answer `/` with a status below 500. |
| `true` | Pushes each architecture by digest, then a merge job creates the multi-arch tag `ghcr.io/offworldlabs/retina-gui:<tag>`. |

retina-gui has no release workflow that runs on a tag, so the image is built by dispatching this
workflow. The desktop compose in retina-node pins the tag with `RETINA_GUI_V`.
