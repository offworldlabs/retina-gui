# Tracker page

The Tracker page (`/tracker`, formerly Tracker Preview) plots what a node's radar has detected
and which of those detections retina-tracker has built into tracks. retina-gui holds no tracker
data: the record lives in the retina-tracker sidecar container, which serves it over a loopback
SSE endpoint, and retina-gui proxies that stream to the browser and draws it with Plotly. A
second display, the [wedge view](#wedge-view), draws the node's ADS-B-proven coverage and its
tracks on a map with Leaflet. A third, the [Drone view](#drone-view), exists only in developer mode
and draws the near field at the detector's own limits for drone testing. A fourth,
[Stored Detections](#stored-detections), lists the tracks the sidecar kept on disk for going
beyond its Doppler limit and draws one at a time with everything detected around it.
Separately, `RetinaTrackerClient` tails the sidecar's track-event file and drives its control
surface for Auto-Calibrate.

## Where it lives

| File | Role |
| --- | --- |
| [src/routes/tracker.py](../../src/routes/tracker.py) | The `/tracker` blueprint (page, SSE proxy, one-shot snapshot, clear, the coverage proxies and the Stored Detections proxies) and the `/tracker-preview` redirect. Computes the plot's axis bounds, and the Drone view's detector settings, from the merged config. |
| [templates/tracker.html](../../templates/tracker.html) | The page: controls, the Plotly scope, the wedge view's container and reset dialog, the track rail, and the EventSource client. Its frame (heading, panel, toolbar, status line, segmented controls, footer) is shared with Passive Radar; see [Scope pages](../architecture.md#scope-pages). |
| [static/tracker-wedge.js](../../static/tracker-wedge.js) | The wedge view: the Leaflet map, the wedge, trails and arcs, and the replay. |
| [static/tracker-stored.js](../../static/tracker-stored.js) | Stored Detections: the table of stored records, its states, and the plot of the open record. |
| [static/scope-controls.js](../../static/scope-controls.js) | The Doppler and Delay views, the gear's narrow ranges and the Units toggle, shared with Passive Radar. See [Shared controls](#shared-controls). |
| [static/units.js](../../static/units.js) | The km and mi conversions, shared with Passive Radar. See [Units](#units). |
| [src/retina_tracker_client.py](../../src/retina_tracker_client.py) | `RetinaTrackerClient`: JSONL event tailer plus HTTP control client (`reset`). |
| [src/services.py](../../src/services.py) | `RETINA_TRACKER_CONTROL_URL` and `RETINA_TRACKER_EVENTS_PATH`, and the single shared client instance. |
| [src/calibrator.py](../../src/calibrator.py) | The client's listener and `reset()` caller. See [auto-calibrate.md](auto-calibrate.md). |

## Data flow

```
blah2 -> blah2_api --(network.tracker_forward, TCP)--> retina-tracker sidecar
                                                         |  |  |
             /tracker/events <--- SSE (loopback) --------+  |  |
             (browser page)                                 |  |
                                                            |  |
   RetinaTrackerClient tail <--- events.jsonl (-s flag) ----+  |
   (Auto-Calibrate listener)                                   |
                                                               |
   RetinaTrackerClient.reset() --- HTTP POST /reset ---------->+
   /tracker/clear             --- HTTP POST /history/clear --->+
   /tracker/coverage*         --- HTTP GET  /coverage* ------->+
   /tracker/coverage/reset    --- HTTP POST /coverage/reset -->+
   /tracker/outside*          --- HTTP GET  /outside* -------->+
   /tracker/outside/status    --- HTTP GET  /health ---------->+
```

Detections travel from blah2 through blah2_api straight to retina-tracker
(blah2_api's `network.tracker_forward`). retina-gui is not on that path. It used to be the
transport between blah2 and the tracker, and sent frames down the sidecar's ingest socket; it
stopped because that socket accepts one connection at a time and blah2_api now owns it. That is
why `services.py` configures no ingest address, only the control URL and the events path.

## The retina-tracker client

`RetinaTrackerClient` has two one-way channels, neither of which carries detections.

**Track events in**, by tailing the JSONL file the sidecar writes (its `-s` flag). The sidecar's
`--tcp` mode is input-only over the socket (retina-tracker's `server.py` `run_tcp_server` never
writes back on the accepted connection), so results come back through the filesystem rather
than the connection that fed it.

**Control out**, over HTTP to the sidecar's loopback control surface. This is what let
retina-gui stop being the transport.

There is one instance, built in `services.py`, and consumers register with `add_listener()`
(`start()` is a back-compat alias). The tail thread is started on the first registration.
Today the only listener is Auto-Calibrate; the Tracker page reads the sidecar's SSE endpoint
instead. Sharing one instance is no longer forced by the single-connection ingest, since
nothing here connects to it: one thread tailing one file is simply enough.

Tailing details (`_tail_loop`):

- It starts at the file's current end, not at 0, so a fresh attach sees only new events rather
  than replaying a run's whole history.
- If the file shrinks, the sidecar has restarted: its `TrackEventWriter` opens the file in `w`
  mode on start, truncating it. The offset resets to 0.
- A trailing partial line (the writer is mid-line) is held back and re-read whole on the next
  poll.
- Lines that are not valid UTF-8 JSON are skipped. Polling is every 0.2 s by default.

## Resetting the tracker

`reset()` POSTs to the sidecar's `/reset`, which clears its `Tracker` state in place
(retina-tracker's `Tracker.reset()`). Auto-Calibrate calls it between candidate towers and at the
start of every dwell, because a confirmed track only means something at the geometry (centre
frequency and transmitter position) it was seen at.

The sidecar holds its lock for the whole reset, so a 200 means the tracker is already clear,
not scheduled to be. The caller relies on that: the next frame it waits on must not be able to
associate into pre-reset state. `reset()` returns True only when the sidecar confirms with
`ok`. The old fire-and-forget reset message down the detection socket could fail silently;
this one cannot, so callers that care whether the tracker really is clear can tell.

## Why the page is proxied

The page talks only to retina-gui (`/tracker/events` and the `/tracker/coverage` routes), never to
the sidecar's port. Proxying
keeps the page behind the same session and Cloudflare Access checks as every other page, and
makes it work over the support tunnel, which routes paths on the GUI's hostname and not
arbitrary ports. It is also nearly free: bytes pass through without being parsed, buffered or
re-serialised.

## The stream proxy

`events()` proxies the sidecar's `/events` byte for byte. The sidecar frames the messages, owns
the cursor for each connection and decides what a snapshot contains. retina-gui only carries
them, so there is no second copy of the record here and no wire-format knowledge to drift out
of step.

Each viewer's connection maps to its own upstream connection. On loopback with one or two
viewers that is cheaper than holding a shared mirror and fanning it out, and each viewer's
window is honoured by the sidecar rather than filtered a second time here.

The upstream request has a 5 s connect timeout and no read timeout: a quiet sky is a silent
stream, and the sidecar's own keepalive is what proves the link is alive. If the sidecar is
unreachable the proxy emits a named `error` event (`{"error": "tracker unreachable: ..."}`).
The page shows that detail in its status line, which is a different condition from the browser
losing the proxy (EventSource's own `onerror`, shown as "connection lost, retrying").

`/tracker/data.json` opens the same stream, returns the first `data:` payload and hangs up. It
is for inspecting the wire format without holding a stream open, and the page does not use it.

### Message format

The page listens for named events rather than `onmessage`:

| Event | Meaning |
| --- | --- |
| `snapshot` | Replace everything held. Sent on connect, and mid-stream when the record is cleared. |
| `delta` | Append: everything added since this connection's last message. |

Each message carries `detections`, keyed by class, and `tracks`, keyed by track id. Both use
parallel columns `t` (ms), `delay`, `doppler` and `snr`, in timestamp order. Tracks also carry
`lat` and `lon`: the ADS-B position blah2 matched to that detection, or `null` where there is no
verified one (retina-tracker's `docs/coverage-wedge.md` says what counts as verified). Only the
wedge view reads them; `appendCols` and `sliceCols` carry them when present, so a sidecar that
does not send them is still drawn. Each track also has `meta`: `adsb_hex`, `stitch_id`,
`is_anomalous`, `anomaly_types`, `length`, `max_velocity_ms` and `shadow_fraction`. On a delta, a
known track's columns are appended and its `meta` replaced. `stitch_id` says which aircraft the
track belongs to; see [Stitched tracks](#stitched-tracks).

## View window

The View control offers 5 min, 15 min, 1 h and 4 h, passed as `?window=` in seconds. The route
clamps it to `MIN_VIEW_WINDOW_S`..`MAX_VIEW_WINDOW_S` (60 s to 4 h) rather than rejecting it, as
it is a display preference, not an assertion. Invalid or non-positive values mean "whatever the
sidecar holds". These bounds mirror the sidecar's own and are copied rather than imported
because they belong to another repo's release; a mismatch clamps to something sane here and the
sidecar clamps again.

The page defaults to 15 min. The sidecar keeps the full four hours either way; the window only
decides how much the node has to build and send when the page opens (measured at 0.28 MB for
15 min against 4.50 MB for 4 h).

The [Drone view](#drone-view) has no View control. It asks for `MIN_VIEW_WINDOW_S` (60 s) and
holds only its fade time, which is shorter than the node serves.

Changing the window reconnects rather than filtering locally. Narrowing could be done in the
browser, but widening needs history the browser never received, and one path for both means
there is never a stale-cursor case. The stream re-seeds itself with a snapshot at the new
window.

Between reconnects the browser ages points out of the window itself (`pruneToWindow`), because
the server only sends what was appended. It uses node time: the newest point held is "now", so
this stays correct even if the browser's and node's clocks disagree.

A requested window is only what a viewer gets if the node has that much history. It will not
after a restart, nor once the sidecar's point ceiling starts ageing out the oldest points (which
a wider Doppler span reaches sooner). When the oldest point held covers less than 90% of the
window, the footer says so ("12m of 15m held"), because a short record is otherwise
indistinguishable from a quiet sky.

## Axis bounds

`axis_bounds()` in [src/plot_axes.py](../../src/plot_axes.py) passes the node's ambiguity bounds
from its merged blah2 config to the page, which uses them as the plot's initial axis ranges. The
[Passive Radar](radar.md#axes) page draws the same bounds, so one node reads at one scale on both
pages.

| Axis | Config | Units |
| --- | --- | --- |
| Doppler (y) | `process.ambiguity.dopplerMin` / `dopplerMax` | Hz |
| Bistatic range (x) | `process.ambiguity.delayMin` / `delayMax` | bins, converted to km with `capture.fs`: one bin is `c / fs / 1000` km |

A plot scaled to its own data cannot tell a quiet sky from a narrow one. On a node where nearly
every detection is one interfering tone, an autoscaled Doppler axis collapses to a sliver
around that tone and the picture looks full, and two nodes (or one node an hour apart) are drawn
at different scales and cannot be compared. The ambiguity bounds are the only honest range to
draw over, and they are the node's own numbers.

An axis is `None` (and autoscales) when the config does not state it, when `fs` is missing (for
delay), or when `drawable()` rejects the pair: both ends must be present and high must exceed
low. A transposed pair would draw the axis backwards and a zero-width one would collapse it,
either way a confident picture of nothing. A guessed range would misrepresent the node as badly
as autoscaling does, only less visibly. A config that cannot be loaded leaves both axes to
autoscale.

The bounds are rendered into the page rather than sent on the stream, because they describe
what the node can see, which is not knowable from what it happened to see. Plotly's
`uirevision` keeps a viewer's own zoom across updates, so the node's range is where the axis
starts rather than somewhere it is dragged back to.

The Doppler bounds are the Full setting of the Doppler view below, and by default the page draws a
narrower band inside them. The delay bounds are the Full setting of the [Delay view](#delay-view),
which is the default for that axis.

`SPEED_OF_LIGHT` is mirrored rather than imported for the same reason as the window bounds.

## Doppler view

Every node processes ±1000 Hz of Doppler (retina-node's config-merger enforces it), so that
activity outside the band where ordinary air traffic sits can still be detected and reported.
Drawn at that scale, the traffic people calibrate against fills the middle 30% of the plot. The
Doppler control in the toolbar therefore switches what is drawn between two ranges:

| Setting | Draws | Label |
| --- | --- | --- |
| Narrow (the default) | ±300 Hz, or whatever the gear sets, clipped to the node's span | `±300` |
| Full | The node's own bounds from [Axis bounds](#axis-bounds), or autoscale if the config does not state them | `±1000` |

The [Passive Radar](radar.md#doppler-and-delay-views) page has the same two toggles, saved
separately. This is presentation only. Nothing is written to config and nothing changes on the node:
blah2, retina-tracker and the stream carry the full span whichever view is drawn. The buttons
are labelled with the ranges they draw, so they stay truthful on a node with a different span or
after the narrow range is changed.

The gear in the page header opens Tracker settings, a native `<dialog>` (the page does not load
Bootstrap's JavaScript, and the dialog's styles are shared with the Passive Radar page, see
[Scope pages](../architecture.md#scope-pages)), with two fields: this narrow Doppler range and the narrow delay range of
the [Delay view](#delay-view). In developer mode it also holds the [Drone view](#drone-view)'s
range, hum rows and slow track limit. The Doppler field takes a whole number of hertz, from 1 to
half the node's span (or up to 100,000 when the span is unknown). Saving checks every field and
saves none unless all are valid. A field whose value changed switches its axis to narrow, since
setting a range is asking to see it; an unchanged field leaves its axis as it was, so editing one
range never narrows the other. Reset to defaults refills every field (±300 Hz and 30 km, or the
node's furthest range if that is nearer) without saving.

Narrow is clipped to the node's span so it never draws Doppler the node cannot see. If the span
lies wholly to one side of the narrow band, narrow falls back to the node's bounds.

The plot's `uirevision` includes both views and both narrow ranges. A viewer's zoom survives
stream updates as before, but switching either view or saving a new range redraws both axes at
their current ranges rather than keeping the old zoom. Double-click resets to the current views'
ranges.

### Reset View

Dragging a box on the plot zooms into it, and nothing on the page said how to get back out:
double-click is Plotly's own convention and the mode bar that would offer a reset is turned off.
So while the plot's axes differ from the ranges the current views ask for, a Reset View button
sits in the plot's top right corner. Clicking it puts both axes back to those ranges (the same
result as a double-click) and the button goes away again. It applies to the Drone view too, which
is drawn on the same plot, and not to the wedge view, whose map has its own zoom controls.

`drawScope()` in the page's script is the one place the scope is drawn. It records the ranges it
was given as the plot's home (an axis with no range is one that autoscales) and, after every
draw and every `plotly_relayout`, `syncResetView()` compares the plot's live axes with them. The
button's visibility is therefore derived from the plot rather than tracked alongside it, so it
is right however the zoom changed: a drag, a double-click, the button, or a view switch that
changes `uirevision` and redraws at the new ranges. Nothing is stored: a reload starts at the
views' ranges with the button hidden.

An autoscaling axis needs one more step. Plotly's autorange fits the points drawn, and with none
drawn (an idle node, or a filter that hides everything) it keeps whatever range the axis already
has, so turning autorange back on would leave the zoom in place. `syncResetView()` therefore
remembers the range each autoscaling axis last settled on, and the button first sets that range
and then turns autorange on: with points on the plot the second step refits to them, and with
none the axis stays at the range it had before the zoom. The range is remembered only after a
draw, never from a `plotly_relayout`, so it is always one the plot settled on by itself.

Plotly's own double-click is off (`doubleClick: false` in `drawScope()`), as on the
[radar page](radar.md#axes). It returns to the ranges the plot was first drawn with, so after a
Doppler or Delay switch it went back to the old view, and with nothing drawn it left an
autoscaling axis at the first view's range with the button hidden. Plotly still emits
`plotly_doubleclick`, and the page answers it with the same `resetView()` as the button, so a
double-click and the button always end in the same place.

## Delay view

The Delay control in the toolbar does the same for the bistatic range (x) axis:

| Setting | Draws | Label |
| --- | --- | --- |
| Narrow | From the node's `delayMin` out to 30 km (or the node's furthest range, if that is nearer), or whatever the gear sets, clipped to the node's range | `30 km` |
| Full (the default) | The node's own bounds from [Axis bounds](#axis-bounds), or autoscale if the config does not state them | `60 km` on a default node |

Labels, the axis and the gear's field are in the browser's [units](#units); the ranges
themselves are kept in kilometres.

It is presentation only, like the Doppler view: nothing is written to config and the stream
carries the full range either way. Full is the default because, unlike Doppler, there is no band
where ordinary traffic sits that the rest of the axis distracts from. Narrow is for looking
closely at near targets, and a viewer turns it on.

The narrow range is a single far limit, set in the same gear dialog as a whole number of
kilometres or miles from 1 to the node's furthest processed range rounded up in that unit (or up
to 1,000 km when the range is unknown), and kept in kilometres. The 30 km default is clipped to that furthest range, because a node set to the drone
profile's `delayMax` of 100 bins processes only 15 km, and a dialog opened on 30 refused every save
until the delay field was changed by hand. The near end stays at the node's own `delayMin` (slightly below zero on a default
node, past the direct signal), so narrowing never cuts off the nearest detections. If the node's
range starts beyond the narrow limit, narrow falls back to the node's bounds. Labels round to the
nearest kilometre.

The view applies to the Delay / Doppler scope only. The wedge view's processed range limit is
the node's real `delayMax` whichever view is drawn.

## Units

The Units control in the toolbar, `km` or `mi`, chooses what the page writes distances and speeds
in: kilometres and km/h, or miles and mph. It is a presentation choice for this browser, like
the Doppler and Delay views, and nothing on the node knows about it: the stream, `AXES`, the
narrow ranges and the out-of-view test all stay in kilometres, and only what is drawn and written
converts. It changes the range axis and its title, the Delay toggle's labels, the out-of-view
alert, the gear dialog's narrow delay field, the hover labels, the rail's peak velocity
(the stream's m/s as km/h or mph), and the wedge view's [coverage area](#coverage-area)
(km² or square miles, `U.fmtArea`). The Drone view stays in metres: it is an engineering view
whose cells are range bins, and its own settings are typed in metres and m/s.

The choice is per browser rather than per node because the person reading the miles is whoever
has the page open: a support engineer used to kilometres, looking at a node in the United
States, wants kilometres. A node-wide setting in `user.yml` was tried and withdrawn (#133): it
needed a route that skipped the apply guards, lagged `config.yml` until the next apply, and
rewrote `user.yml` unlocked beside the calibrator's safe-corner save.

The conversions live in `static/units.js`, one copy for both this page and the
[Passive Radar page](radar.md), under one `localStorage` key, `display.units`, so switching on
either page switches both (the other page picks it up on its next load). The key is deliberately
not a `tracker.*` or `radar.*` one: those are the pages' own view settings, and a unit is not a
view. A blocked `localStorage` (private mode) reads as metric and the toggle still works for the
current load. The toggle itself and the gear's delay field are in `static/scope-controls.js` (see
[Shared controls](#shared-controls)); `units.js` owns the arithmetic; each page keeps its own
handful of touch points: its `U`, from `views.units()` at load and handed back after a press; `U.distOf` on
the x values; `U.dist` in the axis title and hover; `U.fmtDist` for labels and alerts;
`U.fmtSpeedMps` for speeds; and the gear's delay field, which is typed and shown as a whole
number of the display unit but stored in km (`tracker.narrowKm`), so a browser that switches
units keeps the same range rather than reading 30 as 30 miles. A field saved unchanged in the
display unit leaves the stored km alone, so reopening and saving does not re-narrow. The
validation cap is the node's reach rounded up in the display unit. That cap can lie past the
reach (a 59.96 km reach is 37.3 mi, so 38 mi is accepted), so a save is clipped to the reach
before it is stored. On load, a stored km up to the reach rounded up, the most the previous build
could save, reads as the reach; anything further reads as the default. The unit is part of the
plot's `uirevision`, so a switch redraws the axis rather than keeping a kilometre zoom over mile
data.

## Shared controls

The [Doppler view](#doppler-view), the [Delay view](#delay-view), the gear's two narrow ranges and
the [Units](#units) toggle work the same way on this page and on
[Passive Radar](radar.md#doppler-and-delay-views), and are one copy of code:
`static/scope-controls.js`. Each page calls `ScopeControls.create` once, and the module wires the
toggles and the settings dialog and returns the range functions the page's drawing code reads
(`narrowRange`, `dopplerRange`, `narrowDelayRange`, `displayDelayRange`, `spanHalfWidth`), plus
`labelRangeButtons`, `setDopView`, `setDelView` and `units()`. It also offers the small helpers
both pages use for their other controls: `storage(prefix)` (a page's `remember` and `recall`),
`wireSeg`, `pressSeg`, `fmtHzRange` and `showFieldError`.

What each page passes in is what differs between them:

| Option | Tracker | Passive Radar |
| --- | --- | --- |
| `prefix` | `tracker`, so settings save as `tracker.*` | `radar`, so `radar.*` |
| `state` | The page's state object; the module adds `dopView`, `narrowHz`, `delView` and `narrowKm` | The same |
| `extent()` | `AXES`, fixed when the page loads | `full`, which widens to a map's own extent, so it is read on every call |
| `onViewChange()` | `scheduleRender` | Redraw the ranges and the out-of-view alert |
| `onUnitsChange(U)` | Take the new `U` and redraw | Take the new `U`, retitle the axis and rebuild the plot from the last map |
| `labelExtra()` | The Drone view's slow-track button | None |
| `dialog` | The Drone view's gear fields: `open`, `reset`, `read` (values or null after showing errors) and `save` | None |

Saving the gear checks the narrow fields and then the page's own (`dialog.read`) and saves nothing
unless every field is valid, as before. The module is loaded after `static/units.js` and before
the page's own script.

The two copies had already drifted before they were joined: the radar page rounded `fmtHzRange`
and floored `spanHalfWidth`, because its span can widen to a map's fractional extent, while the
Tracker did neither. The shared code keeps the radar's version; on the Tracker it changes nothing,
because `AXES` comes from whole-number config values. The joining was prompted by the narrow-range
fix that had to be made twice, once per copy, and `tests/test_tracker_routes.py` checks that
neither page defines the shared functions again.

## Out-of-view alert

Narrowing the plot must not hide activity, so when either narrow view is on, the toolbar shows a
warning pill such as "1 track outside ±300 Hz" with a Show full span button that switches both
axes to Full. Each such track also gets an Outside view chip in the rail.

A track counts when any of its points in the current view window lies beyond a narrow range that
is on. The count is of tracks, so one outside both ranges counts once, and the pill names only
the ranges some track escapes: "2 tracks outside 30 km", or "3 tracks outside ±300 Hz / 30 km".
Removed tracks never count. Hidden and filtered-out tracks do, because the alert reports what
the node saw rather than what the rail happens to list. The alert never fires with both axes on
Full, where nothing can be outside.

In the [Drone view](#drone-view) the alert counts escapes from that view's range and Doppler limits
instead, so a slow track drawn there never hides an aircraft further out. Its Show full span button
leaves the Drone view for the Delay / Doppler display with both axes on Full.

It counts tracks, not raw detections. Widening the processed span from ±300 to ±1000 Hz gives
CFAR about 3.3 times as many cells, and most of the extra detections are false alarms spread
evenly across the band, so an alert on raw detections would be lit permanently. A track needs
repeated detections that line up, which is the evidence worth interrupting someone for.

## Drone view

The Drone view is a third display for drone testing, offered only in
[developer mode](config-editor.md#developer-mode). It is the near-field picture a test engineer
needs while tuning detection in the config page's
[Processing section](config-editor.md#processing-section): a few range bins, a narrow Doppler band,
and only the last few seconds, so a change to a setting shows up as a change on the plot. The
scope's other views cannot do that. Their shortest window is five minutes, and five minutes of
close-in clutter such as street traffic fills the plot.

It is presentation only, like the narrow views. Nothing is written to config, and the stream and
the node are unchanged.

### What it draws

The axes come from what the detector is set to report, so the view follows whatever the engineer
applies. `_drone_settings()` reads them from the merged config and passes them to the page as
`DRONE` (null outside developer mode, which is what hides the view):

| | Range (x) | Doppler (y) |
| --- | --- | --- |
| Drawn | 0 m (or the near limit below, if that is below zero) out to the range set with the gear, 1,000 m by default | ±`maxReportedDoppler`, or ±150 Hz when the node reports its whole span or does not state the key |
| Shaded grey, "Not tested" | Nearer than half a cell inside `detection.minDelay` | Inside half a row of the first row `detection.minDoppler` tests |
| Units | Metres, with a tick on each range bin labelled with its number (one bin is `c / fs`, about 150 m at 2 MS/s) | Hz |

Both are clipped to the node's processed bounds from [Axis bounds](#axis-bounds). The grey bands
mark where nothing can be reported. They end half a cell inside the settings, not at them, because
blah2 refines each detection's position after the detector (`Interpolate.cpp`), moving it up to half
a cell in range and half a row in Doppler. A node at `minDelay` 1 tests from bin 1 (150 m) but could
report from 75 m, and the stream rounds delay to 0.01 km (retina-tracker's `DELAY_DP`), so the limit
is rounded down to the stream's 10 m step: detections arrive from 70 m, which is what a test node at
`minDelay` 1 showed. Shading from the setting itself drew real detections inside "Not tested".
`STREAM_DELAY_STEP_M` in `routes/tracker.py` mirrors `DELAY_DP`. Doppler rows sit on whole bins of
`1 / cpi`, so `minDoppler` 15 first tests the 16 Hz row and the band ends at 15 Hz.
`_drone_settings()` computes both limits. A detection drawn inside one means the running config
differs from the saved one, for example a save that has not been applied yet. Hovering a point gives
its range in metres and feet, its range bin and its SNR.

The footer counts detections inside the drawn range apart from those outside it ("5 detections in
view in the last 30s · 297 outside it"). Points outside are still plotted, so zooming out shows
them, but a single total described an empty plot as a busy one: on a test node at default settings,
1 of 544 detections in a minute fell inside 0-1,000 m and ±150 Hz.

The range is set in the gear dialog as whole metres, from 100 to the node's furthest processed
range, with a readout in feet and range bins. The default is clipped to that furthest range, like
the narrow delay default.

### Fading by age

Points fade from full opacity when new to 0.15 at the fade time (15 s or 30 s, the Fade control,
30 s by default) and are not drawn after it. The sidecar serves no window shorter than
`MIN_VIEW_WINDOW_S` (60 s), so the page asks for that (`SERVER_MIN_WINDOW` in the page mirrors
it) and prunes to the fade time itself. Switching into or out of the view, or lengthening the fade,
reconnects, because the points it needs were pruned.

The age is measured from node time, carried forward by the browser's own elapsed time
(`nowMs()`), and the view redraws every second. Without that, a sky that went quiet would freeze
the last points at full opacity, since "now" is otherwise the newest point held. Only a difference
of browser times is used, so the clock skew argument in [View window](#view-window) still holds.

### Its controls

| Control | Settings | What it does |
| --- | --- | --- |
| SNR | All, ≥5, ≥8, ≥12 dB | Hides weaker detections from the plot. The footer counts how many are not drawn. Off by default, because real detections on these nodes often sit near 5 dB and a drone is a small target. Tracks are not filtered. |
| Tracks | All, `<20 m/s`, Off | The middle setting draws only tracks whose `max_velocity_ms` is under the slow track limit (20 m/s by default, set with the gear), and is the default. |
| Hum rows (gear) | Up to 8 frequencies in Hz | Shades each row at ±f, one Doppler bin (`1 / cpi`) either side, in amber. Detections in a hum row are drawn grey and counted in the footer, not hidden, because a drone's Doppler can cross them. Empty by default: which rows hum depends on the site. |

`max_velocity_ms` is a lower bound. retina-tracker takes half the bistatic range rate, which
never exceeds twice the target's speed, so a target crossing side-on can be much faster than it
says. The Tracks button's tooltip says so. The rail still lists every track, as with the scope's
Tracks Off.

The Doppler and Delay toggles, the View window and the scope's Tracks control are hidden in this
view (the `no-drone` class), and its own controls appear (`drone-only`). The Detections layer and
Clear buffer work as on the scope. Markers are larger than on the scope, so the plot reads on a
screen recording.

### Shading is not a filter on the node

The hum rows and the SNR floor clean up the picture only. The detections still reach
retina-tracker, where steady hum lines can start false tracks. Skipping those Doppler rows in blah2
would be the fix for that, and does not exist yet.

## What is plotted

The scope plots bistatic range (km) against Doppler (Hz).

**Detections** come in three classes, all reported by retina-tracker. It knows which
detections a confirmed track claimed, so the page does not infer any of it. (An earlier version
compared timestamps and delays to guess, which could only approximate an answer the tracker
already had.)

| Class | Layer button | Meaning |
| --- | --- | --- |
| `associated` | (All only) | Claimed by a confirmed track. |
| `unassociated` | Unassoc | Considered by the tracker, and no confirmed track claimed it: its miss list. |
| `below_snr` | (All only) | Dropped at an SNR gate before the tracker considered it. Always empty from retina-tracker v0.5.0 on — see below. |

`below_snr` has been empty since retina-tracker v0.5.0, which tracks every detection and has no
per-site SNR gate (see [No tracking section](config-editor.md#no-tracking-section)). **It has no
layer button**, because a filter that can only ever show nothing is worse than no filter: an
owner who picks it sees an empty scope and has no way to tell that from a quiet sky.

The class is still read from the stream, still counted against the untracked cap, and still
drawn under All, so a node running an older tracker loses nothing — those detections just appear
with the rest instead of behind their own button. A layer remembered in `localStorage` from
before the button went falls back to All, so nobody opens the page stuck on it.

The Detections layer control shows All, Unassoc, or Off. Detections are coloured by SNR on a
fixed 0-20 dB blue ramp (clamped at both ends), drawn as a key in the plot's footer.

**Tracks** are drawn as lines with markers over the detections, one colour per rail row, which
is one aircraft (see [Stitched tracks](#stitched-tracks)). The colour comes from a twelve-hue
wheel indexed by a hash of the row's id, so it is fixed on first sighting and never recomputed
when an older track ages out. The tracks of a stitched aircraft share its colour and are drawn
as separate lines, so the gap between them stays a gap. Collisions are expected past twelve
live tracks and are tolerated: the rail names every track and hovering a row isolates it, so
colour is a pointing device rather than the thing carrying identity.

The Tracks control turns the overlay off, leaving only the detections: what the node recorded
before anything decided what it meant. The rail still lists the tracks; turning the overlay off
is about the picture, not forgetting they exist.

Hovering a rail row isolates that track: it is drawn on its own trace at full opacity on top,
and everything else fades (detections to 0.12, other tracks to 0.09). The fade values are built
into the trace specs by `render()` rather than applied with a restyle afterwards, because a
restyle is a full redraw of its own and would double the cost of every update.

The legend is off. The rail owns identity, which lets the plot keep its full height and puts the
SNR scale under the plot instead of in a right-hand strip.

## Drawing performance

Plotly redraws the whole scene on every call, so the page is built to keep that cost bounded
however busy the sky is. Every point the node sent is still drawn, except where the untracked
cap below applies.

- **Tracks share traces by hue.** Plotly's cost grows with the number of traces, so one trace
  per track got slower as the sky filled and stopped drawing entirely on a node whose
  interference minted thousands of tracks. With twelve hues, twelve traces carry any number of
  tracks: measured flat at about 300 ms from 133 tracks to 2000, against 398 ms and 934 ms for a
  trace apiece. A `null` between tracks keeps their lines from joining, and the track id rides in
  `customdata` so hover still names the track.
- **Detections are banded by SNR.** Plotly maps a per-point colour array through the colour
  scale on every redraw; at eighty thousand points that was nearly the whole cost of the scope
  (217 ms against 19 ms for the same points in a flat colour). The page precomputes 24 bands
  (`SNR_BANDS`) across 0-20 dB, 0.83 dB a step, finer than an SNR figure from this radar means, so
  the ramp still reads as continuous. Bands are pooled across whichever classes are shown, so
  the scope never carries more than 24 detection traces.
- **"All" is three traces, not a concatenation**, so the page does not rebuild a copy of every
  point on every frame.
- **Untracked detections are capped.** `unassociated` plus `below_snr` are held in a ring of the
  newest `MAX_UNTRACKED` (25,000) points. How many of those a node makes depends on its sky and
  interference, and on a bad node it runs away; the scope's cost is nearly linear in points, so
  an unbounded backdrop stops the page drawing at all. A ring rather than a stride means what is
  shown is always the most recent data. `associated` detections are exempt, because they are the
  evidence a track is built on and dropping them would leave a track drawn over a backdrop that
  no longer contains what produced it. When the cap is active the footer says "untracked capped
  at 25,000", because a backdrop that silently stops going back as far as the window claims looks
  exactly like a sky that went quiet.
- **At most one draw per animation frame** (`scheduleRender`). Messages land about once a second
  and a draw over a wide window can take longer, so without coalescing each message queues its
  own redraw and the page falls permanently behind. Coalescing turns "frozen" into "a frame or
  two late".
- **The status line is updated before the draw**, from what has arrived. Updating it after the
  draw is why a page struggling to draw used to report "connecting" rather than what it was
  struggling with.
- `Plotly.react` (not `newPlot`) with a stable `uirevision` keeps zoom, pan and axis ranges across
  updates.

## The track rail

The rail beside the scope lists every aircraft in the window: one row per stitched aircraft,
and otherwise one per track (see [Stitched tracks](#stitched-tracks)).

- **Sort:** newest (last seen), longest (duration), strongest (peak SNR), most points.
- **Filter:** All, ADS-B (has `adsb_hex`), Flagged (`is_anomalous`), Unmatched (no `adsb_hex`).
- **Row:** colour swatch, id, duration, point count, peak SNR, age ("live" under 15 s), an
  ADS-B chip with the hex when matched, a "3 tracks joined" chip when the row is a stitched
  aircraft, and an Outside view chip when a narrow Doppler or delay view cannot show all of the
  track (see [Out-of-view alert](#out-of-view-alert)).
- **Flagged tracks get a dot, not a badge.** retina-tracker's anomaly detector is not trusted
  yet, and a solid label would be read as a verdict. The expanded row lists the anomaly types
  marked "(provisional)".
- **Clicking a row** expands a detail panel: first and last seen, the tracks it was joined from
  (with their start times) when stitched, length, peak velocity (in the browser's
  [units](#units)) and shadow fraction. In the wedge view it also
  [replays the track](#replaying-a-track).
- **Hide** (eye) removes a track from the scope but keeps its row. **Remove** (bin) drops the row
  too; removals are per browser and can be undone with Restore in the rail footer.

View window, layer, track overlay, sort, filter, Doppler view (`tracker.dopView`), the narrow
Doppler range (`tracker.narrowHz`), delay view (`tracker.delView`), the narrow delay range
(`tracker.narrowKm`, always in km), the display (`tracker.display`), the wedge view's
[Arcs](#the-arcs-control) (`tracker.arcs`) and the [Drone view](#drone-view)'s settings
(`fade`, `floor`, `dtracks`, `droneM`, `hum`, `slowMs`) are remembered in `localStorage`
(`tracker.*` keys) and
restored into the controls before connecting, and the [units](#units) under `display.units`,
shared with the radar page. They are per browser: nothing about the page's presentation is
stored on the node.

The page is full width with a viewport-clamped height, since both the plot and the rail want
every pixel; below 900 px the rail stacks under the plot.

## Stitched tracks

retina-tracker ends a track whenever it loses the target, for example while an aircraft crosses
zero Doppler, where blah2 reports nothing, and starts another when it comes back. It then
stitches those tracks: every track keeps its own id, and each carries `meta.stitch_id`, the id of
the first track of the aircraft it belongs to. retina-tracker's `docs/stitching.md` says when
tracks are joined; today only by a shared ADS-B hex, so an aircraft without one is never joined.
The page groups by `stitch_id`, so an aircraft is one row however many times the tracker broke it.

`summarise()` builds one row per `stitch_id`, falling back to the track's own id when there is
none, which is every track from a tracker older than stitching: the page then shows exactly one
row per track, as it did before. A row's tracks are kept in time order in `ids`. Its figures
cover all of them: first and last seen, duration between them (the gaps included), point count,
peak SNR, Doppler and delay extent, total length and the highest peak velocity. Shadow fraction
is weighted by points, and the anomaly flag and types are those of any of its tracks.

Everything that acts on a row acts on the aircraft: its colour, Hide, Remove, the detail panel,
hover isolation, the out-of-view count and the replay. In the Delay / Doppler scope and the
[Drone view](#drone-view) each track is pushed as its own line, so nothing is drawn across the
gap between them; the Drone view's slow-tracks filter uses the row's highest peak velocity. In
the wedge view a labelled aircraft's trail runs through the verified positions of all its tracks
in time order (`chainTrack()`), broken where positions stop for longer than a coast, as any trail
is; an unlabelled row's arc is its newest track's.

A track's `stitch_id` can change once, from its own id to its aircraft's, when the tracker
decides the link after first reporting the track. Its row then merges into the aircraft's on the
next message, and takes the aircraft's colour. Hide, Remove and the expanded panel were keyed by
the old row and do not carry over to the merged one.

[Stored Detections](#stored-detections) colours a record by its `stitch_id` too, so an aircraft
is the same colour there as in the rail.

## Wedge view

The Display control in the page header switches the panel between the Delay / Doppler scope, the
[Drone view](#drone-view) (developer mode only), the wedge view and
[Stored Detections](#stored-detections). The wedge view is a map of where this node is **proven** to see, built only from ADS-B-verified
detections, with the tracks drawn on it. Nothing in it comes from a declared antenna aim. The
rail, the view window and the Tracks on/off control are shared by the scope and the wedge view; the Doppler,
Detections and Clear buffer controls belong to the scope and are hidden in the wedge view, and
the wedge view adds the [coverage area](#coverage-area) and the
[effective boresight](#effective-boresight) in the middle of the bar, the
[Arcs control](#the-arcs-control), a "24 h max-hold" chip and Reset wedge. The panel's `data-display`
attribute drives which controls and which body show (`.dd-only`, `.wedge-only`, and
`.no-stored` / `.stored-only` for Stored Detections). The scope is
not redrawn while hidden, since a Plotly redraw costs the same whether or not it is seen.

Every shape except the effective boresight line arrives ready made from retina-tracker, which
owns the maths (retina-tracker's `docs/coverage-wedge.md`). The page draws what it is given:

| Layer | Source | Drawn as |
| --- | --- | --- |
| The wedge | `GET /tracker/coverage`, polled every 30 s | Green lobes, each 5 degree slice drawn edge to edge at its held range |
| Close-in slices | the same (`close_lobes`) | The same shape, much lighter with a dashed edge: slices held under `close_in_km` (10 km), which are mostly aircraft overhead rather than the antenna's pattern |
| Effective boresight | worked out in the page from the same (`held_km`, `close_in`) | A dark dotted line from the receiver, a little past the lobe it is taken from. Not drawn until the wedge holds an hour and 10 aircraft. See [Effective boresight](#effective-boresight) |
| Receiver, transmitter, baseline | the same | RX ring, TX triangle, dashed line |
| Processed range limit | the same (`span_ring`) | A grey dashed ellipse: the furthest bistatic range blah2 processes (`delayMax`). Absent when the node does not state one |
| Labelled tracks | the stream's `lat`/`lon` columns | A trail through the verified positions, broken where they stop for over 15 s; an aircraft glyph with the hex while live (newest point under 15 s old), a small ring at the end otherwise |
| Unlabelled tracks | `GET /tracker/coverage/arcs?window=`, polled every 5 s | The delay ellipse at the newest point: solid inside the wedge, faint and dashed outside it |

A slice holds the second-furthest range that two different aircraft reached in the last 24
hours, so one wrong ADS-B match cannot push the wedge out, and the hold slides rather than
resetting on a schedule. An unlabelled arc is solid where it crosses proven coverage, which is
where the node is known to see, not where the target is known to be: the target can be anywhere
on the arc. Arcs are flat (target altitude is ignored), so a labelled aircraft sits a few
kilometres off its own arc, more at altitude and close in.

The footer has the legend and the wedge's evidence: "Last 24 h", or "Since reset at ..." or
"Since ..." when the record is younger than the hold (judged on the node's clock, `now_ms`),
with the number of aircraft and proven slices, how many of those are close-in ("30 close-in"),
and how many slices reach the processed range limit ("3 at the processed range limit"). Those slices reach as far as the node's delay setting
lets anything reach, so their range says nothing about the antenna; on a short-baseline node the
main lobe sat there. retina-tracker decides which slices count (`limited`), see its
`docs/coverage-wedge.md`.

Close-in slices stay proven and counted; they are only drawn differently. On a test node they
ringed the receiver in almost every direction at 1-8 km, from aircraft at a median 45 degrees
elevation, which a flat map cannot tell from the horizontal pattern. retina-tracker's
`docs/coverage-wedge.md` ("Close-in slices") has the measurement; drawing elevation properly is
for the 3D wedge.

A notice over the map explains an empty or missing wedge rather than showing a bare map:
before any slice is proven, after a reset (manual, or because the receiver or transmitter
moved), when the node has no receiver and transmitter position, when the sidecar answers 404 or
503 (a retina-tracker without the wedge), and when it is unreachable (502). The proxies relay
the sidecar's status so the page can tell these apart.

The basemap is CARTO's light tiles with the same key handling as the setup wizard
(`withCartoKey` is duplicated in `static/tracker-wedge.js` and must match `static/setup.js`; see
[setup-wizard.md](setup-wizard.md#basemap-key)). The map fits the receiver, transmitter and wedge
the first time it has a geometry. Before any slice is proven it fits a 120 km box around the
receiver instead, and it refits once, to the lobes, when the first ones appear. After that it
keeps the viewer's pan and zoom. Fitting the box alone left a short-range wedge small in the
middle of the map.

### Coverage area

The middle of the toolbar states the ground area of the proven coverage, for example
"≈ 1,315 km² proven coverage", in km² or square miles with the [Units](#units) control: a whole
number from 10 up and two significant figures below ("≈ 4.4 km²"), so a wedge of a few close-in
slices never reads as zero. It is the
area of the rings the map draws, `lobes` and `close_lobes` together, so it always agrees with the
green shapes: close-in slices count, and so do slices at the processed range limit. Slices are
sectors about the receiver and never overlap, so the rings are summed. `ringAreaKm2` in
`static/tracker-wedge.js` measures each ring on a sphere; retina-tracker serves no area. This
and the [effective boresight](#effective-boresight) are the only arithmetic the page does on the wedge.

It is an estimate, and the "≈" says so: it is the flat map's area (target altitude is ignored,
as for the arcs), each slice is a whole 5 degree sector out to its held range, and it describes
the last 24 hours. It grows as aircraft pass and shrinks with no reset and no traffic, as the
passes that set a slice age out of the sliding hold and the slice falls back or closes; quiet
hours overnight can take it down sharply without anything being wrong. Reset wedge clears it.
It survives a tracker restart, because the wedge is saved on the node and reloaded. It is
hidden rather than zero while no slice is proven, when the node has no geometry and when the
coverage cannot be read; the notice over the map says why.

It is not valid for a wedge that crosses the 180° meridian: retina-tracker wraps longitudes to
±180°, and `ringAreaKm2` sums longitude differences, so such a ring measures far too large. The
map's polygons are already wrong there too.

### Effective boresight

Beside the area the toolbar states the direction this node sees best, for example
"≈ 65° ENE effective boresight": a whole degree clockwise from true north and the nearest of 16
compass points. The map draws it as a dark dotted line from the receiver, 12% longer than the
lobe's furthest slice so its end shows beyond the green, and the legend has a key for it.

It is called effective because it is the centre of what the node detected, whichever way the
antenna is aimed. The wedge is still not told where the antenna points: no declared aim enters
it. `boresightOf` in `static/tracker-wedge.js` works it out from `held_km`, `close_in`,
`bin_deg`, `aircraft`, `now_ms` and `since_ms`. It is the one wedge figure the page computes
rather than draws; `TestEffectiveBoresightMaths` in `tests/test_tracker_routes.py` runs it under
Node (skipped where `node` is not installed) on hand-built wedges:

1. Close-in slices are left out. They are mostly aircraft overhead, in every direction (see
   above), and say nothing about the horizontal pattern.
2. The remaining proven slices are grouped into lobes. A gap of up to two unproven slices
   (10 degrees) does not end a lobe, since a bearing nobody flew along in 24 hours is common; a
   wider gap does. A lobe lying across north is one lobe.
3. The lobe with the greatest total of held range squared, which is its area, is the main lobe.
   A back lobe or a side lobe is ignored rather than averaged in, which would drag the answer
   toward it. But the main lobe must hold at least 60% of the area outside close-in (see
   below), so a weaker lobe is only ignored when it really is weaker.
4. The boresight is the circular mean of that lobe's slice centres, each weighted by its held
   range squared: the bearing the lobe's area is centred on.

The centre was chosen over the single longest slice because the longest slice moves by a whole
5 degrees at a time, and is meaningless where the lobe is flat against the
[processed range limit](#wedge-view), as on a short-baseline node. The centre moves smoothly,
uses every slice and is unchanged by a flat top. Weighting by range squared does lean it toward
the lobe's longest slices: nine slices at 40 km centre on 23°, and one more slice at 150 km on
the lobe's edge moves that to 38°.

Nothing is stated, and no line is drawn:

- until the wedge holds enough evidence: an hour (`now_ms - since_ms` reaches 3600 s, both the
  node's clock) and at least 10 aircraft (`aircraft`, the distinct aircraft behind the last
  24 hours of passes). A young or quiet wedge's centre jumps with every new slice, and a slice
  is proven by two aircraft, so the same two can prove a whole small lobe. After a restart the
  saved wedge keeps its age; after Reset wedge, or a wedge restarted because the receiver or
  transmitter moved, the hour starts again. A missing `now_ms` (an older tracker) states nothing;
- when the main lobe has fewer than six slices (30 degrees);
- when the main lobe holds under 60% of the area outside close-in. The focus test below sees
  only the main lobe, so without this two lobes of similar size (a Yagi's front and back, or
  traffic both sides of the baseline) would make the answer swing 180 degrees as one gained a
  kilometre, and an omnidirectional pattern split by a few 15 degree gaps would get a direction;
- when the main lobe is too wide to point anywhere: the weighted slices' mean resultant length
  is under 0.5, which is about 215 degrees of even coverage;
- whenever the area is hidden.

So an omnidirectional antenna states nothing: either its coverage is one wide lobe, which fails
the focus test, or gaps split it into lobes none of which holds 60%.

Once stated it is worked out again at each 30 s coverage poll. It can still move as the 24 hour
max-hold slides, and it disappears rather than jump when a second lobe grows to rival the
first. The thresholds (an hour, 10 aircraft, six slices, 60%, 0.5) are reasoned, not yet tuned
on real wedges.

It differs from the antenna's true aim wherever traffic or illumination is lopsided: the wedge
is the antenna's pattern multiplied by where aircraft fly and how well the transmitter lights
them, so a busy airway to one side pulls the centre that way. It is no better than the
traffic: read it to within a slice or two (5 to 10 degrees) at best, and less on a lobe with one
long slice, as above.

Elevation, the angle the antenna looks up, is not stated. `/tracker/coverage` carries no
altitude: a slice is a ground range. It needs retina-tracker to keep each verified detection's
elevation and signal strength, which is its 3D wedge work.

### The Arcs control

Arcs, in the wedge view's toolbar, turns the delay ellipses of unlabelled tracks `On` (the
default) or `Off`. With many unlabelled tracks the ellipses ring the receiver and transmitter
many times over and bury the map. ADS-B trails, the wedge and the processed range limit are
never affected, and Tracks off still hides everything.

The choice is this browser's, saved as `tracker.arcs`; anything but `off` reads as `On`. It
applies to the standing tracks only: a [replay](#replaying-a-track) always draws its own arc,
since otherwise replaying an unlabelled track with Arcs off would show nothing. The page still
polls `/tracker/coverage/arcs` while Arcs is off, so switching back draws at once.

### Replaying a track

In the wedge view, clicking a track's row expands it and replays its travel through the wedge
over a fixed 10 s, whatever its length, so a short pass and a long one are both watchable.
Clicking the row again stops a running replay, or replays a finished one; clicking another
track switches to it. There are no other controls. A panel over the map gives the track, the
replay clock (node time), progress, and elapsed against total.

The page fetches `GET /tracker/coverage/track/<id>` once per replay for each of the row's tracks
(once for an aircraft that was never [stitched](#stitched-tracks)) and replays their arcs as one,
in time order: at most 240 arcs spread evenly over each track, about 3 KB each. The replay fails
only when every fetch does. A labelled track's aircraft moves along its trail, drawn
solid behind it and dashed ahead, with the measured arc at that moment. An unlabelled track's arc
sweeps with an afterglow of four fading earlier arcs. Every other track fades while a replay
runs. The replay draws on its own Leaflet canvas, so a frame repaints only the replay.

Switching to the scope stops the replay. The Delay / Doppler view has no replay cursor: Plotly
redraws the whole scene on every call (see [Drawing performance](#drawing-performance)), which
an animation would do every frame.

### Resetting the wedge

Reset wedge opens a confirm dialog and POSTs `/tracker/coverage/reset`, which calls the
sidecar's `/coverage/reset`. It clears the wedge only: tracking, the history and the tracks on the
page are untouched, which is why it is separate from Clear buffer. Use it after moving or
re-aiming the antenna; otherwise the old lobe would hold for up to a day. The sidecar also
restarts the wedge by itself when the receiver or transmitter position changes. If the sidecar
does not confirm, the dialog says nothing was cleared and stays open.

## Stored Detections

The fourth display. retina-tracker keeps every confirmed track that took a detection beyond
±300 Hz of Doppler in a SQLite store on the node, with every detection the node classified from
10 s before the track to 10 s after, and every other track in that window. retina-tracker's
`docs/outside-store.md` has the trigger, the record format, the size limits and the roll-over.
This display reads that store; retina-gui keeps no copy, the same as for the live record.

It is offered to every owner, not only in developer mode. The records are deliberately
unfiltered: interference, shadow tracks and ADS-B aircraft are all kept, and the short
explanation above the table says so.

### What it shows

From the top of the panel:

- **Status line**: how many records the store holds and how much of its cap they use, from
  `/health`'s `outside` block, and when the newest started. It replaces the live stream's status
  line while this display is shown.
- **Explanation**: one paragraph saying what is kept and that nothing is filtered.
- **Filter chips**: All, ADS-B, No ADS-B, over the rows loaded. ADS-B is the only filter the
  list allows: the interference and shadow fractions are inside each compressed record, not in
  the list's summary columns, so filtering on them would mean fetching every record.
- **Table**, newest first: time (the track's first detection, in the viewer's time zone, UTC on
  hover), how long it lasted, peak Doppler with its sign, detections beyond the limit, points
  held (with a "partial" chip when the history had dropped some before the record was built),
  detections around it, ADS-B hex, track id ("trk-2 of trk-1" when the tracker joined it to an
  aircraft first tracked as another track) and record number. The swatch takes the aircraft's
  colour, as the live rail does. It scrolls inside about 300 px so the plot stays near the top. The heading of the limit column takes `limit_hz` from the list
  rather than assuming 300.
- **Load older**: the next 50, paged with the tracker's `before` cursor. Shown while the last
  page was full.
- **The open record**: its time, record number, track (and the aircraft's first track when it
  was joined to one) and chips, then a Delay / Doppler plot and a facts column.

The plot draws the track in its aircraft's colour, ringed where a detection went beyond the
limit, every other detection in the window by SNR band, as on the live scope, and the ±limit
lines dashed. Other tracks in the window are grey, except those the tracker
[stitched](#stitched-tracks) to the same aircraft (a neighbour whose `meta.stitch_id` matches the
record's `stitch_id`), which are drawn fainter in the aircraft's colour with their own key entry.
A track born after the record was stored is joined in the tracker later, so it can show grey
here even when the live rail has joined it. A second plot of Doppler against time was tried in
the first iteration and taken out on review.

The facts column comes from the record itself: duration, detections and frames, peak Doppler
and the range rate it means at the record's own centre frequency (300 Hz is a different speed
on each band), detections beyond the limit, mean SNR, the tracker's max velocity estimate, ADS-B hex, how many
detections and other tracks were around it, and how many of those are the same aircraft.
Speeds follow the Units toggle. A record the history could not give every point of carries the "partial" chip, in its heading and its row.

The record's `interference_fraction` and `shadow_fraction` are not shown. Both check the
tracker's own heuristics (whether its Doppler occupancy map or its shadow thresholds misfire at a
site; retina-tracker's `track.py` says how each is meant to be read), but beside an owner's track
they read as verdicts, such as "18% interference". They stay in every record and in
`/tracker/outside/<id>`.

The first row opens when the list loads. Selecting a row fetches that record (one to a few
hundred kB of JSON); the last six opened are kept in the browser, so going back to one does not
fetch it again. Each time the display is chosen the list reloads, so records stored since it
was last open appear; there is no polling while it is open.

### Why it draws the full span

The Doppler and Delay toggles, the View window, the Detections layer, Tracks on/off and Clear
buffer all act on the live stream and are hidden here. The only toolbar control left is Units.
Every stored record goes beyond ±300 Hz by definition, so drawing it in the narrow view hides
the part it was kept for. The plot uses the node's full span from [Axis bounds](#axis-bounds),
widened to fit the record's track if it reaches further (a record kept before a config change),
and autoscales when the node does not state its span. Plotly's own zoom still works within it.

### The routes

| Route | Sidecar | Notes |
| --- | --- | --- |
| `GET /tracker/outside?before=&limit=` | `GET /outside` | `before` and `limit` must be whole numbers from 1, up to 18 digits (the sidecar's own rule), or the route answers 400 without asking. `limit` is capped at 500, the sidecar's cap. |
| `GET /tracker/outside/<id>` | `GET /outside/<id>` | Flask's `int` converter is what keeps anything but a number out of the upstream path. |
| `GET /tracker/outside/status` | `GET /health` | Returns `{"outside": ...}`, 404 when `/health` has no `outside` block (a tracker without the store), 502 when unreachable. |

The first two relay the sidecar's status and body untouched (`_proxy_json`), so the page can
word each refusal. All three are reads: the store has no delete or annotate, and this display
adds none.

### What each answer means

| Answer to the list | The page says |
| --- | --- |
| 200, no records | Nothing stored yet, and when a track would appear |
| 404 | This node's tracker does not keep Stored Detections yet. The store arrived in a retina-tracker release after v0.6.0, so a node can run this page before its tracker has the routes |
| 503 naming "opening" | The store is opening, which takes seconds after a tracker restart on a full store. It tries again every 5 s |
| 503 with any other reason | Stored Detections is off on this node, with the sidecar's reason (for example a store that could not be opened, or a tracker started without one) |
| 502, or no answer | The tracker cannot be reached. It tries again every 10 s |

| Answer for one record | The page says |
| --- | --- |
| 404 | The record is no longer held: the oldest roll off when the store is full. Offers the newest |
| 500, or anything else | The record cannot be read, with the sidecar's reason. The others are unaffected |

The retries run only while the display is shown. Each was forced in a browser against a real
retina-tracker: the states by answering the list route with each status, the retry by stopping
the tracker and starting it again (the page recovered within one retry).

### Linking to a record

While Stored Detections is shown, the open record's id rides in the URL as `?record=<id>`
(`history.replaceState`, so it adds no Back step), and leaving the display removes it. Opening
`/tracker?record=<id>` shows Stored Detections on that record whatever display the browser last
used. Store ids are never reused, so a link keeps meaning the same record until it rolls off,
and then it shows the "no longer held" message rather than another record. The remembered
display (`tracker.display` in localStorage) can now be `stored`; a build without this display
reads that as the scope.

## Clearing the buffer

Clear buffer POSTs `/tracker/clear`, which calls the sidecar's `/history/clear`. It wipes the
record the page is drawn from without touching the tracker: tracking keeps running, so an
aircraft still overhead reappears within a few events. This lives in the sidecar because the
record does. The page does no local reset: clearing invalidates every cursor on the node, so
the stream's next message is a fresh empty snapshot.

## Legacy URL

The page was called Tracker Preview and nodes have been in the field under that name long
enough for `/tracker-preview` to be bookmarked, so it redirects permanently to `/tracker`
(keeping sub-paths and the query string). The redirect is a 308 rather than a 301 because
`/clear` is a POST and a 301 would let a browser turn it into a GET.
