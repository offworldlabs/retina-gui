# Tower finder

A passive radar node needs a broadcast transmitter to illuminate its sky. retina-gui does not
know where the towers are: it proxies the external tower-finder service, which ranks nearby
towers for a receiver position (by measured signal match when the node supplies an RF scan, by
geography otherwise). The setup wizard uses these routes to search, geocode an address and
prefill altitude; the best few results are cached on the node and reused as the Tower preset
picker on `/config` and as Auto-Calibrate's alternate-tower list.

## Where it lives

| File | Role |
| --- | --- |
| [src/routes/towers.py](../../src/routes/towers.py) | The `/towers` blueprint: search, geocode, elevation, cache add/remove, the retina-spectrum SSE proxy, and `select` (save RX + TX location and queue an apply). |
| [src/device_state.py](../../src/device_state.py) | `save_towers_cache`, `add_tower_to_cache`, `remove_tower_from_cache`, `get_towers_cache`: the `towers-cache.json` file under the data dir. |
| [src/services.py](../../src/services.py) | `TOWER_FINDER_URL` and `RETINA_SPECTRUM_URL`, both overridable by environment variable. |
| [src/config_schema.py](../../src/config_schema.py) | `TX_NAME_MAX_LENGTH` and `LocationFormConfig`, which validate what `select` saves, and `band_capture_settings`, the sample rate and notches for a frequency. See [Capture settings follow the band](#capture-settings-follow-the-band). |
| [static/setup.js](../../static/setup.js) | The wizard's location step: RF scan, address lookup, elevation prefill, search, map/table, and the final `select`. |
| [templates/config.html](../../templates/config.html) | The Tower preset picker and the manage list (add/remove). |
| [src/routes/calibrate.py](../../src/routes/calibrate.py) | Reads the same cache as Auto-Calibrate's alternate towers. See [auto-calibrate.md](auto-calibrate.md). |

## Routes

| Route | Method | Upstream | Notes |
| --- | --- | --- | --- |
| `/towers/search` | POST | tower-finder `/api/towers` | Caches the best results. 90 s timeout. |
| `/towers/geocode` | POST | tower-finder `/api/geocode` | Address to coordinates. Passes 404 and 503 through. |
| `/towers/elevation` | GET | tower-finder `/api/elevation` | Advisory altitude prefill. |
| `/towers/cache/add` | POST | none | Manual tower into the cache. |
| `/towers/cache/remove` | POST | none | Remove a cached tower by index. |
| `/towers/cache/set` | POST | none | Replace the cache with the towers the wizard's owner ticked. |
| `/towers/spectrum/events` | GET (SSE) | retina-spectrum `/api/events` | Byte-for-byte stream proxy for the wizard's RF scan. |
| `/towers/select` | POST | none | Save location and centre frequency, then queue an apply. |

## Tower search

`search()` takes `lat` and `lon` (both required) plus optional `radius_km`, `limit` and `source`.

- **With `measurements`** (the wizard's RF scan results, collected over `/towers/spectrum/events`)
  it POSTs to the tower-finder so towers can be ranked by signal match rather than geography
  alone.
- **Without** it GETs the same endpoint, and additionally forwards `altitude` and `frequencies`
  as query parameters.

The response is returned to the browser unchanged, so the wizard's map and table can show
every tower the service found. Separately, the towers are screened (see
[Screening cached towers](#screening-cached-towers)) and up to `MAX_CACHED_TOWERS` (5) are
written to the cache (see [Which towers are kept by default](#which-towers-are-kept-by-default)),
unless the request carries `cache: false`. The cache only backs a dropdown and a manage list,
which stay usable only when short. A failed cache write is logged and does not fail the search.

`limit` is passed through. The wizard sends 200, the most the service returns, so its list is
every tower in range; a caller that sends none gets the service's default slice.

The wizard's tower step always sends `cache: false`: it owns the list it keeps and saves it
through `/towers/cache/set` (see [Choosing what to cache](#choosing-what-to-cache)). Caching on
every search threw away the owner's picks whenever the page searched again, which it does on
"Show every tower near you", on going back to the swept list, and on a reload; that was found
on a test node. The default stays on for any other caller, including a wizard page that was
loaded before an update.

Note what the service does with `measurements`: it returns only the towers the sweep measured
and drops the rest before ranking (its `process_and_rank`, the `measured` filter). A tower the
sweep did not reach is not in the response at all, which is why the wizard offers a second,
location-only search. See
[setup-wizard.md](setup-wizard.md#towers-the-sweep-did-not-measure).

## Which towers are kept by default

`_default_cached()` picks what a search caches by itself, and the wizard's `defaultKeep` in
`setup.js` picks what starts ticked there. They are one rule in two places:

- the highest-ranked towers rated **Good** (detect area of `DEFAULT_KEEP_GOOD_AREA_KM2`, 2,000
  km², or more), in the service's order;
- then towers **Worth testing** (`DEFAULT_KEEP_TESTING_AREA_KM2`, 500 km², up to 2,000) if there
  are fewer than `MAX_CACHED_TOWERS` Good ones;
- never a tower below that.

It was the first five by rank. The service spreads its rank across sites, so a tower it ranks
near the top can still have almost no detect area, and Auto-Calibrate tries the cached towers
as its alternates: each weak one cost it a pass. If no tower reaches 500 km², the search still
saves, with an empty list, so that the cache's `lat` and `lon` move to the new search: `/set-up`
resumes a reloaded search from them (see
[setup-wizard.md](setup-wizard.md#rehydrating-the-tower-search)). Leaving the old file in place
sent a reloaded search, and the tower save after it, to the previous site. With an empty list a
full Auto-Calibrate falls back to its live geography lookup, which has no tier filter, so at a
site where every tower is weak it tries weak ones; there is nothing better to try. A search
that finds no towers at all saves nothing here, a rule kept from before the wizard owned the
list. The wizard does save its position, with the hand-added towers only (see
[setup-wizard.md](setup-wizard.md#cached-towers)). A service that sends no detect area for any
tower keeps its first five, as before.

The two thresholds are the wizard's tier boundaries (`GOOD_AREA_KM2`, `TESTING_AREA_KM2` in
`setup.js`) and tower-finder's own (`frontend/src/utils/rankTier.ts`). A test pins the page's
against the route's; nothing pins either against tower-finder's, so change all three together.

## Choosing what to cache

`cache_set()` replaces the whole cached list with the towers the owner kept on the wizard's
tower step: `lat`, `lon` (the search position, kept so `/set-up` can still rehydrate a reload)
and `towers`, the finder's own records as the page received them plus any towers added by hand
on the Configuration page. The route screens them all with `_cacheable_towers`, exactly as the
search does before it caches. It is a replacement, not a merge, so an owner who unticks a tower
sees it go.

- **Hand-added towers survive the wizard.** The page carries every `source: manual` tower from
  the saved list into what it posts, wherever the search position is, and never shows or
  unticks them. Before, the wizard's first search replaced them along with everything else.
- **Only the finder's towers count toward the ceiling.** The route refuses more than
  `MAX_CACHED_TOWERS_BY_HAND` (10) towers that are not `manual`: the default of five is the
  finder's choice, ten is the most a preset picker stays readable at. Hand-added towers do not
  count, because `cache_add()` has no cap, and counting them would refuse every save from an
  owner who had added more than ten.
- **The list is saved best first,** finder towers by their rank and hand-added towers after
  them in their own order, because Auto-Calibrate takes the first cached towers as its
  alternates (see [The tower cache](#the-tower-cache)). The position of a tower in the list
  therefore changes when the wizard saves. `cache_remove()` works by position, which is why it
  and `cache_add()` refuse while the wizard runs (see [The tower cache](#the-tower-cache)).

Failures collapse to one message per kind: a timeout is 504, any other request failure is 502,
and anything unexpected is 500.

## The tower cache

`towers-cache.json` holds `lat`, `lon`, `cached_at` and a `towers` list. It has no expiry:
tower frequencies and positions essentially never change. Re-running the wizard's tower step at
the same position starts from the saved list; at a new position it replaces the finder's towers
with the new search's best few (none, if nothing is rated Worth testing or better or nothing
was found) and keeps the hand-added ones (see
[Choosing what to cache](#choosing-what-to-cache)).

Its consumers:

- The Tower preset picker and manage list on `/config` (and the setup page, which passes it to
  its template).
- Auto-Calibrate's alternate-tower list. The wizard's search can be RF-informed, which ranks
  better than a plain geography lookup, and reusing it avoids a second live tower-finder call
  at calibration time. Auto-Calibrate falls back to a geography-only lookup when the cache is
  empty.

`cache_add()` appends a manually entered tower (source `manual`, with `callsign` and `name` both
set to the typed name), creating the cache if the wizard's search never ran.
`cache_remove()` deletes by list position and returns 404 when the index is out of range.
Both return the updated list so the page can re-render without a reload. They write the cache
file immediately and are independent of the staged `/config` form (the same "takes effect
immediately" model as SSH keys).

Both refuse with 409, and a sentence the page shows, while the setup wizard is in progress
(`_refused_while_the_wizard_runs`). The wizard's tower step owns the list then and replaces it
whole, so an add from a Configuration page tab left open from before the wizard started would
be undone by the wizard's next save, and a removal by position could hit the wrong tower once
the wizard re-sorts. `/config` itself already redirects to the wizard; the routes did not.

`cache_add()` refuses a name longer than `TX_NAME_MAX_LENGTH` itself, as well as through
`LocationFormConfig`, so the error lands on the field the owner is typing into rather than
later, when the tower is picked and the whole location block fails to validate.

## Screening cached towers

`_cacheable_towers()` is the search-path equivalent of the checks in `cache_add()`.

Picking a preset on `/config` assigns straight into the location inputs with `el.value = ...`.
`maxlength` does not constrain a programmatic assignment, and the validity flag it would
otherwise raise is ignored because the form is `novalidate`. An over-long name or out-of-range
coordinate would therefore land in the form intact, and the save would then fail on a field
the owner never touched. Before this screen existed the search path cached whatever the
service returned.

The screen:

| Problem | Action |
| --- | --- |
| Entry is not an object | Dropped |
| `latitude`/`longitude` missing or not numeric | Dropped |
| Latitude outside -90..90 or longitude outside -180..180 | Dropped |
| `callsign` or `name` longer than `TX_NAME_MAX_LENGTH` | Trimmed to the limit, kept |

Names are trimmed rather than dropped: `TX_NAME_MAX_LENGTH` is retina-telemetry's `tx_callsign`
limit, not a reason to lose an otherwise usable tower. Both keys are trimmed because the picker
falls back from callsign to name, and a facility name runs long far more readily than a
callsign does. A tower whose coordinates cannot be a position is useless to both the picker and
Auto-Calibrate, so it is dropped. The number dropped is logged as a warning.

## Tower presets on /config

The preset dropdown fills the transmitter fields (`location.tx_name`, `tx_latitude`,
`tx_longitude`, `tx_altitude`) and `capture.fc` from the chosen tower, using callsign, then
name, then "Tower" for the name. These are staged form edits: they take effect when the owner
saves and applies the config form. The manage list's Remove buttons and the Add Tower modal
call the cache routes above. The sample rate and notches move with the new `fc` on save, not
in the form: see [Capture settings follow the band](#capture-settings-follow-the-band).

## Address lookup

`geocode()` resolves a typed address to coordinates through the tower-finder service.

The node GUI is served over plain HTTP on a LAN, so the browser's Geolocation API is unavailable
to it and the wizard's "Use my location" button stays commented out. Geocoding runs server-side,
so that constraint does not apply: typing an address is the one way an owner can fill the
coordinates without reading them off a map.

Unlike `search()`, the upstream's two failure codes are passed through rather than collapsed:

| Upstream | Meaning | What the owner should do |
| --- | --- | --- |
| 404 | Neither geocoder knew the address | Check the spelling |
| 503 | A geocoder could not be reached | Retry the same query |

The error text is the upstream's own `detail` sentence when it is a plain string
(`_upstream_detail()`). FastAPI puts a list of field errors in `detail` for a validation
failure, and that is not something to show an owner, so any non-string falls back to our own
sentence.

The query is limited to `GEOCODE_QUERY_MAX_LENGTH` (200), the upstream's own `AddressQuery`
bound, so an over-long address is refused here with a sentence instead of upstream with a 422.

The query text is kept out of every log line, as it is upstream. An address typed into this box
is the most personal thing these routes handle, and the outcome alone is what an operator needs.

## Elevation prefill

`elevation()` returns ground elevation at a point, to prefill the wizard's altitude box. It is
advisory: nothing gates on altitude, and the wizard leaves the box blank on failure rather than
reporting an error, so the route answers failures with a plain 502 the caller swallows. Failures
are logged at info rather than warning because a missing prefill is nothing an owner or
operator needs to act on.

It exists because nothing else filled the box, which left `rx_altitude` at 0 in the radar config
for every owner who did not type a figure. It is a GET to match the upstream, which also keeps
it clear of CSRF.

## Saving a tower selection

`select()` is how the wizard commits a location. It:

1. Builds a flat location from the request (`tx_name` is the tower's callsign) and validates it
   with `LocationFormConfig`. `rx_name` is not taken from the request: it comes from
   `node_name.receiver_name`, the same rule `/config/save` uses, so the wizard cannot write a
   receiver name that disagrees with the one Apply changes writes. See
   [Receiver name](config-editor.md#receiver-name).
2. Refuses a location that is not fully sited (`is_located`). The model permits a wholly empty
   location because a node legitimately has none, but this endpoint is the one that sets one,
   so an empty POST must not silently unsite a configured node.
3. Sets `capture.fc` from `frequency_mhz` (MHz to Hz) when given, with the band's `capture.fs`
   and both notches (see [Capture settings follow the band](#capture-settings-follow-the-band)),
   and returns the notches as `filters` (`null` without a frequency).
4. Writes `user.yml` synchronously. The write must be visible to anything that reads
   `user.yml` the moment the request returns.
5. Returns `applied: false` when retina-node is not installed, and 409 when an update is in
   progress.
6. Hands the slow part (config-merger plus a stack restart, about 45 s) to the shared apply
   queue in [apply_service.py](../../src/apply_service.py) and returns 202. The browser polls
   `/config/apply/status`. The queue always merges whatever is in `user.yml` when it runs, so it
   necessarily picks up the write from step 4. Queuing is what stops the request blocking a
   browser for minutes when it lands behind another restart.

A calibration in flight is refused inside `ApplyService.request()` (`ConfigChangeRefused`,
returned as 409), which is why `select()` does not check for one itself. In spectrum mode the
apply only runs config-merger: blah2 is intentionally stopped and must not be restarted until
the owner switches back to radar mode.

## Capture settings follow the band

The sample rate and both notch filters depend on the tower's band, so they are set with its
frequency rather than left to the owner. `band_capture_settings(fc)` in `config_schema.py` is
the one rule, and three places use it:

| Where | What it does |
| --- | --- |
| `/towers/select` (the wizard) | Writes `capture.fs`, `capture.device.dabNotch` and `rfNotch` with `capture.fc`, in the same `user.yml` write and so the same apply. Returns the notches as `filters`, and `setup.js` ticks the calibrate step's two boxes to match, because they were filled at page load, before the tower was chosen. |
| `/config/save` (`_follow_band` in `routes/config.py`) | When the posted `fc` differs from the merged config's, sets `fs` and each notch to the band's value, unless the owner changed that field in the same save (it differs from the merged value the page showed). A box left as shown cannot be told from one the owner meant to keep, so it follows the band. An unchanged `fc` leaves all three alone. The page's form does not change before the save, so the Processing readouts show the new bin size only after it. |
| Auto-Calibrate's alternates (`_towers_to_alternates` in `routes/calibrate.py`) | Skips a tower whose band needs other settings than the current tower's. A run retunes `fc` live through blah2's `/retune`, but `fs` and the notches change only on a restart, so a tower in another band would be calibrated through the wrong filter at the wrong rate. See [auto-calibrate.md](auto-calibrate.md#candidate-towers). |

The rule, with every range inclusive:

| `fc` | `fs` | DAB notch | FM notch |
| --- | --- | --- | --- |
| 87.5-108 MHz (FM broadcast) | 250 kHz | on | off |
| 77-87.5 and 108-115 MHz (rest of the FM notch's stop band) | 2 MHz | on | off |
| 155-235 MHz (DAB and VHF TV) | 2 MHz | off | on |
| Anything else (UHF TV) | 2 MHz | on | on |

Each notch is on unless `fc` is inside its stop band. The stop bands must match the notch
descriptions in `CaptureFormConfig` and `FILTER_BANDS` in `setup.js`, which draws the wizard's
advice from them.

FM is not captured at 2 MHz because an FM station is about 200 kHz wide. At 2 MHz blah2 opens a
1.536 MHz analog filter, which lets in the neighbouring FM stations, typically 400-800 kHz
apart. Each one is another transmitter in both channels: its own direct signal, its own echoes
plotted against the chosen tower's position, and extra peak level that drives Auto-Calibrate's
gain down. Range resolution comes from the signal's bandwidth, not the sample rate, so 2 MHz
would buy no sharper range for 8 times the processing. blah2 pairs `fs: 250000` with a 200 kHz
analog filter (`RspDuo.cpp`). A TV channel is 6 MHz wide, so every other band gets 2 MHz, the
RSPduo's dual-tuner maximum.

What it does not do:

- **Change a node until its tower changes.** Nothing rewrites existing settings, so a node keeps
  whatever it has until a tower is chosen or `fc` is edited.
- **Scale the processing settings counted in delay bins** (`ambiguity.delayMax`,
  `detection.minDelay`, `clutter.delayMin`/`delayMax`). A bin is `c / fs`: 150 m at 2 MHz and
  1.2 km at 250 kHz, so on FM the default `delayMax` of 400 bins reaches 480 km of bistatic range
  and `minDelay` of 5 hides the nearest 6 km. The Processing section's readouts show the effect.
- **Take the settings away from the owner.** All three stay on the Configuration page, and the
  notches on the wizard's calibrate step, and can be changed after the tower is chosen.

## Timeouts and limits

| Constant | Value | Why |
| --- | --- | --- |
| Search timeout | 90 s | A measurement-ranked search can be slow. |
| `GEOCODE_TIMEOUT_S` | 30 s | The upstream allows 10 s per provider across two providers, plus a 1 s throttle on Nominatim. 30 s covers a slow two-provider miss without holding a browser for the 90 s a search is allowed. |
| `ELEVATION_TIMEOUT_S` | 15 s | One cached upstream lookup, and nothing waits on the result. |
| `GEOCODE_QUERY_MAX_LENGTH` | 200 | Mirrors the upstream's `AddressQuery` bound. |
| `MAX_CACHED_TOWERS` | 5 | Keeps the preset dropdown and manage list usable. |
| `DEFAULT_KEEP_GOOD_AREA_KM2`, `DEFAULT_KEEP_TESTING_AREA_KM2` | 2,000 and 500 km² | The detect area a tower needs to be kept by default. See [Which towers are kept by default](#which-towers-are-kept-by-default). |
| `MAX_CACHED_TOWERS_BY_HAND` | 10 | The most the wizard's Keep column accepts. |
| Spectrum SSE | 5 s connect, no read timeout | The scan stream is long-lived. On failure the proxy emits one `{"type":"error"}` message. |
