"""Which tracks are closing on the node, for the approach warning.

Pure functions over one snapshot of the tracker stream, so they can be tested
without a radar. What one node can and cannot say about an approaching target
is the reason for the two kinds of answer here.
See docs/features/approach-warning.md#what-one-node-can-say.
"""

import math

# A track must have been seen this recently to count as live, and is judged
# on its points from this long a stretch.
LIVE_WITHIN_S = 6.0
FIT_WINDOW_S = 12.0
MIN_POINTS = 5
MIN_SPAN_S = 3.0
# Slower closing than this is not reported: range jitter fits a slope too.
MIN_CLOSING_MPS = 3.0
MAX_ETA_S = 600.0
# How many approaching tracks are reported. The page shows the soonest three that
# have not been closed, so it is sent more than three.
MAX_WARNINGS = 8
# The card says "here" from this long before the closest point. The page
# holds it there and then watches the target leave. See the doc's Stages.
HERE_WITHIN_S = 12.0
# With no ADS-B: a track whose bistatic range never changed faster than this,
# inside this range, is called a possible drone. A guess. See the doc.
DRONE_MAX_RATE_MPS = 45.0
DRONE_MAX_RANGE_M = 10_000.0
EARTH_RADIUS_M = 6_371_000.0


def _fit(ts, ys):
    """Least-squares slope and the fitted value at the last t."""
    n = len(ts)
    mt, my = sum(ts) / n, sum(ys) / n
    var = sum((t - mt) ** 2 for t in ts)
    if var <= 0:
        return None, None
    slope = sum((t - mt) * (y - my) for t, y in zip(ts, ys)) / var
    return slope, my + slope * (ts[-1] - mt)


def _local_xy(lat, lon, lat0, lon0):
    """Metres east and north of (lat0, lon0). Flat-earth, fine at these ranges."""
    x = math.radians(lon - lon0) * EARTH_RADIUS_M * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * EARTH_RADIUS_M
    return x, y


def _recent(track, newest_ms):
    """The track's points in the fit window as rows (t s, delay km, lat, lon),
    or None when the track is not live."""
    t = track.get("t") or []
    delay = track.get("delay") or []
    if not t or len(delay) != len(t) or newest_ms - t[-1] > LIVE_WITHIN_S * 1000:
        return None
    lat = track.get("lat") or [None] * len(t)
    lon = track.get("lon") or [None] * len(t)
    rows = [(t[i] / 1000.0, delay[i], lat[i] if i < len(lat) else None, lon[i] if i < len(lon) else None)
            for i in range(len(t))
            if t[-1] - t[i] <= FIT_WINDOW_S * 1000 and isinstance(delay[i], (int, float))]
    if len(rows) < MIN_POINTS or rows[-1][0] - rows[0][0] < MIN_SPAN_S:
        return None
    return rows


def _from_positions(rows, rx):
    """Closest approach and time to it from ADS-B positions, or None."""
    if not rx:
        return None
    fixes = [(t, *_local_xy(la, lo, rx[0], rx[1])) for t, _, la, lo in rows
             if isinstance(la, (int, float)) and isinstance(lo, (int, float))]
    if len(fixes) < MIN_POINTS or fixes[-1][0] - fixes[0][0] < MIN_SPAN_S:
        return None
    ts = [f[0] for f in fixes]
    vx, x = _fit(ts, [f[1] for f in fixes])
    vy, y = _fit(ts, [f[2] for f in fixes])
    if vx is None or vy is None:
        return None
    speed2 = vx * vx + vy * vy
    if speed2 < MIN_CLOSING_MPS ** 2:
        return None
    eta = -(x * vx + y * vy) / speed2
    if eta <= 0:
        return None  # already past its closest point
    now_m = math.hypot(x, y)
    return {"eta_s": eta, "closest_m": math.hypot(x + vx * eta, y + vy * eta),
            "now_m": now_m, "basis": "position",
            # How fast the distance itself is shrinking, for the page to count it down.
            "rate_mps": -(x * vx + y * vy) / now_m if now_m > 0 else 0.0}


def _from_range(rows):
    """What the bistatic range alone says: how soon it could run out."""
    slope_kmps, delay_km = _fit([r[0] for r in rows], [r[1] for r in rows])
    if slope_kmps is None or delay_km is None or delay_km <= 0:
        return None
    closing = -slope_kmps * 1000.0
    if closing < MIN_CLOSING_MPS:
        return None
    range_m = delay_km * 1000.0
    # A target at bistatic range d is at least d/2 from the receiver.
    return {"eta_s": range_m / closing, "closest_m": None, "now_m": range_m / 2.0,
            "basis": "range", "closing_mps": closing, "range_m": range_m, "rate_mps": closing / 2.0}


def _kind(track, found, categories=None):
    """The card's label. With ADS-B it is confirmed, and the emitter category
    (when the ADS-B source gave one) says which kind; without, it is a guess."""
    meta = track.get("meta") or {}
    hex_id = meta.get("adsb_hex")
    if hex_id:
        category = str((categories or {}).get(str(hex_id).lower()) or "").upper()
        if category == "A7":
            name = "Helicopter"
        elif category == "B6":
            name = "Drone"
        elif category[:1] == "A" and category[1:] in ("1", "2", "3", "4", "5", "6"):
            name = "Plane"
        else:
            name = "Aircraft"   # confirmed by ADS-B, kind not stated
        return f"{name}, ADS-B Confirmed"
    peak = meta.get("max_velocity_ms")
    rate = max(found.get("closing_mps") or 0.0, peak if isinstance(peak, (int, float)) else 0.0)
    slow = rate <= DRONE_MAX_RATE_MPS
    near = (found.get("range_m") or 2 * found["now_m"]) <= DRONE_MAX_RANGE_M
    return "Possible Drone" if slow and near else "Possible Plane"


def _leaving(rows, rx):
    """Where a track that is moving away is, and how fast it is going, or None
    if it is not moving away. From its positions when it has them."""
    fixes = [(t, *_local_xy(la, lo, rx[0], rx[1])) for t, _, la, lo in rows
             if rx and isinstance(la, (int, float)) and isinstance(lo, (int, float))]
    if len(fixes) >= MIN_POINTS and fixes[-1][0] - fixes[0][0] >= MIN_SPAN_S:
        ts = [f[0] for f in fixes]
        vx, x = _fit(ts, [f[1] for f in fixes])
        vy, y = _fit(ts, [f[2] for f in fixes])
        if vx is not None and vy is not None:
            now_m = math.hypot(x, y)
            opening = (x * vx + y * vy) / now_m if now_m > 0 else 0.0
            if opening >= MIN_CLOSING_MPS:
                return {"now_m": now_m, "rate_mps": opening, "basis": "position"}
    slope_kmps, delay_km = _fit([r[0] for r in rows], [r[1] for r in rows])
    if slope_kmps is None or delay_km is None or slope_kmps * 1000.0 < MIN_CLOSING_MPS:
        return None
    return {"now_m": max(delay_km, 0.0) * 1000.0 / 2.0, "rate_mps": slope_kmps * 1000.0 / 2.0, "basis": "range"}


def assess(snapshot, rx=None, now_ms=None, categories=None):
    """Both lists the page needs from one snapshot: (approaching, leaving).

    approaching is as approaching() returns it, each with `here` set once the
    closest point is HERE_WITHIN_S away or less. leaving is every live track
    that is moving away: id, now_m, rate_mps and basis. The page shows a leaving
    card only for a track it has already warned about. categories maps a
    lower-case ADS-B hex to its emitter category ("A7" is a rotorcraft).
    """
    tracks = (snapshot or {}).get("tracks") or {}
    newest = max((tr["t"][-1] for tr in tracks.values() if tr.get("t")), default=None)
    if newest is None:
        return [], []
    if now_ms is not None:
        newest = now_ms
    out, leaving = [], []
    for track_id, track in tracks.items():
        rows = _recent(track, newest)
        if rows is None:
            continue
        # A fit says where the track was at its last point. Carried forward to now, so the
        # page does not step back to an old distance every time it asks.
        age = max(0.0, min(LIVE_WITHIN_S, newest / 1000.0 - rows[-1][0])) if now_ms is not None else 0.0
        found = _from_positions(rows, rx) or _from_range(rows)
        if found is not None:
            found["eta_s"] = max(0.0, found["eta_s"] - age)
            found["now_m"] = max(found["closest_m"] or 0.0, found["now_m"] - found["rate_mps"] * age)
        if found is None:
            away = _leaving(rows, rx)
            if away is not None:
                away["now_m"] += away["rate_mps"] * age
                leaving.append({"id": track_id, "now_m": round(away["now_m"]),
                                "rate_mps": round(away["rate_mps"], 1), "basis": away["basis"]})
            continue
        if found["eta_s"] > MAX_ETA_S:
            continue
        out.append({
            "id": track_id, "kind": _kind(track, found, categories), "basis": found["basis"],
            "eta_s": round(found["eta_s"], 1), "here": found["eta_s"] <= HERE_WITHIN_S,
            "closest_m": None if found["closest_m"] is None else round(found["closest_m"]),
            "now_m": round(found["now_m"]), "rate_mps": round(found["rate_mps"], 1),
            "confirmed": bool((track.get("meta") or {}).get("adsb_hex")),
        })
    out.sort(key=lambda w: w["eta_s"])
    return out[:MAX_WARNINGS], leaving


def approaching(snapshot, rx=None, now_ms=None, categories=None):
    """The approaching tracks alone, soonest first. See assess()."""
    return assess(snapshot, rx, now_ms, categories)[0]
