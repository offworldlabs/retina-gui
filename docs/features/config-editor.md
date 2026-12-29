# Config editor

Configuration is [two pages](#two-pages). Radar Settings, at `/config`, is a form over the node's
radar configuration (capture, location, ADS-B Truth, tar1090 and retina-tracker settings) plus
Mode and SSH Access. Node Settings, at `/config/node`, is a set of panels that save on their own. On a node in
[developer mode](#developer-mode), the [Developer tab](#developer-tab) also exposes blah2's detection
settings for testing, in a Processing section with its own form. See [Page layout](#page-layout) for how they are arranged.
The radar fields are generated from Pydantic models, display the merged `config.yml` that the stack
is actually running, and write only the user's overrides to `user.yml`. Saving is followed
automatically by an apply, which runs retina-node's config-merger and restarts the stack.

## Where it lives

| File | Role |
| --- | --- |
| [src/config_schema.py](../../src/config_schema.py) | Pydantic form models (`ProcessingFormConfig`, `CaptureFormConfig`, `LocationFormConfig`, `AdsbTruthConfig`, `Tar1090Config`, plus `ContactFormConfig` and `ClaimFormConfig` used by the setup routes), the Processing field paths, length caps, YAML load/save and dict helpers. |
| [src/config_manager.py](../../src/config_manager.py) | `ConfigManager`: reads `config.yml` and `user.yml`, flattens nested YAML into form fields and back, parses the posted form, computes the overrides to write. |
| [src/form_utils.py](../../src/form_utils.py) | `schema_to_form_fields`: turns a Pydantic model plus current values into the field dicts the template renders. Works on Pydantic v1 and v2. |
| [src/routes/config.py](../../src/routes/config.py) | Blueprint: `/config`, `/config/node`, `/config/save`, `/config/apply`, `/config/apply/status`, `/config/rf-status`, plus `/ssh-keys`, `/ssh-keys/delete`, `/node-name` and `/node-name/apply`. Cross-field validation (location, ADS-B source). The Processing save and its cross-field rules are in `routes/developer.py`. |
| [templates/config.html](../../templates/config.html) | Both pages, from one template (see [Two pages](#two-pages)): `render_field` macro, Processing section and its readouts, hand-built Tower and tar1090 sections, tower presets, mode switch, save bar, auto-apply, peak meter, Auto-Calibrate modal, administration panels. |
| [src/routes/towers.py](../../src/routes/towers.py) | `/towers/cache/add` and `/towers/cache/remove`, used by the Cached Towers section. |
| [static/calibrate.js](../../static/calibrate.js) | `RetinaCalibrate`, shared with the setup wizard's calibrate step. |
| retina-node `config-merger/script/merge_config.py` | Builds `config.yml` from `default.yml`, `user.yml` and `forced.yml` (separate repo). |

The apply service internals (queueing, locking, the settle window) are covered in
[architecture.md](../architecture.md).

## Layered config

Three input layers are merged, later layers winning:

```
default.yml -> user.yml -> forced.yml   =>   config.yml
```

| File | Owner | What retina-gui does with it |
| --- | --- | --- |
| `default.yml`, `forced.yml` | Baked into the retina-node containers | Nothing directly. |
| `user.yml` (`/data/retina-node/config/user.yml`) | The node owner, via retina-gui | Writes overrides here. Also written by `/towers/select` and `/calibrate/apply`. |
| `config.yml` (`/data/retina-node/config/config.yml`) | config-merger output | Reads it to show what is running. Never writes it. |

Paths come from `USER_CONFIG_PATH` and `MERGED_CONFIG_PATH` in `services.py` (both under `dev_data/`
in dev mode). `ConfigManager.is_retina_node_installed` checks for `docker-compose.yaml` under
`RETINA_NODE_PATH`; without it (and outside dev mode or `?demo=1`) the page greys out the radar
sections.

The rule the whole page follows: **display from `config.yml`, write to `user.yml`**. The form shows
the merged values because those are what blah2 is running; writing the whole merged config back
would pin every default into `user.yml` and stop future `default.yml` changes from reaching the node.

### config-merger

config-merger lives in retina-node and runs as part of every apply. Relevant behaviour, from its
`merge_config.py`:

- If `user.yml` does not exist it is created as a copy of `default.yml`. So on most nodes `user.yml`
  starts out holding a full copy of the defaults, not just real overrides. The merger carries several
  migrations that recognise an unchanged first-boot copy of an old default and move it forward.
- `migrate_gain_reduction` converts a legacy scalar `capture.device.gainReduction` into a
  `[reference, surveillance]` pair after the merge. See [Per-tuner gain and LNA](#per-tuner-gain-and-lna).
- It also generates `tar1090.env` from the `tar1090` section, which is how that form section
  reaches its container. It still generates `retina-tracker.yaml`, but no longer from anything
  this page writes: see [No tracking section](#no-tracking-section).

## Form generation

`routes/config.py:config_page` loads `config.yml`, turns each section into a flat dict, and passes
it with the matching model to `form_utils.schema_to_form_fields`:

| Section | Source in `config.yml` | Flattened by | Model |
| --- | --- | --- | --- |
| `process` | `process` | `ConfigManager.flatten_processing_for_form` | `ProcessingFormConfig` |
| `capture` | `capture` | `ConfigManager.flatten_capture_for_form` | `CaptureFormConfig` |
| `location` | `location.rx`, `location.tx` | `ConfigManager.flatten_location_for_form` | `LocationFormConfig` |
| `truth` | `truth.adsb` | (used as is) | `AdsbTruthConfig` |
| `tar1090` | `tar1090` | `ConfigManager.parse_tar1090_adsb_source` | `Tar1090Config` |

The models are flat on purpose: nested YAML such as `capture.device.lnaState` becomes a flat field
(`device_lnaState`) so one model maps to one form section.

`schema_to_form_fields` produces one dict per field:

| Pydantic | Form dict |
| --- | --- |
| Annotation `Literal[...]` | `type: "select"`, `options` from the literal values |
| `bool` | `type: "checkbox"` |
| `int`, `float` | `type: "number"`; `float` also gets `step: "any"` |
| anything else | `type: "text"` |
| `ge` / `gt` | `min` (a `gt` bound is rendered as an inclusive `min`) |
| `le` | `max` |
| `title`, `description` | Label and help text, shown in the UI |
| `json_schema_extra={'readonly': True}` (v2) or `readonly=True` (v1) | `readonly`, via `config_schema._readonly_field` |
| A nested model | `type: "group"` with its own `fields` |

`value` always comes from the values passed in (the merged config, or the rejected submission on a
validation error), never from a schema default. `Optional[X]` and `X | None` are unwrapped to `X`
first. Both spellings must be recognised: `get_origin` returns `typing.Union` for one and
`types.UnionType` for the other, and matching only the first made PEP 604 fields lose their input
type (a port rendered as a text box). The repo's ruff config enforces `X | None` (UP045).

The `render_field` macro in `config.html` draws each dict. A readonly text field is shown locked
with a hidden input so its value still posts; a readonly checkbox posts through a hidden input too.
Tower and tar1090 are hand-built rather than rendered through the macro (see
[Validation](#validation) for what that costs).

The Pydantic `Field(description=...)` strings are UI copy. Changing them changes the page.

### Pydantic v1 and v2

Nodes run Pydantic v1 (Debian Bookworm's apt package); development environments usually have v2.
`form_utils` and `config_schema` detect the version and read field metadata the right way for each.
This shapes the schema in a few ways:

- No model validators: cross-field rules live in `routes/config.py` instead (which is also where
  they can attach errors to fields).
- No `regex=` / `pattern=` constraints, because each is only understood by one version. Pattern
  checks such as `CONTACT_COUNTRY_PATTERN` and `CLAIM_EMAIL_PATTERN` are applied in
  `routes/setup.py`. Length caps are portable and stay on the model.

## Two pages

The sub-nav has three tabs: Views, Node and Radar. Views is the Home page at `/`: the page
keeps the name Home in the code and in these docs, and only its tab and heading read Views.
Configuration is the other two tabs, Node and Radar. Each page is
headed with the longer name, Node Settings or Radar Settings, which is what this doc calls them:

| Tab | Page | URL | For | Holds |
| --- | --- | --- | --- | --- |
| Node | Node Settings | `/config/node` | Managing the node: administration and everything set once | Identifiers, Node Claim, How We Reach You, Network, Setup Wizard, Tutorial, Cloud Services, Remote Support |
| Radar | Radar Settings | `/config` | The technical settings an owner returns to when tuning | Mode, Cached Towers, Tower, Capture, ADS-B Truth, tar1090, SSH Access, and Processing in developer mode |

Both are `templates/config.html`. The route passes `config_page` (`RADAR_PAGE` or `NODE_PAGE` in
`routes/config.py`), and the template renders only that page's sections, modals and scripts, so
neither page carries the other's markup or polls for it. No section is on both pages, and
`tests/test_config_layout.py` checks that none was lost or doubled.

Radar Settings keeps `/config` because everything that returns to the page belongs to it: the
save and apply endpoints live under `/config`, a rejected save re-renders it, a successful save
redirects to it with `?saved=1`, the SSH key routes redirect to it, and the
[calibration hold](../architecture.md#calibration-hold) sends the browser there to watch a run.
Node Settings is under `/config/` so the same wizard guard and calibration exemption cover it
without a second list to keep in step.

The tab labels are written in `templates/base.html` (the sub-nav) and `templates/config.html`
(the page title and heading); the tutorial's steps name them too.

## Page layout

On each page the side nav and the page share one order. Node Settings has three groups:

| Group | Sections | Saved by |
| --- | --- | --- |
| Node | Identifiers, Node Claim, How We Reach You, Network | Each on its own |
| Setup | Setup Wizard, Tutorial | Links; nothing to save |
| Support | Cloud Services, Remote Support | Each on its own |

Radar Settings has four:

| Group | Sections | Saved by |
| --- | --- | --- |
| Radar | Mode, Cached Towers, Tower, Capture | Apply changes (Mode is staged with it, see [Mode switch](#mode-switch)) |
| ADS-B | ADS-B Truth, tar1090 | Apply changes |
| Access | SSH Access | On its own |

The groups are how an owner thinks about the node (what it is, what it listens to, what it is
checked against, who can help with it), not how the settings are stored. Support is last on its
page: it is set once and rarely revisited. The Drone Testing group (detection profiles and Processing) is not on
these pages: it is on the [Developer tab](#developer-tab). Mode leads the Radar group because it decides whether the
radar runs at all, and it is applied by the same Apply changes button as the sections below it.

`#configForm`, the form Apply changes submits, wraps Cached Towers, Tower, Capture and the ADS-B
group and nothing else; it and the save bar are on Radar Settings only, and Node Settings posts
no radar field. Every other section has inputs or forms of its own, so it has to stay outside: a form cannot
contain another form, and an Enter key in a contact box would otherwise submit the radar settings.
A new section that saves on its own goes in a group outside the form, and a new radar section
goes inside it, or its fields are silently left out of the POST, which the server reads as those
settings having been cleared. `tests/test_config_layout.py` checks both.

Each group's title is also in the page itself, above the group's first section: an `h2.cfg-group`
with a rule running out to the right edge, so the page shows where one group ends and the next
starts without the side nav (which is hidden on a narrow window). The side nav's own group
titles carry the same rule, so they read as dividers and not as one more link. The titles are written twice,
in the side nav and in the page, and `tests/test_config_layout.py` holds both to the same list.

Section names are in title case (Node Claim, SSH Access), the same in the side nav, on the
section's own heading and wherever the page or the setup wizard points an owner at a section.

The scrollspy at the bottom of `config.html` lists each page's section ids in page order and marks the
first one on screen as active, so a section added to the page has to be added there as well.
A link that has just been clicked stays active until the owner scrolls by hand: the last
sections on the page are short, so the page cannot scroll them to the top, and "first one on
screen" would light up an earlier section than the one that was asked for.
A side-nav click scrolls its section to the top of the window; `scroll-margin-top` on
`.cfg-section` stops it short of the sticky banner, which would otherwise cover the heading.
A group's first section stops a little lower still, so its group title stays in view above it.

## Sections and schema models

| Section | Fields | Notes |
| --- | --- | --- |
| Processing | `detection_*`, `ambiguity_*`, `clutter_enable`, plus four read-only fields | Stored under `process`. See [Processing section](#processing-section). |
| Cached Towers | none of its own | Fills in the Tower section's fields and edits the tower cache. See [Tower presets](#tower-presets). |
| Tower | `rx_*` and `tx_*` latitude, longitude, altitude, name, and Capture's `fc` | The location model's fields plus the center frequency. See [Tower section](#tower-section). |
| Capture | `fs`, `device_type` (readonly), `device_agcSetPoint`, `device_gainReductionA/B`, `device_lnaState`, `device_dabNotch`, `device_rfNotch`, `device_bandwidthNumber` | `fs` and `device_bandwidthNumber` are `Literal` selects. `fc` belongs to this model but is shown in the Tower section. |
| ADS-B Truth | `enabled`, `tar1090`, `adsb2dd`, `delay_tolerance`, `doppler_tolerance` | Stored under `truth.adsb`. |
| tar1090 | `adsb_source_host/port/protocol`, `adsblol_fallback`, `adsblol_radius` | See [ADS-B source](#ads-b-source). |

### Tower section

The section titled Tower is the `location` part of the config: where the receiver stands and
which transmitter it listens to. It is named for what an owner is choosing there, the tower. Its
fields are the location model's (all optional, see [Location: all or nothing](#location-all-or-nothing)),
with the receiver name read-only (see [Receiver name](#receiver-name)).

The center frequency is shown here too, in the Transmitter block between the tower's name and
its latitude, because it is a property of the tower: picking a different tower changes it along
with the coordinates. It is still a capture setting. The input is named `capture.fc`, the Capture
loop in `config.html` skips it, and it is validated by `CaptureFormConfig` and stored under
`capture`, so nothing on the server knows it moved.

The section that lists the wizard's search results, and was called Tower before, is Cached Towers
(see [Tower presets](#tower-presets)).

### Receiver name

The receiver is the node, so `location.rx.name` is not a second name to keep. One rule decides
it everywhere: the node's name as set under Identifiers, falling back to the node ID when the
node is unnamed, always as a string. `node_name.receiver_name` is that rule, and all three writers
call it: `/config/save`, the wizard's tower step (`/towers/select`) and the Node tab's rename
(`/node-name/apply`, see [Applying a rename](#applying-a-rename)).

It is decided on the server, not posted. The Tower section shows the name read-only, with a link
to Identifiers on Node Settings where it is changed, and sends no copy of it, so a crafted POST cannot set a different one, and a node named `1234` or `true` stays
a string rather than being typed by `parse_flat_form_data` into an int or a bool. On pydantic v2
a coerced name fails `LocationFormConfig` on every Apply, which is how the typing bug showed up.

Before this, the page posted the name in a hidden field and the wizard wrote the node ID
unconditionally, so the two disagreed: an Apply wrote the name, then running the tower step wrote
the ID back over it.

Renaming under Identifiers saves at once and updates what Tower shows, but the radar config's
copy only changes with the next Apply changes or tower selection. **Home's subtitle is drawn from
that copy** (`routes/home.py` reads `location.rx.name`), so a rename does not reach Home until
one of those runs. That lag is deliberate: keeping the two in step immediately would mean a stack
restart on every rename.

Because this rule is the only writer, a receiver name an owner set by hand before it existed is
replaced the next time either endpoint writes the location.

### No tracking section

The page had a Tracking section whose only field was `retina_tracker.min_snr`. retina-tracker
stopped reading it in v0.5.0 (`ed9bbea`, "Track every detection: no per-site SNR threshold"), so
the field tuned nothing, and the section is gone along with `RetinaTrackerConfig` and the
`retina_tracker.` form prefix.

config-merger still writes `retina-tracker.yaml`, just not from anything this page sets. A node
whose `user.yml` still carries a `retina_tracker` block is cleaned up by the next save:
`/config/save` keeps dropping the key when it rebuilds `user.yml`, even though nothing writes it
back. A config that still sets `min_snr` is loaded and ignored by the tracker, so nothing breaks
in the meantime.

### Transmitter name length

`TX_NAME_MAX_LENGTH` (32) is not a display limit. Transmitter names travel to the server as
retina-telemetry's `tx_callsign`, which the node-ingest spec caps at 32. A longer name means
retina-telemetry cannot build a `NodeConfig`, so registration and every config resend fail and the
node never reaches the server. Tower-Finder results never come close; the only way over is a
hand-typed name, so the limit is checked in three places: `LocationFormConfig.tx_name`, the manual
Add Tower dialog (`/towers/cache/add`), and `maxlength="32"` on the inputs in `config.html`.
`routes/towers.py` also trims over-long names from finder results before caching them.

## Per-tuner gain and LNA

The RSPduo has two tuners: A is the reference channel, B the surveillance channel. `config.yml`
stores gain reduction as a list, `capture.device.gainReduction: [A, B]`, and the form splits it
into `device_gainReductionA` ("Reference Gain Reduction") and `device_gainReductionB`
("Surveillance Gain Reduction"), each 20-59 dB.

- `flatten_capture_for_form` accepts both the list and the older scalar form. A scalar (from a
  config written before the split) fills both boxes with the same value.
- `unflatten_capture_from_form` always writes the list form.
- config-merger's `migrate_gain_reduction` converts any scalar that survives into the merged config
  into a `[g, g]` pair, since a scalar in `user.yml` would otherwise clobber `default.yml`'s list and
  break blah2's per-tuner support.

LNA state (`device_lnaState`, 1-9, 1 = maximum gain) is a single value shared by both tuners.
There is no per-tuner LNA state in the form or the schema.

`device_bandwidthNumber` is the AGC loop bandwidth: 0 disables AGC so gain is fixed by the gain
reduction and LNA state fields; 5, 50 and 100 enable it.

## Validation

`/config/save` validates each posted section against its model and collects errors into
`config_errors`, keyed `"<section>.<field>"` (built by `ConfigManager.format_validation_errors`).
A special `_form` key carries a message that belongs to no field. On any error the page is
re-rendered from the submitted values (not from disk), so the user's input is kept.

The banner at the top shows `config_errors['_form']` if present, otherwise "Please fix the
highlighted fields below". The `render_field` macro highlights its own field. The Tower and
tar1090 sections are hand-built, so every input in them looks up its own `config_errors` key.
Without that the banner claimed fields were highlighted when none were. All nine Tower inputs (the eight location fields and the center frequency)
are wired, not only the ones that can fail today, so a future constraint cannot silently
reintroduce the problem.

### Location: all or nothing

A node has no location until its owner picks a tower, and retina-node ships the location as null
rather than defaulting to a plausible site, so every `LocationFormConfig` field is optional. But
the six coordinates (`LOCATION_COORDINATE_FIELDS`) must be all present or all absent.
blah2 derives its whole bistatic solution from them, and a missing one becomes NaN rather than an
error: the radar runs and silently associates nothing, and the form is the only place an owner
finds out. Names are excluded; a position without a label is still a position.
`LocationFormConfig.is_located` reports whether all six are set.

The rule is enforced in `routes/config.py:_location_errors`, not in the model, because it is a
cross-field rule and nodes run Pydantic v1 (no model validators). It returns a single `_form`
message naming the missing coordinates rather than per-field errors. The inputs would highlight
per-field keys if sent; one sentence about the group reads better than up to five boxes repeating
the same complaint. `save_config` adds it with `setdefault`, so a calibration refusal already in
`_form` wins.

### ADS-B source

tar1090's source is one YAML value, `tar1090.adsb_source: "host,port,protocol"`, split into three
boxes by `parse_tar1090_adsb_source`. The three only mean something as a set:

| Boxes filled | `adsblol_fallback` | Result |
| --- | --- | --- |
| All three | any | Valid. |
| None | on | Valid: tar1090 is fed from adsb.lol through the tar1090 proxy. |
| None | off | Error on each box: a source is required unless the fallback is on. |
| Some | any | Error on each empty box. A partial set joins into a malformed `"host,,"` that tar1090 accepts and then never connects on. |

`routes/config.py:_adsb_source_errors` enforces this. It is not a model validator because a
model-level error carries no field name, so the banner would appear with nothing highlighted.

An emptied source is written as `adsb_source: ""`, not omitted. `default.yml` ships a source of its
own, so dropping the key would let the next merge put the default straight back and silently undo
the clearing. `compute_user_overrides` still discards the `""` when it matches what is already
merged.

The center frequency is held to the RSPduo's tuning range, 1 kHz to 2 GHz (`FC_MIN_HZ`, `FC_MAX_HZ`
in `config_schema.py`). The box carries the same `min` and `max`, but the server check is the one
that counts: before it, a zero or negative frequency posted past the browser was saved.

## Save and apply

```
Apply changes (submit)
  -> [mode changed?] POST /api/mode, then form.submit()
  -> POST /config/save          validate, write user.yml, redirect to /config?saved=1
  -> page load sees ?saved=1    POST /config/apply (202), poll /config/apply/status every 1 s
  -> state done                 "Applied successfully!", reload /config
```

### Parsing the posted form

`ConfigManager.parse_flat_form_data` splits `request.form` by prefix (`capture.`, `location.`,
`truth.`, `tar1090.`). Values are typed by their shape, not by the schema:
`true`/`false`/`on` become booleans, strings containing `.` are tried as floats, others as ints,
and anything that fails stays a string. Empty strings are dropped. Unchecked checkboxes are not
posted, so the parser fills `device_dabNotch`, `device_rfNotch`, `truth.enabled` and
`tar1090.adsblol_fallback` with `False` when the rest of their section was posted.

### Override computation

`ConfigManager.compute_user_overrides` walks the submitted section and keeps a value when either:

- it differs from the merged `config.yml` value (floats compared with a 1e-9 tolerance by
  `config_schema.values_differ`), or
- `user.yml` already holds that key with the same value (an existing override is kept, not
  dropped because it now matches the merged config it produced).

A submitted value equal to the merged value, with no existing override, is not written.

`save_config` then rebuilds `user.yml`: top-level keys outside the five form sections are copied
over unchanged, and each form section is replaced by its computed overrides. Keys inside those
sections that the form does not post are not carried over (for `truth`, only `truth.adsb` is
posted). The file is written atomically by `config_schema.save_yaml_file` (temp file, `chmod 644`,
rename).

### Mode switch

The Mode control (Radar, Spectrum, SDRconnect) is staged, not immediate. On submit, if the selected
mode differs from the one `/api/mode` reported on load, the page POSTs `/api/mode` first and only
then calls `form.submit()` (which bypasses the submit handler). On failure the control stays on the
target mode and the message asks the user to press Apply again to retry.

### Apply

`/config/apply` starts the apply on a background thread and returns 202 at once; the page polls
`/config/apply/status` and shows the phase label, the settle countdown, and whether a later change
is queued. Running it off the request is what stops a slow apply (around 45 s, mostly the SDR
settle window) looking like a hang and being re-clicked into a second, colliding
`docker compose` run. In spectrum mode only config-merger runs: blah2 is intentionally stopped and
must not be restarted until the user switches back to radar. See [architecture.md](../architecture.md)
for the apply service.

A staged Mode change counts as one unsaved change. Mode is not a form field, so its script marks
`#modeSegmented` with `data-staged` and fires `owl:mode-staged`, which the counter listens for.

### Guards

| Guard | Where | Why |
| --- | --- | --- |
| Setup Wizard in progress | `routes/config.py:_check_wizard_not_active` redirects every route in the blueprint to `/set-up`, except `/config/apply/status` | The wizard's tower step polls that status. A redirect would hand `fetch()` an HTML page: the request succeeds, `.json()` rejects, and the step re-polls forever with its spinner up and skip button hidden. Matched exactly, not by prefix, because `/config/apply` and `/config/save` mutate and must stay blocked. The same rule applies to `_CALIBRATION_ALLOWED_PREFIXES` in `app.py`. |
| Auto-Calibrate running | `/config/save` and `/developer/processing/save` (form-level error), `/set-up/filters` (409 from `ApplyService.check()`, before it writes) and `ApplyService.request()` (raises `ConfigChangeRefused`, 409) | The save is refused as well as the apply. Guarding only the apply would leave changes in `user.yml` that were never applied, and they would be swept silently into the next merge, including the one `/calibrate/apply` runs after a successful calibration. The apply check lives in `request()` so no future route can skip it. |
| Mender install in progress | `/config/apply` and `/set-up/filters` (before it writes), 409 | The install replaces the compose manifests config-merger runs against, and mender-update's own docker commands are outside the restart lock, so the two can genuinely run at once. The apply would also report success while skipping the restart, since the install sets `mode.txt` to `spectrum`. An install can end in rollback or reboot, so the user is asked to retry rather than having the apply held across it. |
| retina-node missing | `/config/apply`, 400 | Nothing to apply to. |

The page also mirrors the calibration guard: while a run is going, `setConfigLockedOut` disables
Apply changes and the tower preset and remove controls, so the user is not refused after filling in
a form.

### Unsaved changes

The save bar counts inputs whose value differs from a snapshot taken on load. Discard reloads the
page. `window.RetinaConfigForm.adoptSaved(values)` lets other code on the page change fields and
move the snapshot with them; today only Auto-Calibrate uses it (see
[Auto-Calibrate on this page](#auto-calibrate-on-this-page)). The snapshot records the element's
value read back after setting it, so a select that rejects a value is not recorded as holding it.

## Developer mode

Developer tooling ships in every release but stays off unless the node has an empty flag file,
`/data/retina-gui/developer-mode` (`DeviceState.is_developer_mode`). Customers get the same code with
the tooling dormant, so there is no separate developer build or OS image to keep in step.

| | Flag absent (every customer node) | Flag present |
| --- | --- | --- |
| `/config` | Rendered byte for byte as before the tooling existed | Adds a "Developer mode" pill beside the page title, nothing else |
| `/developer/processing/save` | 404, so the server refuses it as well as the page hiding it | Saves the [Processing section](#processing-section) |
| `/tracker` | No Drone display | Adds the [Drone view](tracker.md#drone-view), which draws at the limits the Processing section sets |
| Developer tab | Not drawn in the sub-navigation | A tab after Views, Node and Radar. Everything developer-only is on it |
| `/developer`, `/developer/recorder/*`, `/developer/detections/download` | 404 | The [Developer tab](#developer-tab) |
| `/tracker/approach.json`, and `approach-warning.js` on every page | 404, not loaded | The [approach warning](approach-warning.md) |

- **Who sets it.** Only someone with access to the node: `sudo touch /data/retina-gui/developer-mode`
  over ssh, or the equivalent through Mender. Nothing in the GUI writes it, so an owner cannot turn
  it on. Delete the file to turn it off.
- **When it applies.** It is read on every request, so creating or deleting it takes effect on the
  next page load, with no restart. It lives in `/data`, so it survives OS updates.
- **How the customer pages stay unchanged.** Nothing developer-only is in `config.html` except the
  pill, which reads the `developer_mode` value `app.py` injects into every template. The tooling is
  in `developer.html`, whose routes are 404 without the flag.
- **Tests.** `tests/test_developer_mode.py` covers both states and switching without a restart.
  `tests/test_config_layout.py` checks the page layout in both modes.

## Developer tab

`routes/developer.py`, `templates/developer.html`. A page for tooling that is not part of the customer
product, and the one place developer mode adds anything. It has three groups: **Drone Testing**, with
[Detection profiles](#detection-profiles), the [Processing section](#processing-section) and the
switch for the [approach warning](approach-warning.md); **Data**, with the
[Detections download](#detections-download); and **Recording**, with the raw signal recorder.

retina-gui records nothing itself. The `iq-recorder` service in the retina-node drone dev build does,
and serves its own page on port 8091, LAN only. The tab is a thin same-origin front for it:

| Route | Sends to the recorder |
| --- | --- |
| `GET /developer/recorder/status` | `GET /status` |
| `POST /developer/recorder/start` (`minutes`: a number or `"max"`, `delay`) | `POST /start` |
| `POST /developer/recorder/cancel` | `POST /cancel` |
| `POST /developer/recorder/delete` (`name`) | `POST /delete` |

Why a front rather than a link to port 8091: the button then works on every pathway the Tracker does,
including the owner pathway where that port is not reachable, and the posts sit behind retina-gui's
CSRF protection. Every action answers with the recorder's status afterwards, so a refusal (not enough
free space, an update in progress) is read from `refusals` rather than from an HTTP code. A recorder
that is not installed or not running is reported in the page, not raised.

**Start recording** sends `minutes: "max"`: the recorder works out the longest recording the free
space allows and reports it as `max_minutes_now`, which the page shows before the button is pressed.
All the safety rules (free-space floors, record once, stop for an update) are the recorder's own and
are not repeated here. A recording name is checked here as well as there, because it becomes part
of a path.

A recording is named `rec-<node id>-<UTC time>`, so that two nodes started in the same second do
not make the same name. The recorder's container cannot see the node's identity file, so
`/developer/recorder/start` hands it this node's id (`node`, letters and digits only) with every
start. A recorder that predates this ignores it and names the recording `rec-<UTC time>`; both forms
are accepted here. A download of a recording whose own name has no node id is saved as
`rec-<node id>-<UTC time>.tar` all the same (`_download_name`); the folder inside the tar keeps the
name the recorder gave it. A node with no id sends none and changes no name.

## Processing section

The Processing section, in the Drone Testing group of the [Developer tab](#developer-tab) and so only in
[developer mode](#developer-mode), exposes the settings that
decide what blah2 reports, so a test engineer can tune detection without editing YAML. What each
setting does in blah2, and the measurements behind the copy, are in blah2-arm's
`config/README.md`. `save.*` is deliberately not exposed. The Tracker's
[Drone view](tracker.md#drone-view) draws at the limits set here, so the effect of a change can be
seen there.

| Field | `process` path | Editable |
| --- | --- | --- |
| Minimum Doppler | `detection.minDoppler` | yes |
| Maximum Reported Doppler | `detection.maxReportedDoppler` | yes, optional |
| Minimum Delay | `detection.minDelay` | yes |
| Maximum Delay | `ambiguity.delayMax` | yes |
| False Alarm Probability | `detection.pfa` | yes |
| Training Cells, Guard Cells | `detection.nTrain`, `detection.nGuard` | yes |
| Merge Distance | `detection.nCentroid` | yes |
| Doppler Window | `ambiguity.dopplerWindow` | yes, optional |
| Clutter Filter | `clutter.enable` | yes |
| Doppler Span Minimum and Maximum | `ambiguity.dopplerMin`, `ambiguity.dopplerMax` | no |
| Integration Time | `data.cpi` | no |
| Clutter Filter Extent | `clutter.delayMax` | no |

`PROCESSING_EDITABLE_FIELDS` and `PROCESSING_READONLY_FIELDS` in `config_schema.py` hold the paths.

**Read-only fields.** Each one's description says why it is fixed. The Doppler span is fleet
policy (retina-node's merger drops a `user.yml` override), and narrowing it folds fast targets
back in as fake slow ones; Maximum Reported Doppler is the safe way to limit Doppler. `cpi` is
fixed because the clutter filter's FFT length is tuned for 0.5 s. They post through hidden inputs
like any read-only field, but the save never writes them.

**Optional fields.** `maxReportedDoppler` and `dopplerWindow` are newer blah2 keys. On a node whose
`default.yml` predates them they show empty, and an empty value is not written: blah2 then tests
every Doppler row and uses no window, as it did before the keys existed.

**Its own form and route.** It posts to `/developer/processing/save` (`routes/developer.py`) with
its own Save and apply button, which stays disabled until a field in the section changes (or after
a rejected save, whose values are not what is saved). The route refuses before it writes: 404
outside developer mode, to `/set-up` while the setup wizard is in progress, and a form-level error
while Auto-Calibrate or a software update is running or `ApplyService.check()` refuses. A saved
change redirects to `/developer?saved=1`, where the page starts `/config/apply` once and shows its
progress beside the button. The page has no Tower or Capture fields, so the centre frequency and
sample rate the readouts need come from the merged config in two hidden inputs that are not posted.

**Saving.** `ConfigManager.parse_processing_form` reads the `process.` fields. Unlike
`parse_flat_form_data` it tries int and then float for every number, so a pfa written `1e-05` is a
number rather than a string. The values go through `ProcessingFormConfig`, then
`compute_user_overrides` as for the other sections. `merge_processing_overrides` then rebuilds
`user.yml`'s `process` section: keys the section does not edit (most of a first-boot copy of
`default.yml`, such as `cpi` or `clutter.delayMin`) are kept, and each edited key is replaced by its
override or removed. Other top-level sections are untouched.

**Cross-field rules**, in `routes/config.py:_processing_errors`:

| Rule | Why |
| --- | --- |
| Maximum Reported Doppler at least Minimum Doppler | blah2 checks this at startup and refuses to run otherwise. |
| Minimum Delay below Maximum Delay | Otherwise no delay is tested at all. |

**Readouts.** Every number field except the fixed ones has a line under it that a script fills in
with the value in physical units, recomputed as fields change. They read the center frequency and
sample rate from the Tower and Capture sections, so they follow unsaved edits there too.

| Field | Readout |
| --- | --- |
| Minimum Doppler | The slowest Doppler row tested (rows sit on whole 1/cpi bins), as m/s of bistatic range rate, and half that as the slowest target that can ever be detected |
| Maximum Reported Doppler | As m/s, or that it limits nothing at or beyond the span |
| Minimum Delay | As metres of bistatic range, and half that as the distance from the receiver inside which a target is hidden in every direction |
| Maximum Delay | As km of bistatic range |
| False Alarm Probability | Expected false alarms per CPI: Doppler rows tested × delays tested × pfa |
| Training Cells | The CA-CFAR threshold above the local noise, 10·log10(N(pfa^(-1/N) - 1)) with N = 2 × Training Cells |
| Guard Cells, Merge Distance | As metres, and Hz for Merge Distance |

## Detection profiles

Above the Processing section on the Developer tab: three buttons (Drone, Plane, All-round) and a
table of what each sets. A profile is a named set of Processing values, `DETECTION_PROFILES` in
`routes/developer.py`, which is the one place to change a value; the table and the script are both
drawn from it.

- **A button only fills the form.** It writes the profile's values into the Processing fields and
  nothing reaches the node until Save and apply, so a profile goes through the same validation,
  guards and single apply as a hand edit, and can be adjusted before saving.
- **Which profile is in force** is worked out in the page by comparing the fields with each
  profile, so a hand-edited node reads as custom. Nothing is stored about the choice.
- **What a profile leaves alone:** Training Cells, Guard Cells, the Clutter Filter and the fixed
  fields. Integration Time is listed as fixed for all three until CPI testing gives per-profile
  values; it then needs `data.cpi` to become writable here and in retina-node's merger.
- **The values are starting points**, chosen from what each field's readout says, not yet tuned
  against flights. Plane is the released settings.

`tests/test_developer_tab.py` checks every profile passes `ProcessingFormConfig` and the cross-field
rules.

## Detections download

The Data group of the [Developer tab](#developer-tab). `GET /developer/detections/download?window=`
(`routes/developer.py`) returns the tracker sidecar's record for that many seconds as a JSON file:
5 min, 15 min, 1 h or the 4 h the node holds, clamped like the Tracker's
[View window](tracker.md#view-window). 404 outside developer mode. It is not on the Tracker page.

The file is a header (`format`, `version`, `node_id`, `exported_at`, `requested_window_s`, `units`,
and `settings` with the capture frequency and sample rate and the whole `process` section in
force) followed by `snapshot`, the sidecar's first stream message spliced in byte for byte rather
than re-encoded. The page fetches it rather than linking to it, so a tracker that cannot answer
(502) is reported in the page. An apply restarts the radar and empties the record, so the page
says to download first. It writes nothing on the node.

## Tower presets

The Cached Towers section offers the towers cached by the setup wizard's search (`towers-cache.json`, read
through `device_state.get_towers_cache`). Two different save models share the section:

- **Picking a preset** only fills form fields: `location.tx_name` (callsign, else name),
  `location.tx_latitude`, `location.tx_longitude`, `location.tx_altitude`, and `capture.fc`
  (the tower's MHz times 1e6, rounded). Nothing is saved until Apply changes, like any other edit.
  The receiver position is not touched. On save, a changed `fc` also moves `fs` and both notches
  to suit its band, except any of them the owner changed in the same save (`_follow_band` in
  `routes/config.py`). This applies to a hand-typed `fc` too. See
  [Capture settings follow the band](towers.md#capture-settings-follow-the-band).
- **Add tower / Remove** edit the cache file immediately, via `/towers/cache/add` and
  `/towers/cache/remove`, like SSH keys. The response carries the new list and `renderTowers`
  rebuilds the dropdown and list without a reload. Remove takes the tower's position in the list.

The manage list highlights the row whose latitude, longitude (within 1e-5) and frequency match the
current transmitter fields. It updates on preset picks, hand edits and add/remove, since
`setField` fires the same `input` events a hand edit does.

## Signal peak meter

The Capture section shows a live peak level for each tuner (Reference / A, Surveillance / B),
polled every second from `/config/rf-status`. That route returns blah2's `/capture/rf-status`
(the peaks), plus the overload flags and onset counts from `/capture/overload-status` while they
are fresh (see [Overload indicator](#overload-indicator)). blah2_api keeps the two on separate
endpoints; the meter is the one consumer that needs both, so the route merges them.

- Scale -60 to 0 dBFS in 24 segments; 0 dBFS is saturated.
- PPM-style ballistics: instant attack up to a louder report, decay at 14 dB/s toward a quieter one.
  The raw value is the latest report, not a running maximum, so there is something to decay toward.
- blah2 clamps the peak to at least one sample before taking log10, so a device that delivered no
  samples reads as 20*log10(1/32767), about -90.3 dBFS. A real front end's thermal noise never gets
  that low, so anything at or below -89 dBFS is treated as no data.
- Missing data alone is not an alarm: blah2 is stopped on purpose in spectrum and SDRconnect modes,
  and a dropped poll or container restart is normal. The meter shows "no signal" only when
  `/api/mode` says radar and data has been missing for 4 s or more (for example a hung SDRplay
  service or an unplugged SDR). The mode is only fetched while data is missing.

### Overload indicator

A tuner's value reads **overload** in red, in place of its dBFS figure, while either holds:

- its overload flag has stayed set for 3 s (`OVERLOAD_HOLD_MS`), so a momentary clip does not
  flicker the label, or
- the tuner has had 3 or more overload onsets within the last 60 s (`CLIP_ONSETS`,
  `CLIP_WINDOW_MS`). The RSPduo clips and recovers faster than the flag can be sampled: a whole
  episode can pass with every reading of the flag false, and only blah2's onset count shows it.

How the onsets are tallied:

- Each poll adds the rise in the tuner's onset count since the previous poll, so a single poll
  where the count jumped by 3 is enough.
- The first poll after the page loads is the baseline. Onsets from before the page was opened do
  not count, however many blah2 has recorded.
- A drop in the count is a restarted blah2 counting from 0 again, and is taken as a new baseline.
- A blah2 that does not report counts (older than the onset counters) leaves only the flag rule.

When it clears: on the flag rule, as soon as the flag drops. On the onset rule, once fewer than 3
onsets remain inside the last 60 s, so the label can stay up to a minute after the last clip. That
is deliberate: a radar clipping every few seconds is overloaded, even though every individual
reading between clips looks clean. The ladder itself still shows the peak level throughout.

The flag comes from the SDRplay API's own overload detector, separate from the peak. They usually
agree: measured on a test node with a strong tower and the DAB notch off, the overloaded tuner's
peak sat at about -2 dBFS. But the flag is the authoritative signal, so the label does not wait
for the peak to reach the top of the scale.

`/config/rf-status` only passes the overload state through while blah2_api received it within the
last 10 s (`OVERLOAD_STALE_MS` in `routes/config.py`). blah2 re-posts it at least every 2 s, so an
older state means blah2 has stopped, and a last-known "overloaded" must not keep showing. It skips
the overload lookup altogether when there are no peaks, since the meter is then on its no-signal
path.

### Overload help

While either tuner reads as overloaded, a yellow box under the meter says which input is clipping
("the Reference input (Tuner A)", "the Surveillance input (Tuner B)" or "both inputs") and what to
do: run Quick Calibrate to find the most sensitive settings that do not overload, or restart on
the safest settings to stop it straight away. It shows and hides with the meter's label, by the
rules in [Overload indicator](#overload-indicator). Its **Quick Calibrate** button opens the
same run as the button above it, and **Use safe settings** behaves as in
[No-signal help](#no-signal-help). It stays hidden while a calibration or an apply runs: a
calibration overloads the radio on purpose while it searches, and an apply restarts it.

Why the page needs this: until blah2-arm#79, an overload while blah2 applied its start-up gains,
or during a live retune onto a strong tower, deadlocked the SDRplay API. blah2 exited, the
service hung, and the meter showed "no signal", so the No-signal help was in practice the overload
help. blah2 now acknowledges overloads outside the API's event callback, so an overloaded radio
keeps streaming. Without this box it would run clipped, with degraded detections, and nothing on
the page would prompt the owner to act.

### No-signal help

When "no signal" has lasted 60 s, a yellow box under the meter tells the owner what to do: check
the USB cable, restart the radar, and if there is still no signal, restart on the safest settings
and then run Quick Calibrate once a signal is back. If nothing helps, contact support.

- **Restart radar** reloads the page with `?saved=1`, which runs the page's normal
  [apply](#apply) on the saved settings: config-merger, stopping blah2, a forced `sdrplay_apiService`
  restart, the settle window and a container recreate, with progress on the Apply button. If the page has
  unsaved changes, it asks first, because the reload discards them.
- **Use safe settings** sets both gain reductions to 59 and the LNA state to 9
  (`calibrator.GAIN_REDUCTION_MAX` and `LNA_STATE_MAX`, which the page script mirrors in
  `SAFE_SETTINGS`) and submits the form, so it takes the normal [save and apply](#save-and-apply)
  path. If the page already has unsaved changes, it asks first, because they are submitted with it.

Why it says this and not something more specific:

- **"No signal" cannot say why.** Once blah2 stops delivering samples, an unplugged USB cable, a
  hung SDRplay service and a blah2 that failed for some other reason look the same from here.
- **A restart comes before safe settings.** The usual cause of a hung service is now something
  other than overload, and the apply's forced service restart and settle clear it. The cron
  watchdog restarts the stack every 5 minutes while blah2 crash-loops, but without a settle window,
  so a restart from this page is still worth trying.
- **Safe settings are still the next step.** A node on a blah2 older than blah2-arm#79 still goes
  down when it overloads at start-up, and restarts on the same tuning go down again. Restarting on
  59/59/9 removes overload as a cause. The LNA state matters most: a node near a strong tower can
  overload at 59/59 with a sensitive LNA state.
- **The safe settings are almost deaf.** That is why Quick Calibrate follows.
- **It waits 60 s and stays hidden while a calibration or an apply runs**, because each of those
  restarts the radar and shows "no signal" for 30-60 s. `/calibrate/status` and
  `/config/apply/status` are only fetched once the minute has passed, not on every poll.

## Auto-Calibrate on this page

The Capture section has two buttons, deliberately separate because they answer different questions
and take very different times:

| Button | Run | Time |
| --- | --- | --- |
| Auto-Calibrate | Searches towers and gain until a confirmed track appears (`{mode: "track"}`) | about 10 min |
| Quick Calibrate | Current tower only: find the best gain, then soak 45 s to check it holds without overloading. No aircraft needed. Posts `RetinaCalibrate.QUICK_RUN`, the same object the setup wizard posts, so the two stay the same run. | about 4 min |

The Quick Calibrate prompt offers no mode choice, since the run never confirms anything, and says
plainly that its tuning was never checked against a real aircraft. The ADS-B verified mode is
benched, not removed: its radio button is commented out and `/calibrate/start` rejects
`mode: "adsb"` with a 409, so it is not only hidden in the UI.

Vocabulary and interpretation shared with the wizard (phase labels, `diagnose`, `updateWarning`,
`soakSummary`, `towerNotes`) live in `static/calibrate.js`. Page-side behaviour:

- **Reattaching.** A run is a background thread on the node and outlives the page. On load, and
  whenever either button is opened, the page checks `/calibrate/status` and attaches to a running
  run (started by the other button, another tab, or the wizard) instead of offering Start, which
  would only earn a 409. Before this, refreshing left a run going with no way to see or cancel it.
  The modal title and mode line follow the run's own `skip_confirmation`, not the button pressed,
  so a quick run is never labelled as one that will wait for a track.
- **Leaving.** A `beforeunload` prompt fires while a run is going. Leaving does not stop it, but
  people assume it does, and a run holds the SDR and blocks config changes for its whole budget.
- **Deployments.** A deployment warning is shown as soon as one starts, not after the run has died
  of it, and leads the failure report, because a deployment restarting the radar explains the
  per-tower failures better than the tuning or the sky does.
- **Quick run results.** A quick run ends in state `failed` by design (there is nothing to confirm).
  It still resolved tuning and proved it holds, so it is shown as "Tuning resolved", not
  "No calibration found", and the "Closest attempt" advice is suppressed.
- **Failure diagnosis.** A run's own message assumes the towers were watched. When they were not
  (tuning never reached the device, the operating point kept clipping, time ran out mid-search),
  "no aircraft was overhead" is wrong, so the page adds `diagnose(history)`, what the engine
  determined per tower.
- **Fallback.** A run that found no track still resolved an operating point the descent proved the
  device tolerates, and the radar is running on it, but only until the next restart unless it is
  written to config. The modal saves it automatically, just as for a confirmed result. This is
  separate from "Closest attempt", which is informational and may name a different tower.
- **Cancel appears once the run exists.** While `/calibrate/start` is in flight, which a node that
  does not answer can stretch to seconds, there is no Cancel button. A cancel sent then would be lost,
  because starting a run clears the cancel flag.
- **Other nodes' towers.** `towerNotes(status)` lists the towers an Auto-Calibrate left out because
  another node uses them, and the nodes that could not be checked, during the run and with its
  result. See
  [Towers in use by other nodes](auto-calibrate.md#towers-in-use-by-other-nodes).
- **Saving.** A finished run with tuning (a confirmed result or the fallback) is saved without
  asking. `saveAutomatically` POSTs `/calibrate/apply` once per run (keyed on the run's
  `started_at`), which writes `user.yml` synchronously and queues the merge and restart on the
  shared apply queue. Progress shows under the result (`calSaveStatus`) while it polls
  `/config/apply/status`. There used to be a "Persist to config" button, but it read as optional
  when leaving the tuning unsaved only meant the next restart threw the run away. A failed save
  says the radar is running with the tuning until it next restarts. Cancelled runs have no tuning
  (see `RetinaCalibrate.tuningOf`), so they save nothing.

### Adopting the persisted values

The Capture and Tower fields were rendered from `config.yml` before the run, so after a save
they show the old tuning. That is not only confusing (a user saw the calibrated gains in the modal
and the old ones in the form), it is destructive: Save posts every field. Before the merge finishes,
`config.yml` still holds the old values, so the stale submission matches it and
`compute_user_overrides` drops the calibration's override from `user.yml`; after the merge, the stale
values differ and overwrite it. Either way one Save undoes the calibration.

So as soon as `/calibrate/apply` answers, `adoptPersisted` calls `RetinaConfigForm.adoptSaved` with
`fc`, both gain reductions, LNA state and bandwidth number, and, only when the run moved to a
different tower, the four transmitter fields. Without the transmitter fields in that case, `fc` alone
would leave the page and blah2's geometry describing the wrong transmitter. Both halves of
`adoptSaved` matter: the fields change, and the unsaved-changes baseline moves with them so the
save bar does not claim changes that are already on disk.

## Administration sections

Everything that is not a radar field saves on its own endpoint, immediately, rather than waiting
for Apply changes. Mode is the exception: it posts to `/sdr/mode`, but the page stages the choice
and sends it as part of the Apply changes flow, so a mode switch and a config change are applied
together. Mode and SSH Access are on Radar Settings; the rest are Node Settings (see
[Two pages](#two-pages) and [Page layout](#page-layout)); what they share is how they save.

| Section | Group | Endpoint | Notes |
| --- | --- | --- | --- |
| Identifiers | Node | `POST /node-name/apply` | Its button is Apply: see [Applying a rename](#applying-a-rename). |
| Node Claim | Node | `POST /set-up/claim` | The owner's one email: it claims the node and is how we reach them. |
| How We Reach You | Node | `POST /set-up/contact` | Optional name and phone. No email, see [One email](#one-email). |
| Network | Node | (page script) | Status, scan, manual entry, connect. |
| SSH Access | Other | `POST /ssh-keys`, `/ssh-keys/delete` | Form posts that redirect back to `/config`. |
| Setup Wizard | Other | link to `/set-up` | |
| Tutorial | Other | link to `/tutorial` | Runs the guided tutorial alone. See [tutorial.md](tutorial.md). |
| Cloud Services | Support | (page script) | Disabling also switches off Remote Support. |
| Remote Support | Support | `/remote-access/toggle`, `/remote-access/shell` | Two independent toggles. |

The Remote Support, contact and claim template variables come from the blueprint's context
processor `_remote_access_context`, not from each `render_template` call. `config.html` has two
render points (`/config` and the validation-error branch of `/config/save`), and passing the same
arguments by hand is how the second one once shipped without them. A context processor cannot drift
when a third render point appears.

### Identifiers

The section an owner goes to for "what is this node called": its name, its address, and the two
identifiers it is known by. Only the name can be changed.

The node name is only a label. The fleet page shows it on the node's card instead of the
`ret<node_id>` identifier, and it reaches other nodes through the DNS-SD TXT record. Nothing
addresses the node by it, so a rename cannot break a bookmark or an SSH config. The setup
wizard's "Name your node" step posts to the same `/node-name` route, which is the one config
route the wizard's redirect lets through while setup is in progress (see
[setup-wizard.md](setup-wizard.md#name-your-node)).

#### Applying a rename

The Name row's button is Apply, not Save, and posts to `/node-name/apply`. The name is in two
places: the node's own label, and `location.rx.name` in the radar config (see
[Receiver name](#receiver-name)), which the Home page's heading and everything downstream of the
running config read. A plain save left the second on the old name until the next Apply changes,
which is on the other tab. Apply does both:

1. Validates the name.
2. Works out whether the running config would name the receiver differently
   (`_receiver_name_change`). Only a node with retina-node installed and a complete location has
   a receiver to name; any other node just saves the label.
3. If an apply is needed, refuses before writing anything, on the same two checks
   `/config/apply` makes: `device_state.is_any_update_in_progress()` and `ApplyService.check()`.
   A refusal leaves the old name everywhere and says why.
4. Saves the label, writes `location.rx.name` to `user.yml` through `compute_user_overrides`
   (nothing else in `user.yml` changes), and calls `ApplyService.request()` once.

The page then polls `/config/apply/status` and keeps the button off until the apply ends, so a
second press cannot queue a second restart. The row's help text says the radar restarts for about
a minute. A name the radar already has restarts nothing.

`/node-name` itself is unchanged and is still what the setup wizard posts to: mid-wizard there is
no location yet, and the tower step writes the receiver name when there is. `/node-name/apply` is
not in `_WIZARD_ALLOWED_PATHS`, so it redirects to the wizard like the rest of Configuration.

The address shown is the node's own `http://<node_id>.local`, deliberately not `owl.local`: that
name is answered by every node on the network at once, so checking it proves only that some node is
reachable, and on a network with more than one node it leads to the fleet list instead.

The two identifiers are shown together because owners meet both and need telling apart:

| Shown as | Value | Where it comes from |
| --- | --- | --- |
| Node local identifier | `ret<8 hex>`, the `node_id` | The board's serial, through Mender's device identity. Fixed for the life of the board. It is the name in the node's address and what the node is listed by until it is named. |
| Node server identifier | The `node_ref` | Assigned by the server when the node registers, and learned only through retina-telemetry's status document (see [device-state-and-telemetry.md](device-state-and-telemetry.md#node-reference-cache)). It is what finds the node's data on the server's views. |

`_remote_access_context` passes the second as `server_node_ref`. It is `None` on a node that has
not registered yet and on one without the telemetry package, and the page then says it has not been
assigned rather than leaving the row blank. This is the same value the Home page's Telemetry card
shows.

### Remote Support

- `remote_host` is derived as `<node_id>.<REMOTE_ACCESS_DOMAIN>`, not reported, so the page can name
  the address before anything has provisioned it.
- `remote_tunnel` comes from systemd (`remote_access.tunnel_status`). Nothing on the node is told
  whether provisioning worked, so whether the connector is up is the honest answer to "is it
  reachable". After enabling, the page gives no time estimate: that depends on node-infra's
  scheduling, which the node knows nothing about.
- `shell_enforced` is read back from mender-connect's own config, not from what was recorded. The two
  can disagree (a failed enforcement, a hand-edited config), and the page would otherwise show a
  choice the node is not honouring. `None` means the config could not be read. After a toggle, the
  response can be trusted as is: the route enforces before it records and errors if enforcement
  failed.
- The two toggles drive separate endpoints, each reverting itself on failure, and are deliberately
  not linked: the point of two settings is that changing one says nothing about the other.
- The setup wizard's contact step carries the same two switches, posting to the same routes
  (see [setup-wizard.md](setup-wizard.md#remote-support)), so a node arrives on this page with
  whatever its owner chose during setup.

### How We Reach You

How support reaches the owner: who to ask for, and a phone number for when email cannot reach them.
It has no email box. The owner's one email is Node Claim's (see [One email](#one-email)), so the
section sits directly below Node Claim, in the Node group, rather than in Support beside Remote
Support where it began. It is its own section because it is about a person rather than the radar,
and because the `name`/`desc`/`help` classes it used inside Remote Support are only styled within a
`toggle-row`, so it rendered as unstyled text there.

`ContactFormConfig` is optional and nullable throughout, and empty is the steady state: a node with
nothing to report never calls the contact endpoint. Nothing in it is verified, identifies anyone to
the server, or grants an account. It exists so that a fault support can see and the owner cannot
has somewhere to go. An owner who skips the step and one who clears every box mean the same thing
(`is_empty`). When every box is empty the endpoint removes the record (`stored: false`), and the
page says "Details removed", not "Saved".

It is deliberately kept out of the file holding the three agreement records. Those are versioned
acceptances neither end may invent, and retina-telemetry refuses to register without all three; a
mutable optional document beside them would let a malformed contact stop a node registering.

`country` is ISO 3166-1 alpha-2 and belongs to the phone number, not the owner (the server added it
to record which country a contact's phone number is in). Asking it as "where do you live" would put
a wrong answer against a real person.

The length caps (`CONTACT_NAME_MAX_LENGTH` 64, `CONTACT_PHONE_MAX_LENGTH` 32) are copied from the
node-ingest spec's `NodeContact`. Past one of
them retina-telemetry cannot build the payload, so the whole document is refused and the owner is
unreachable. They move only when the spec does.

### One email

The owner gives one email address, and it does two jobs: it claims the node, and it is how we
contact them about it. It is the Node Claim address. How We Reach You and the wizard's contact step
have no email box, and the wizard asks for it once, on its last step (see
[setup-wizard.md](setup-wizard.md#your-email)).

Earlier builds asked twice: a contact email that granted nothing, and a separate claim address. An
owner had to give the same address twice, and an owner who skipped the claim step could only claim
the node by finding Node Claim on this page or re-running the wizard.

The two stay apart on the wire. The server keeps the claim (`/v1/nodes/claim`) and the site contact
(`/v1/nodes/contact`) as separate resources, because one binds the node and the other grants
nothing, and its design note leaves it to the node's UI to ask once. So this is a retina-gui change
only:

- `CONTACT_FIELDS` and `ContactFormConfig` have no `email`. `/set-up/contact` ignores one if it is
  posted (a tab opened on the previous build still sends it), and never copies it into the claim,
  because a claim write mails a link and only the owner's press may ask for that.
- The contact document stops carrying an email. One stored by an older build is not shown and is
  dropped at the next save of How We Reach You, since `/set-up/contact` replaces the document whole.
  Until then the server's site contact keeps it, which is harmless: it is the owner's own address.
- The server's admin page shows the owner email only once a link has been opened. Support finding
  the address of a node whose link is still pending needs the server to show the claim address
  there.

### Node Claim

The owner's one email (see [One email](#one-email)). The server mails the address a link, and
opening it binds the node to the account behind that address. A wrong value mails a stranger a link
that hands them somebody's node. `ClaimFormConfig` lives in a file of its own, apart from the
contact document, because the claim is the part that binds.

- `CLAIM_EMAIL_MAX_LENGTH` (255) is copied from `NodeClaimRequest.email` in the spec, for the same
  reason as the contact caps.
- `CLAIM_EMAIL_PATTERN` is deliberately thin (one `@`, something either side, no whitespace), no
  stricter than the server. Nothing can verify the address before the link is clicked; the check
  exists so a mistyped address is caught in the box rather than by waiting for a link that never
  arrives. It is applied in `routes/setup.py` (see [Pydantic v1 and v2](#pydantic-v1-and-v2)).
- The claim state belongs to retina-telemetry, the only thing on the node that talks to the server,
  and is read from its status document (`telemetry_status.read()`, as the home page does). `claim`
  is the address stored here; `claim_state` is what the server has done with it. They disagree for
  as long as it takes retina-telemetry to notice a change and be answered. When the telemetry
  service is not running or predates the claim, the section says it cannot tell rather than
  guessing.
- There is one button, Send link, and every press asks for a link. Nothing is claimed from the page:
  retina-telemetry reads the file on its next pass (within a minute) and decides between an offer
  and a resend. A separate Save could store an address the node already held without anyone seeing
  the press, which after a release meant nothing was mailed. See
  `device_state.save_telemetry_claim`.
- Send link is disabled while the node is owned: a resend is refused there, and a new address would
  be offering somebody else's node.
- `unclaimed` with an address on file is what a declined or expired link leaves. Nothing more
  arrives unless the owner asks again.

## See also

- [towers.md](towers.md): tower search, the tower cache and `/towers/select`.
- [auto-calibrate.md](auto-calibrate.md): the calibration engine behind the Capture buttons.
- [remote-access.md](remote-access.md): the remote support toggles, remote shell and SSH keys.
- [fleet-and-naming.md](fleet-and-naming.md): node names and addresses.
- [setup-wizard.md](setup-wizard.md): the wizard, which shares the contact, claim and calibrate endpoints.
