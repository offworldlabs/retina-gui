"""Tests for the approach warning: which tracks count as closing, what is
said about them, and that it exists only in developer mode.
See docs/features/approach-warning.md.
"""

import json

import pytest

import approach
import routes.tracker as tracker

NOW = 1_800_000_000_000
RX = (40.0, -100.0)   # invented


def track(delays_km, step_s=1.0, ago_s=0.0, **extra):
    n = len(delays_km)
    t = [NOW - int((ago_s + (n - 1 - i) * step_s) * 1000) for i in range(n)]
    return {"t": t, "delay": list(delays_km), "doppler": [0] * n, "snr": [12] * n, "meta": {}, **extra}


def closing(start_km, rate_mps, n=10):
    return [start_km - i * rate_mps / 1000.0 for i in range(n)]


def one(tracks, rx=None):
    return approach.approaching({"tracks": tracks}, rx, now_ms=NOW)


def test_a_slow_near_closing_track_is_a_possible_drone_with_no_closest_approach():
    (w,) = one({"a": track(closing(2.0, 15))})
    assert w["kind"] == "Possible Drone" and w["basis"] == "range"
    assert w["closest_m"] is None
    # Fitted range now is 1.865 km: at least half that away, and 1865 m / 15 m/s to run out.
    assert w["now_m"] == pytest.approx(932, abs=2)
    assert w["eta_s"] == pytest.approx(124.3, abs=0.5)


def test_a_fast_or_far_track_without_adsb_is_a_possible_plane():
    (fast,) = one({"a": track(closing(8.0, 120))})
    (far,) = one({"a": track(closing(20.0, 40))})
    assert fast["kind"] == "Possible Plane" and far["kind"] == "Possible Plane"


def test_a_track_that_peaked_fast_earlier_is_not_called_a_drone():
    tr = track(closing(2.0, 15))
    tr["meta"] = {"max_velocity_ms": 90}
    assert one({"a": tr})[0]["kind"] == "Possible Plane"


@pytest.mark.parametrize("delays", [
    [2.0] * 10,                        # steady
    [2.0 + i * 0.02 for i in range(10)],  # opening
    closing(2.0, 1),                   # closing slower than the floor
])
def test_a_track_that_is_not_closing_is_not_warned_about(delays):
    assert one({"a": track(delays)}) == []


def test_a_stale_or_short_track_is_not_warned_about():
    assert one({"a": track(closing(2.0, 15), ago_s=20)}) == []
    assert one({"a": track(closing(2.0, 15, n=3))}) == []
    assert one({"a": track(closing(2.0, 15, n=6), step_s=0.3)}) == []  # under 3 s of history


def test_an_arrival_too_far_off_is_not_warned_about():
    assert one({"a": track(closing(30.0, 20))}) == []  # 25 minutes


def test_an_adsb_track_gets_a_real_closest_approach_and_eta():
    """Flying due west at 100 m/s along a line 2 km north of the node, from 10 km east."""
    n = 10
    lat = [RX[0] + 2000 / 111_195.0] * n
    east_m = [10_000 - 100 * i for i in range(n)]
    lon = [RX[1] + m / (111_195.0 * 0.766) for m in east_m]   # cos(40 deg)
    tr = track([15.0] * n, lat=lat, lon=lon)
    tr["meta"] = {"adsb_hex": "a1b2c3"}
    (w,) = one({"a": tr}, RX)
    assert w["kind"] == "Aircraft, ADS-B Confirmed" and w["basis"] == "position"
    assert w["closest_m"] == pytest.approx(2000, rel=0.02)
    assert w["eta_s"] == pytest.approx(91, abs=2)


def test_an_adsb_track_past_its_closest_point_falls_back_to_range_and_so_to_nothing():
    n = 10
    lat = [RX[0] + 2000 / 111_195.0] * n
    lon = [RX[1] - (1000 + 100 * i) / (111_195.0 * 0.766) for i in range(n)]
    tr = track([15.0 + 0.1 * i for i in range(n)], lat=lat, lon=lon)
    assert one({"a": tr}, RX) == []


def test_the_soonest_are_returned_in_order_up_to_the_limit():
    """More than the three the page shows, so closing a card lets the next one in."""
    tracks = {str(i): track(closing(1.0 + i * 0.5, 15)) for i in range(10)}
    out = one(tracks)
    assert [w["id"] for w in out] == [str(i) for i in range(approach.MAX_WARNINGS)]
    assert approach.MAX_WARNINGS > 3


def test_malformed_tracks_are_skipped():
    assert one({"a": {"t": [NOW], "delay": []}, "b": {}, "c": track([None] * 10)}) == []
    assert approach.approaching(None) == [] and approach.approaching({}) == []


# ── The route and the page ─────────────────────────────────────


class _Upstream:
    def __init__(self, snapshot): self.line = "data: " + json.dumps(snapshot)
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def raise_for_status(self): pass
    def iter_lines(self, decode_unicode=False): return iter(["event: snapshot", self.line])


@pytest.fixture
def stream(monkeypatch):
    monkeypatch.setitem(tracker._approach_cache, "body", None)
    monkeypatch.setitem(tracker._category_cache, "at", 0.0)
    monkeypatch.setattr(tracker.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(tracker.requests, "get",
                        lambda *a, **k: _Upstream({"tracks": {"a": track(closing(2.0, 15))}}))


def test_the_route_is_a_404_outside_developer_mode(app_client, stream):
    assert app_client.get("/tracker/approach.json").status_code == 404


def test_the_route_reports_the_warnings(app_client, developer_mode, stream):
    body = app_client.get("/tracker/approach.json").get_json()
    assert body["available"] is True
    assert [w["kind"] for w in body["warnings"]] == ["Possible Drone"]


def test_an_unreachable_tracker_is_reported_not_raised(app_client, developer_mode, monkeypatch):
    import requests

    def refuse(*a, **k):
        raise requests.ConnectionError("refused")
    monkeypatch.setitem(tracker._approach_cache, "body", None)
    monkeypatch.setattr(tracker.requests, "get", refuse)
    assert app_client.get("/tracker/approach.json").get_json() == {"available": False, "warnings": [], "leaving": []}


@pytest.mark.parametrize("url", ["/", "/config", "/config/node", "/developer", "/summary"])
def test_the_script_is_on_every_page_in_developer_mode_only(app_client, temp_dir, url):
    import os
    assert "approach-warning.js" not in app_client.get(url, follow_redirects=True).data.decode()
    open(os.path.join(temp_dir, "developer-mode"), "w").close()
    assert "approach-warning.js" in app_client.get(url, follow_redirects=True).data.decode()


# ── Stages: here, and leaving ──────────────────────────────────


def test_a_track_about_to_arrive_is_marked_here():
    (soon,) = one({"a": track(closing(0.25, 15))})     # about 8 s out
    (later,) = one({"a": track(closing(2.0, 15))})
    assert soon["here"] is True and later["here"] is False


def test_an_opening_track_is_listed_as_leaving_with_its_distance():
    opening = [1.0 + i * 0.02 for i in range(10)]
    warnings, leaving = approach.assess({"tracks": {"a": track(opening), "b": track([2.0] * 10)}}, now_ms=NOW)
    assert warnings == []
    assert leaving == [{"id": "a", "now_m": pytest.approx(590, abs=2), "rate_mps": pytest.approx(10, abs=0.2),
                        "basis": "range"}]


def test_the_route_carries_the_leaving_list(app_client, developer_mode, stream):
    assert app_client.get("/tracker/approach.json").get_json()["leaving"] == []


# ── ADS-B confirmed labels ─────────────────────────────────────


@pytest.mark.parametrize("category, label", [
    ("A7", "Helicopter, ADS-B Confirmed"),
    ("A3", "Plane, ADS-B Confirmed"),
    ("B6", "Drone, ADS-B Confirmed"),
    ("C1", "Aircraft, ADS-B Confirmed"),
    (None, "Aircraft, ADS-B Confirmed"),
])
def test_an_adsb_track_is_confirmed_and_named_by_its_category(category, label):
    tr = track(closing(8.0, 60))
    tr["meta"] = {"adsb_hex": "A1B2C3"}
    categories = {"a1b2c3": category} if category else {}
    (w,) = approach.approaching({"tracks": {"a": tr}}, now_ms=NOW, categories=categories)
    assert w["kind"] == label


def test_the_route_looks_the_category_up_on_the_tar1090_server(app_client, developer_mode, monkeypatch):
    tr = track(closing(8.0, 60))
    tr["meta"] = {"adsb_hex": "a1b2c3"}
    asked = []

    class _Json:
        def raise_for_status(self): pass
        def json(self): return {"aircraft": [{"hex": "a1b2c3", "category": "A7"}, {"hex": "ffffff"}]}

    def get(url, **kwargs):
        if url.endswith("/data/aircraft.json"):
            asked.append(url)
            return _Json()
        return _Upstream({"tracks": {"a": tr}})
    monkeypatch.setitem(tracker._approach_cache, "body", None)
    monkeypatch.setitem(tracker._category_cache, "at", 0.0)
    monkeypatch.setattr(tracker.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(tracker.requests, "get", get)
    body = app_client.get("/tracker/approach.json").get_json()
    assert [w["kind"] for w in body["warnings"]] == ["Helicopter, ADS-B Confirmed"]
    assert asked and asked[0].startswith("http://")


def test_a_failed_category_lookup_still_confirms_the_aircraft(app_client, developer_mode, monkeypatch):
    import requests as rq
    tr = track(closing(8.0, 60))
    tr["meta"] = {"adsb_hex": "a1b2c3"}

    def get(url, **kwargs):
        if url.endswith("/data/aircraft.json"):
            raise rq.ConnectionError("refused")
        return _Upstream({"tracks": {"a": tr}})
    monkeypatch.setitem(tracker._approach_cache, "body", None)
    monkeypatch.setitem(tracker._category_cache, "at", 0.0)
    monkeypatch.setattr(tracker.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(tracker.requests, "get", get)
    body = app_client.get("/tracker/approach.json").get_json()
    assert [w["kind"] for w in body["warnings"]] == ["Aircraft, ADS-B Confirmed"]


def test_each_warning_says_how_fast_the_distance_is_closing_and_whether_adsb_confirms_it():
    (w,) = one({"a": track(closing(2.0, 15))})
    assert w["rate_mps"] == pytest.approx(7.5, abs=0.1) and w["confirmed"] is False   # half the bistatic rate
    tr = track(closing(8.0, 60))
    tr["meta"] = {"adsb_hex": "a1b2c3"}
    assert one({"a": tr})[0]["confirmed"] is True


def test_an_adsb_track_flying_away_is_leaving_at_its_true_distance():
    n = 10
    lat = [RX[0]] * n
    lon = [RX[1] + (3000 + 100 * i) / (111_195.0 * 0.766) for i in range(n)]   # due east, outbound at 100 m/s
    tr = track([9.0] * n, lat=lat, lon=lon)
    _, leaving = approach.assess({"tracks": {"a": tr}}, RX, now_ms=NOW)
    assert leaving[0]["basis"] == "position"
    assert leaving[0]["now_m"] == pytest.approx(3900, rel=0.02) and leaving[0]["rate_mps"] == pytest.approx(100, rel=0.03)


def test_an_estimate_is_carried_forward_from_the_last_point_to_now():
    """The last point is 2 s old: at 15 m/s of bistatic range that is 15 m nearer and 2 s sooner."""
    (fresh,) = one({"a": track(closing(2.0, 15))})
    (stale,) = one({"a": track(closing(2.0, 15), ago_s=2)})
    assert stale["eta_s"] == pytest.approx(fresh["eta_s"] - 2, abs=0.1)
    assert stale["now_m"] == pytest.approx(fresh["now_m"] - 15, abs=1)
    opening = [1.0 + i * 0.02 for i in range(10)]
    _, a = approach.assess({"tracks": {"a": track(opening)}}, now_ms=NOW)
    _, b = approach.assess({"tracks": {"a": track(opening, ago_s=2)}}, now_ms=NOW)
    assert b[0]["now_m"] == pytest.approx(a[0]["now_m"] + 20, abs=1)
