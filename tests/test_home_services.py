"""Tests for the Home page's service cards: which there are, and in what order."""

import re


def card_names(body):
    services = body.split('<div class="svc-grid">')[-1].split("</section>")[0]
    return re.findall(r'<div class="svc-name">([^<]*)</div>', services)


def test_the_cards_run_from_the_live_views_to_the_controller(app_client):
    """Controller is the last of the node's own cards: it is the way into
    everything the others do not cover. Fleet Map, which leaves the node,
    follows it. Demo mode, because the cards are only drawn once the radar is
    installed."""
    body = app_client.get("/?demo=1").data.decode()
    assert card_names(body) == ["Passive Radar", "ADS-B Map", "Tracker", "Controller", "Fleet Map"]


def test_the_tracker_card_says_how_much_it_keeps(app_client):
    body = app_client.get("/?demo=1").data.decode()
    tracker = body.split('<div class="svc-name">Tracker</div>')[1].split("</a>")[0]
    assert "Live &amp; 4hr Track Data" in tracker


# ── The node identifier card's dashboard link ──────────────────

class FakeTelemetry:
    def __init__(self, status):
        self.status = status

    def read(self):
        return self.status


def status(node_ref, state="streaming", stale=False):
    return {"state": state, "detail": None, "node_ref": node_ref, "node_id": "ret7a000001",
            "stale": stale, "last_report": None, "claim": None}


def home(app_client, monkeypatch, telemetry):
    import app as app_module
    monkeypatch.setattr(app_module, "telemetry_status", FakeTelemetry(telemetry))
    return app_client.get("/").data.decode()


def dashboard_link(body):
    found = re.search(r'<a id="nodeDashboardLink"[^>]*>', body)
    return found.group(0) if found else None


def test_the_identifier_card_links_to_this_node_on_the_dashboard(app_client, monkeypatch):
    """The owner had to copy the identifier and go looking for it."""
    link = dashboard_link(home(app_client, monkeypatch, status("ndexample0000001")))
    assert 'href="https://app.retina.fm/nodes/ndexample0000001"' in link
    assert 'target="_blank"' in link and 'rel="noopener"' in link


def test_the_identifier_is_still_plain_text_to_copy(app_client, monkeypatch):
    body = home(app_client, monkeypatch, status("ndexample0000001"))
    assert re.search(r'font-family:var\(--font-mono\);">ndexample0000001</div>', body)


def test_a_node_that_has_stopped_reporting_keeps_its_link(app_client, monkeypatch):
    """The reference never expires, and this is when the server's view of
    the node is most wanted."""
    body = home(app_client, monkeypatch, status("ndexample0000001", stale=True))
    assert "/nodes/ndexample0000001" in dashboard_link(body)


def test_no_identifier_no_link(app_client, monkeypatch):
    body = home(app_client, monkeypatch, status(None, state="registering"))
    assert "This node has no identifier yet" in body
    assert dashboard_link(body) is None
    assert "/nodes/None" not in body


def test_no_telemetry_package_no_card_and_no_link(app_client, monkeypatch):
    body = home(app_client, monkeypatch, None)
    assert "Node identifier" not in body
    assert dashboard_link(body) is None


def test_the_link_uses_the_same_site_as_the_banner_button():
    from routes.fleet import DASHBOARD_URL, node_dashboard_url
    assert node_dashboard_url("ndexample0000001") == DASHBOARD_URL + "/nodes/ndexample0000001"
    assert node_dashboard_url(None) is None and node_dashboard_url("") is None


def test_an_unexpected_reference_cannot_change_the_address():
    """The reference comes from the server, but it is put into a path."""
    from routes.fleet import DASHBOARD_URL, node_dashboard_url
    assert node_dashboard_url("nd/../x?y=1#z") == DASHBOARD_URL + "/nodes/nd%2F..%2Fx%3Fy%3D1%23z"


def test_the_fleet_map_card_opens_the_network_map_on_the_dashboard(app_client):
    """After the node's own cards, in a new tab, on the same site as the banner's button."""
    from routes.fleet import DASHBOARD_URL, FLEET_MAP_URL

    body = app_client.get("/?demo=1").data.decode()
    names = re.findall(r'<div class="svc-name">([^<]+)</div>', body)
    assert names[-2:] == ["Controller", "Fleet Map"]
    card = body.split("data-fleet-map")[0].rsplit("<a ", 1)[1]
    assert f'href="{FLEET_MAP_URL.replace("&", "&amp;")}"' in card and 'target="_blank"' in card and 'rel="noopener"' in card
    assert FLEET_MAP_URL == DASHBOARD_URL + "/map#lat=39.2663&lon=-95.3613&z=4&layers=ltsdu"


def test_the_fleet_map_card_shows_before_the_radar_is_deployed(app_client):
    body = app_client.get("/").data.decode()
    if "Not yet deployed." in body:
        assert "data-fleet-map" in body


def test_the_tracker_and_both_maps_are_marked_beta(app_client):
    """The chip sits in the card's heading, beside the name."""
    body = app_client.get("/?demo=1").data.decode()
    services = body.split('<div class="svc-grid">')[-1].split("</section>")[0]
    marked = re.findall(r'<div class="svc-name">([^<]+)</div>\s*<span class="beta-chip">Beta</span>', services)
    assert marked == ["ADS-B Map", "Tracker", "Fleet Map"]
