# Approach warning (Warning Mode)

The pages call this **Warning Mode**; the code and this doc call it the approach warning.

A small box at the top right of every page when a track is closing on the node. Developer mode
only: it is part of the developer build, not the customer product.

## Where it lives

| File | Role |
| --- | --- |
| [src/approach.py](../../src/approach.py) | Decides which tracks are closing and what can be said about each. Pure functions over one stream snapshot. |
| [src/routes/tracker.py](../../src/routes/tracker.py) | `GET /tracker/approach.json`: reads one snapshot from the sidecar and returns the warnings. 404 outside [developer mode](config-editor.md#developer-mode). |
| [static/approach-warning.js](../../static/approach-warning.js) | Polls the route every second, draws the boxes, counts down between polls. |
| [templates/base.html](../../templates/base.html) | Loads the script in the `approach` block, in developer mode. `setup.html` blanks the block, so the wizard has no warning over it. |
| [templates/developer.html](../../templates/developer.html) | The Warning Mode section: the on/off switch and the Card units choice, both for this browser. |
| [static/common.css](../../static/common.css) | `.aw-*` |

## What the box shows

```
Object Detected: Possible Drone          x
Closest approach: not known
ETA                                 0:42
2500 ft+  ----------------------<
```

One card per object, up to three approaching at once, soonest first. Closing one lets the next
soonest approaching object take its place. The X closes that track's
card for the rest of the browser session (`sessionStorage`). Distances are in feet and miles
unless the [Units toggle](tracker.md#units) has been set to metric in that browser.

**Colour.** Green when ADS-B identifies the object, orange when it does not. A card keeps its
colour through every stage; it turns green only if ADS-B identifies the object later.

**The distance bar.** The bottom row is the object's distance now, a line whose length is that
distance as a share of the furthest it has been on this card, and a head: pointing in while it
closes, pointing out once it is moving away. The line always shows. While the object is near, a
warning sign is added beside the distance. The distance is
carried forward every half second from the last report at the last reported rate (`distanceNow`),
so the card moves between the one-second polls. A `+` after a distance means "at least": see
[What one node can say](#what-one-node-can-say).

## Stages

One card per track, whose text changes as the track does. The stages are kept in the page
(`update` in `approach-warning.js`); the route is stateless and only says, each poll, which tracks
are approaching (with `here` set near the closest point) and which are leaving.

| Stage | Title | Line 2 | Line 3 | Begins when |
| --- | --- | --- | --- | --- |
| Approaching | `Object Detected:` | `Closest approach: 500 ft`, or `not known` without ADS-B | `ETA` counting down | The route lists the track as approaching |
| Near | `Object Near:` | `Passing at: 500 ft` (the predicted closest approach, or without ADS-B the least distance seen) | `ETA` still counting, to `0:00`, then `Now` | The ETA is `HERE_WITHIN_S` (12 s) or less. Held while the object lingers within twice its nearest distance |
| Leaving | `Object Leaving:` | `Currently at: 1600 ft` | `Clears in` counting 30 s down | The route lists the track as leaving and the ETA ran out at least `HERE_HOLD_MS` (10 s) ago, so Near covers about 12 s before the closest point and 10 s after it; or at once if it turned away while still approaching |

The card is removed when Leaving has run `LEAVING_MS` (30 s). A track that comes back toward the
node returns to Approaching. A track that was only ever leaving gets no card.

**Across a page change.** A card that is near or leaving is no longer in the route's approaching
list, so a freshly loaded page could not rebuild it. The script saves the cards on screen to
`sessionStorage` (`approachWarning.cards`) after every poll, and a page that loads within
`CARRY_MS` (8 s) picks them up where they were: stage, clocks, distance and all.

**Track lost.** A card whose track has not been reported for `LOST_AFTER_MS` (2.5 s) is marked
`Track lost`, with a dashed edge and line, and keeps counting its ETA and distance down from the
last report. What happens next depends on how far out it was when it was lost:

| Lost while | The card goes |
| --- | --- |
| Approaching, with `LOST_FAR_S` (30 s) of ETA or less left | `LOST_GRACE_MS` (3 s) after the ETA runs out, if the track has not come back |
| Approaching, with more than that left | after `LOST_FAR_MS` (10 s) with no track, so a short-lived track far out does not hold a card for minutes |
| Near or leaving | after `LOST_LEAVING_MS` (5 s) |

If the
track is reported again under the same id the mark comes off. A target the tracker picks up again
under a new id gets a new card.

## Minimized cards

Each card has a minimize button beside its X. A minimized card is one line: the label, the
distance with its direction head, and the same time the full card shows, still counting.

```
Possible Plane              2050 ft+ <   0:35      +  x
```

`layout` in `approach-warning.js` decides each card's size after every poll and on a window resize:

1. A card the viewer minimized stays minimized; a card the viewer opened again stays open. The
   choice is kept for the browser session (`approachWarning.size`), so it survives a page change.
2. If the stack would then run past the bottom of the window, the cards nobody has opened by hand
   are minimized from the bottom of the stack up, which is leaving cards first and then the
   furthest approaching, until it fits. When there is room again they open by themselves.
3. If it still does not fit (many cards opened by hand, or a very short window), the stack scrolls.

The pill counts every card, minimized or not.

## The pill

A small pill in the top bar (`buildPill` and `paintPill` in `approach-warning.js`), placed after
the bar's spacer so it sits beside the Network Map and Dashboard button. The bar is sticky and is
on every page, Summary included, so the pill is in view wherever the page is scrolled. It answers
the question a quiet screen cannot: is the warning on and being fed?

| Pill | When |
| --- | --- |
| Green dot, `Warning Mode` | On, the route answered and the tracker with it; nothing on a card |
| Green, with a number | On, that many cards showing (any stage) |
| Amber, `Warning Mode: no tracker` | On, but the route said the tracker did not answer, or the route itself could not be reached |
| Not shown | Switched off in this browser, outside developer mode, or on the setup wizard |

It is redrawn after every poll, so it goes amber within a second or two of the tracker stopping.
Clicking it opens the Warning Mode section of the Developer tab. A page with no top bar gets the
pill fixed at the top right instead.

## What one node can say

One node measures, for each track, the bistatic range (tower to target to node, less the tower to
node distance) and how it changes. That is a distance along an ellipse, not a position or a
heading. So there are two kinds of answer, and the box words them differently:

| The track has | Closest approach | ETA | Distances | `basis` |
| --- | --- | --- | --- | --- |
| ADS-B positions (`lat`, `lon` on its recent points) | From a straight-line fit of the positions against the receiver's own position | The time to that closest point | The true distance from the node | `position` |
| Only delay | `not known` | The bistatic range divided by its closing rate: the earliest it could arrive | Half the bistatic range, the nearest the object can be, shown with a `+` | `range` |

A real closest approach for a target without ADS-B needs two nodes seeing the same target, and
their two ellipses intersected. Nothing here does that: each node warns from its own tracks only.

### The label

| The track | Label |
| --- | --- |
| Has an `adsb_hex`, category A7 | `Helicopter, ADS-B Confirmed` |
| Has an `adsb_hex`, category A1 to A6 | `Plane, ADS-B Confirmed` |
| Has an `adsb_hex`, category B6 | `Drone, ADS-B Confirmed` |
| Has an `adsb_hex`, any other or no category | `Aircraft, ADS-B Confirmed` |
| No ADS-B, slow and near | `Possible Drone` |
| No ADS-B, otherwise | `Possible Plane` |

The stream carries no aircraft kind, so the category comes from the tar1090 server named in
`truth.adsb.tar1090`: `_adsb_categories` in `routes/tracker.py` reads its `/data/aircraft.json`,
only when a track is ADS-B matched, with a 1.5 s timeout and a 15 s cache. If that fails the
aircraft is still confirmed, as `Aircraft`, rather than guessed at.

Without ADS-B the label is a guess from speed and range: `Possible Drone` when the bistatic range
has never changed faster than `DRONE_MAX_RATE_MPS` (the fitted closing rate and the track's
`max_velocity_ms`) inside `DRONE_MAX_RANGE_M`. A slow or distant aircraft crossing at an angle can
read as a drone, and a helicopter without ADS-B cannot be told from a plane. A card that has said
`Possible Plane` does not go back to `Possible Drone` as the target slows.

## Which tracks count

In `approach.py`, all tunable at the top of the file:

| Rule | Value | Why |
| --- | --- | --- |
| Seen within | `LIVE_WITHIN_S` 6 s | A track that has stopped updating is not coming |
| Judged on | the last `FIT_WINDOW_S` 12 s, at least `MIN_POINTS` 5 points over `MIN_SPAN_S` 3 s | A slope through fewer is noise |
| Closing at least | `MIN_CLOSING_MPS` 3 m/s | Range jitter on a hovering or steady track fits a small slope too |
| Arriving within | `MAX_ETA_S` 10 minutes | |
| Reported | the soonest `MAX_WARNINGS` 8 | The page shows three approaching cards at once (`MAX_APPROACHING` in the script), so that closing one lets the next soonest in |

The closing rate is the least-squares slope of delay against time, not the Doppler column, so it
does not depend on the Doppler sign convention. An ADS-B track already past its closest point
falls through to the range rule, which reports it only if its bistatic range is still shrinking.
A live track whose range is opening by at least the same rate is listed under `leaving`.

## The route

`/tracker/approach.json` opens the sidecar's stream with a 60 s window, takes the first message
and hangs up, as `/tracker/data.json` does. The answer is cached for `APPROACH_CACHE_S` (0.8 s), so
several tabs polling share one upstream read. An unreachable tracker answers
`{"available": false, "warnings": [], "leaving": []}` rather than an error, and the boxes clear. It reads the
receiver's position from the merged config's `location.rx`. It writes nothing.

## State

| State | Where | Who else uses it |
| --- | --- | --- |
| `approachWarning.off` | `localStorage`, per browser | Written by the Developer tab's switch, read by the script |
| `approachWarning.dismissed` | `sessionStorage`, the last 200 closed track ids | The script only |
| `approachWarning.cards` | `sessionStorage`, the cards on screen as of the last poll | The script only |
| `approachWarning.size` | `sessionStorage`, `min` or `max` for the last 200 cards the viewer sized by hand | The script only |
| `display.units` | `localStorage` | Written by the Units toggle (`static/units.js`) and by the Developer tab's Card units choice; read by the script. Unset reads as feet and miles on the cards, and as metric on the Tracker |

Nothing is stored on the node.

## Tests

`tests/test_approach.py`: the rules above against built tracks, the route in and out of developer
mode and with the tracker down, and that the script is on every page in developer mode only.
