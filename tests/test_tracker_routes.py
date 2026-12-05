"""The Tracker page's routes, which are now a door onto retina-tracker.

retina-gui holds no tracker data. These cover the three things that door has
to get right: it carries the sidecar's stream without touching it, it says so
plainly when the sidecar is unreachable rather than serving an empty page, and
the URL nodes were bookmarked under keeps working.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

import plot_axes
import routes.tracker as tracker_routes

SNAPSHOT = (
    'event: snapshot\n'
    'data: {"gen":0,"window_s":900,"detections":{"associated":{"t":[1000],'
    '"delay":[10.0],"doppler":[50.0],"snr":[15.0]},"unassociated":{"t":[],'
    '"delay":[],"doppler":[],"snr":[]},"below_snr":{"t":[],"delay":[],'
    '"doppler":[],"snr":[]}},"tracks":{}}\n\n'
)


def fake_upstream(chunks, status=200):
    """Stands in for requests.get(..., stream=True) as a context manager."""
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.status_code = status
    response.iter_content.return_value = iter(chunks)
    response.iter_lines.return_value = iter(
        [line for chunk in chunks for line in chunk.decode().split("\n")])
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError("boom")
    return response


def drain(response, limit=4096):
    out = b""
    for chunk in response.response:
        out += chunk
        if len(out) >= limit:
            break
    return out


# ── the stream ──────────────────────────────────────────────────────────────

def test_the_stream_is_passed_through_untouched(app_client):
    """Nothing is parsed on the way past. The sidecar frames the messages and
    owns the cursor; re-encoding here would be a second copy of a format to
    drift out of step."""
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_upstream([SNAPSHOT.encode()])):
        response = app_client.get('/tracker/events')
        assert response.status_code == 200
        assert response.content_type.startswith('text/event-stream')
        assert drain(response) == SNAPSHOT.encode()


def test_the_window_is_forwarded_to_the_sidecar(app_client):
    """Filtering happens once, where the record is. Doing it again here would
    mean two things that both have to agree about a window."""
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_upstream([b""])) as mock_get:
        app_client.get('/tracker/events?window=900')
    assert mock_get.call_args.kwargs["params"] == {"window": 900}


@pytest.mark.parametrize("asked,sent", [
    ("999999", 4 * 3600),   # clamped down to what is held
    ("1", 60),              # clamped up off the floor
])
def test_the_window_is_clamped(app_client, asked, sent):
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_upstream([b""])) as mock_get:
        app_client.get('/tracker/events?window=' + asked)
    assert mock_get.call_args.kwargs["params"] == {"window": sent}


def test_a_nonsense_window_asks_for_everything(app_client):
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_upstream([b""])) as mock_get:
        app_client.get('/tracker/events?window=nonsense')
    assert mock_get.call_args.kwargs["params"] is None


def test_an_unreachable_sidecar_says_so_on_the_stream(app_client):
    """An empty plot and a dead sidecar look identical otherwise, which is
    the whole failure this page exists to make visible."""
    with patch.object(tracker_routes.requests, "get",
                      side_effect=requests.ConnectionError("refused")):
        response = app_client.get('/tracker/events')
        body = drain(response)

    assert response.status_code == 200, "the stream itself opened"
    assert b"event: error" in body
    assert b"tracker unreachable" in body


def test_the_stream_has_no_read_timeout(app_client):
    """A quiet sky is a silent stream. A read timeout would drop the
    connection every time nothing was overhead."""
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_upstream([b""])) as mock_get:
        app_client.get('/tracker/events')
    _connect, read = mock_get.call_args.kwargs["timeout"]
    assert read is None


# ── the snapshot endpoint ───────────────────────────────────────────────────

def test_data_json_returns_one_snapshot(app_client):
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_upstream([SNAPSHOT.encode()])):
        response = app_client.get('/tracker/data.json')

    assert response.status_code == 200
    body = response.get_json()
    assert body["detections"]["associated"]["t"] == [1000]
    assert set(body["detections"]) == {"associated", "unassociated", "below_snr"}


def test_data_json_reports_an_unreachable_sidecar(app_client):
    with patch.object(tracker_routes.requests, "get",
                      side_effect=requests.ConnectionError("refused")):
        response = app_client.get('/tracker/data.json')
    assert response.status_code == 502
    assert "error" in response.get_json()


# ── clear ───────────────────────────────────────────────────────────────────

def test_clear_wipes_the_record_in_the_sidecar(app_client):
    """The button's meaning is unchanged: clear what I am shown, keep
    tracking. It goes to the sidecar because the record does."""
    ok = MagicMock()
    ok.json.return_value = {"ok": True}
    with patch.object(tracker_routes.requests, "post", return_value=ok) as mock_post:
        response = app_client.post('/tracker/clear')

    assert response.status_code == 200
    assert response.get_json() == {"success": True}
    assert mock_post.call_args[0][0].endswith("/history/clear")


def test_clear_reports_an_unreachable_sidecar(app_client):
    with patch.object(tracker_routes.requests, "post",
                      side_effect=requests.ConnectionError("refused")):
        response = app_client.post('/tracker/clear')
    assert response.status_code == 502
    assert response.get_json()["success"] is False


# ── the page and the old URL ────────────────────────────────────────────────

def test_the_page_renders_without_the_sidecar(app_client):
    """The HTML is served by retina-gui and must not depend on the sidecar
    being up; the stream reports that separately."""
    response = app_client.get('/tracker')
    assert response.status_code == 200
    assert b'railList' in response.data
    assert b'data-layer="unassociated"' in response.data
    # Below SNR has no button: the class is always empty on retina-tracker
    # v0.5.0 and later. See docs/features/tracker.md#what-is-plotted.
    assert b'data-layer="below_snr"' not in response.data


def test_old_preview_urls_still_work(app_client):
    response = app_client.get('/tracker-preview')
    assert response.status_code == 308
    assert response.headers['Location'].endswith('/tracker')

    response = app_client.get('/tracker-preview/data.json?window=900')
    assert response.status_code == 308
    assert response.headers['Location'].endswith('/tracker/data.json?window=900')

    response = app_client.post('/tracker-preview/clear')
    assert response.status_code == 308
    assert response.headers['Location'].endswith('/tracker/clear')


# ── the axes ────────────────────────────────────────────────────────────────

class TestTheAxesComeFromTheNode:
    """A plot scaled to its own data cannot tell a quiet sky from a narrow one.
    On a node where nearly every detection is one interfering tone, an
    autoscaled Doppler axis collapses around that tone and the picture looks
    full; two nodes are then drawn at different scales and cannot be compared.
    The node's own ambiguity bounds are the only honest range."""

    def _bounds(self, config):
        merged = MagicMock()
        merged.load_merged_config.return_value = config
        with patch.dict('sys.modules', {'app': MagicMock(config_mgr=merged)}):
            return plot_axes.axis_bounds()

    def test_the_doppler_span_is_the_nodes_own(self):
        config = {"process": {"ambiguity": {"dopplerMin": -300, "dopplerMax": 300}}}
        assert self._bounds(config)["doppler"] == [-300, 300]

    def test_a_wider_span_is_carried_through_unchanged(self):
        """+/-1000 Hz is deployed today. Nothing here may assume a value."""
        config = {"process": {"ambiguity": {"dopplerMin": -1000, "dopplerMax": 1000}}}
        assert self._bounds(config)["doppler"] == [-1000, 1000]

    def test_delay_bins_become_kilometres_through_the_sample_rate(self):
        config = {
            "capture": {"fs": 2000000},
            "process": {"ambiguity": {"delayMin": -10, "delayMax": 400}},
        }
        low, high = self._bounds(config)["delay"]
        assert high == pytest.approx(59.96, abs=0.01)
        assert low == pytest.approx(-1.5, abs=0.01)

    def test_delay_without_a_sample_rate_is_not_guessed(self):
        """The bins are meaningless without it, and a guessed cell width would
        draw a confident axis over the wrong range."""
        config = {"process": {"ambiguity": {"delayMin": -10, "delayMax": 400}}}
        assert self._bounds(config)["delay"] is None

    def test_a_config_without_bounds_leaves_the_axes_alone(self):
        assert self._bounds({"capture": {"fs": 2000000}}) == {"doppler": None, "delay": None}

    def test_half_a_span_is_not_half_an_axis(self):
        config = {"process": {"ambiguity": {"dopplerMin": -300}}}
        assert self._bounds(config)["doppler"] is None

    @pytest.mark.parametrize("lo,hi", [(-1000, 1000), (-300, 300), (-200, 200), (-15, 15), (-1, 1)])
    def test_every_span_across_the_range_is_carried_through(self, lo, hi):
        config = {"process": {"ambiguity": {"dopplerMin": lo, "dopplerMax": hi}}}
        assert self._bounds(config)["doppler"] == [lo, hi]

    @pytest.mark.parametrize("lo,hi", [(300, -300), (0, 0), (5, 5)])
    def test_a_pair_that_is_not_an_axis_is_not_drawn(self, lo, hi):
        """Transposed would draw the axis backwards and zero-width would
        collapse it. Either way a viewer gets a confident picture of nothing,
        where autoscaling at least shows the data."""
        config = {"process": {"ambiguity": {"dopplerMin": lo, "dopplerMax": hi}}}
        assert self._bounds(config)["doppler"] is None

    def test_an_unreadable_config_still_renders_the_page(self):
        """The axes are a nicety. Losing them must not lose the plot."""
        merged = MagicMock()
        merged.load_merged_config.side_effect = OSError("no config")
        with patch.dict('sys.modules', {'app': MagicMock(config_mgr=merged)}):
            assert plot_axes.axis_bounds() == {"doppler": None, "delay": None}

    def test_the_page_carries_them_to_the_browser(self, app_client):
        config = {
            "capture": {"fs": 2000000},
            "process": {"ambiguity": {"dopplerMin": -300, "dopplerMax": 300,
                                      "delayMin": -10, "delayMax": 400}},
        }
        merged = MagicMock()
        merged.load_merged_config.return_value = config
        with patch.dict('sys.modules', {'app': MagicMock(config_mgr=merged)}):
            body = app_client.get('/tracker').get_data(as_text=True)

        rendered = re.search(r'var AXES = (.+?);\n', body).group(1)
        axes = json.loads(rendered)
        assert axes["doppler"] == [-300, 300]
        assert axes["delay"][1] == pytest.approx(59.96, abs=0.01)


# ── the Doppler view ────────────────────────────────────────────────────────

def controls():
    """static/scope-controls.js: the views, gear and units toggle the Tracker
    shares with the Passive Radar page. See docs/features/tracker.md#shared-controls."""
    from pathlib import Path
    return (Path(__file__).resolve().parent.parent / 'static' / 'scope-controls.js').read_text()


class TestTheScopeControlsAreShared:
    """One copy of the narrow views, the gear's narrow ranges and the units
    toggle, for both scope pages, so a fix lands on both at once."""

    SHARED = ('function spanHalfWidth', 'function validNarrow', 'function narrowRange',
              'function delayReach', 'function validNarrowKm', 'function narrowDelayRange',
              'function displayDelayRange', 'function labelRangeButtons', 'function setDopView',
              'function setDelView', 'function setUnits', 'function wireSeg',
              "getElementById('settingsForm')")

    def test_the_script_is_served_and_loaded_after_units(self, app_client):
        resp = app_client.get('/static/scope-controls.js')
        assert resp.status_code == 200
        assert 'window.ScopeControls' in resp.get_data(as_text=True)
        page = app_client.get('/tracker').get_data(as_text=True)
        assert (page.index('/static/units.js') < page.index('/static/scope-controls.js')
                < page.index('ScopeControls.create('))

    def test_neither_page_keeps_its_own_copy(self, app_client):
        from pathlib import Path
        page = app_client.get('/tracker').get_data(as_text=True)
        radar = (Path(__file__).resolve().parent.parent / 'static' / 'radar-map.js').read_text()
        shared = controls()
        for name in self.SHARED:
            assert name in shared, name
            assert name not in page, ('tracker.html', name)
            assert name not in radar, ('radar-map.js', name)

    def test_the_tracker_keeps_its_own_settings_and_drone_fields(self, app_client):
        """Saved under tracker.*, and the Drone view's gear fields ride along
        through the dialog hooks."""
        page = app_client.get('/tracker').get_data(as_text=True)
        assert "prefix: 'tracker'," in page
        assert "ScopeControls.storage('tracker')" in page
        assert ("dialog: { open: openDroneFields, reset: resetDroneFields, "
                "read: readDroneFields, save: saveDroneFields }") in page
        js = controls()
        assert "var extra = dialog.read ? dialog.read() : {};" in js
        assert "if (!hzOk || !kmOk || !extra) return;" in js
        assert "if (dialog.save) dialog.save(extra);" in js


class TestTheDopplerViewIsPresentationOnly:
    """The node processes its whole span; the page chooses how much to draw.
    The behaviour lives in the page's script, so these pin the contract the
    rendered page carries. See docs/features/tracker.md#doppler-view."""

    @pytest.fixture
    def page(self, app_client):
        config = {"process": {"ambiguity": {"dopplerMin": -1000, "dopplerMax": 1000}}}
        merged = MagicMock()
        merged.load_merged_config.return_value = config
        with patch.dict('sys.modules', {'app': MagicMock(config_mgr=merged)}):
            return app_client.get('/tracker').get_data(as_text=True)

    def test_the_toggle_offers_narrow_and_full_with_narrow_first(self, page):
        narrow = re.search(r'<button[^>]*data-dop="narrow"[^>]*>', page).group(0)
        full = re.search(r'<button[^>]*data-dop="full"[^>]*>', page).group(0)
        assert 'aria-pressed="true"' in narrow
        assert 'aria-pressed="false"' in full

    def test_narrow_defaults_to_300_hz(self, page):
        assert re.search(r'var DEFAULT_NARROW_HZ = 300;', controls())

    def test_the_full_view_is_the_nodes_span_not_a_constant(self, page):
        """Full draws AXES.doppler, so a node at another span is drawn at its own."""
        assert json.loads(re.search(r'var AXES = (.+?);\n', page).group(1))["doppler"] == [-1000, 1000]
        assert "extent: function () { return { x: AXES.delay, y: AXES.doppler }; }," in page
        assert "state.dopView === 'narrow' ? narrowRange() : opts.extent().y" in controls()

    def test_the_gear_opens_a_settings_dialog_for_the_narrow_range(self, page):
        assert 'id="settingsBtn"' in page and 'aria-haspopup="dialog"' in page
        field = re.search(r'<input[^>]*id="narrowHzInput"[^>]*>', page).group(0)
        assert 'type="number"' in field and 'min="1"' in field

    def test_the_setting_is_kept_in_the_browser_and_never_posted(self, page):
        js = controls()
        assert "saved.remember('narrowHz', n)" in js
        assert "saved.remember('dopView', v)" in js
        assert "saved.remember('narrowKm', km)" in js
        assert "saved.remember('delView', v)" in js
        assert "fetch(" not in js
        # The only requests the page makes besides the stream are Reset wedge
        # and Clear buffer; the wedge view's reads live in static/tracker-wedge.js.
        assert re.findall(r"fetch\('([^']+)'", page) == ['/tracker/coverage/reset', '/tracker/clear']

    def test_reset_view_is_on_the_page_and_hidden_until_the_plot_is_zoomed(self, page):
        """Inside the plot's box, so it sits over the plot's corner. The script
        shows it. See docs/features/tracker.md#reset-view."""
        box = re.search(r'<div class="trk-plotbox">(.+?)</button>', page, re.S).group(1)
        assert '<div id="plot"></div>' in box
        button = re.search(r'<button[^>]*id="resetViewBtn"[^>]*>', box).group(0)
        assert ' hidden' in button
        assert "plotDiv.on('plotly_doubleclick', resetView)" in page
        assert "resetViewBtn.addEventListener('click', resetView)" in page
        # Plotly's own double-click returns to the first draw's ranges, not the views'.
        assert 'doubleClick: false' in page

    def test_the_out_of_view_alert_is_on_the_page_and_hidden_until_needed(self, page):
        alert = re.search(r'<span[^>]*id="oovAlert"[^>]*>', page).group(0)
        assert 'hidden' in alert
        assert 'id="oovShowBtn"' in page


class TestTheDelayViewMirrorsTheDopplerView:
    """The same narrow/full choice on the bistatic range axis, set from the
    same gear. See docs/features/tracker.md#delay-view."""

    @pytest.fixture
    def page(self, app_client):
        config = {"capture": {"fs": 2000000},
                  "process": {"ambiguity": {"delayMin": -10, "delayMax": 400}}}
        merged = MagicMock()
        merged.load_merged_config.return_value = config
        with patch.dict('sys.modules', {'app': MagicMock(config_mgr=merged)}):
            return app_client.get('/tracker').get_data(as_text=True)

    def test_the_toggle_opens_on_full_so_nothing_is_hidden_by_default(self, page):
        narrow = re.search(r'<button[^>]*data-del="narrow"[^>]*>', page).group(0)
        full = re.search(r'<button[^>]*data-del="full"[^>]*>', page).group(0)
        assert 'aria-pressed="false"' in narrow
        assert 'aria-pressed="true"' in full
        assert "saved.recall('delView', 'full') === 'narrow' ? 'narrow' : 'full'" in controls()

    def test_narrow_defaults_to_30_km(self, page):
        assert re.search(r'var DEFAULT_NARROW_KM = 30;', controls())

    def test_the_full_view_is_the_nodes_range_not_a_constant(self, page):
        assert "state.delView === 'narrow' ? narrowDelayRange() : opts.extent().x" in controls()
        assert "xaxis: axis('Bistatic range (' + U.dist + ')', displayDelayRange())" in page

    def test_the_gear_dialog_has_a_field_for_the_narrow_delay_range(self, page):
        field = re.search(r'<input[^>]*id="narrowKmInput"[^>]*>', page).group(0)
        assert 'type="number"' in field and 'min="1"' in field
        dialog = re.search(r'<dialog[^>]*id="settingsDlg".*?</dialog>', page, re.S).group(0)
        assert 'id="narrowKmInput"' in dialog and 'id="narrowHzInput"' in dialog

    def test_show_full_span_widens_both_axes(self, page):
        handler = re.search(r"getElementById\('oovShowBtn'\).*?\}\);", page, re.S).group(0)
        assert "setDopView('full')" in handler and "setDelView('full')" in handler


class TestTheNarrowDelayDefaultFitsTheNode:
    """A node at the drone profile's delayMax (100 bins, 15 km) processes less
    than the 30 km default. Opened on 30, the gear refused every save until
    the delay field was edited by hand."""

    def test_the_default_is_clipped_to_what_the_node_processes(self):
        js = controls()
        assert "Math.min(DEFAULT_NARROW_KM, reach)" in js
        assert "saved.recall('narrowKm', defaultNarrowKm())" in js
        assert "narrowKmInput.value = Math.round(U.distOf(defaultNarrowKm()));" in js


# ── the Drone view ──────────────────────────────────────────────────────────

class TestTheDroneViewFollowsTheDetector:
    """The Drone view draws at the limits the Processing section sets, so it
    follows whatever a test engineer applies. It exists only in developer
    mode. See docs/features/tracker.md#drone-view."""

    DETECTOR = {
        "capture": {"fs": 2000000},
        "process": {
            "data": {"cpi": 0.5},
            "ambiguity": {"delayMin": -10, "delayMax": 100,
                          "dopplerMin": -1000, "dopplerMax": 1000},
            "detection": {"minDelay": 2, "minDoppler": 5, "maxReportedDoppler": 150},
        },
    }

    def _settings(self, config, developer=True):
        merged = MagicMock()
        merged.load_merged_config.return_value = config
        state = MagicMock()
        state.is_developer_mode.return_value = developer
        with patch.dict('sys.modules', {'app': MagicMock(config_mgr=merged, device_state=state)}):
            return tracker_routes._drone_settings()

    def test_bins_and_rows_become_metres_and_hertz(self):
        s = self._settings(self.DETECTOR)
        assert s["cell_m"] == pytest.approx(149.9, abs=0.01)
        assert s["max_reported_hz"] == 150
        assert s["bin_hz"] == 2.0

    def test_the_limits_allow_for_interpolation(self):
        """blah2 moves a detection up to half a cell from the one tested, and
        the stream rounds delay to 10 m, so a node at minDelay 1 reports
        detections from 70 m. Shading from 150 m drew real detections inside
        "Not tested"."""
        s = self._settings(self.DETECTOR)
        assert s["near_limit_m"] == 220.0   # minDelay 2: 224.8 m, down to the stream's 10 m step
        assert s["slow_limit_hz"] == 5.0    # minDoppler 5 first tests the 6 Hz row

    def test_a_node_at_min_delay_1_is_shaded_to_70_m(self):
        """Measured on a test node at minDelay 1: the nearest detection the
        stream carried was 0.07 km."""
        config = dict(self.DETECTOR, process={"detection": {"minDelay": 1}})
        assert self._settings(config)["near_limit_m"] == 70.0

    @pytest.mark.parametrize("min_doppler,limit", [(15, 15.0), (16, 15.0), (4, 3.0), (1, 1.0)])
    def test_doppler_rows_sit_on_whole_bins(self, min_doppler, limit):
        config = {"process": {"data": {"cpi": 0.5},
                              "detection": {"minDoppler": min_doppler}}}
        assert self._settings(config)["slow_limit_hz"] == limit

    def test_nothing_outside_developer_mode(self):
        assert self._settings(self.DETECTOR, developer=False) is None

    def test_a_setting_the_config_does_not_state_is_not_guessed(self):
        """An older default.yml has no maxReportedDoppler; without fs the bins
        mean nothing. The page then falls back to its own defaults."""
        s = self._settings({"process": {"detection": {"minDelay": 5, "minDoppler": 0,
                                                      "maxReportedDoppler": "x"}}})
        assert s == {"cell_m": None, "near_limit_m": None, "slow_limit_hz": None,
                     "max_reported_hz": None, "bin_hz": None}

    def test_an_unreadable_config_still_offers_the_view(self):
        merged = MagicMock()
        merged.load_merged_config.side_effect = OSError("no config")
        state = MagicMock()
        state.is_developer_mode.return_value = True
        app_module = MagicMock(config_mgr=merged, device_state=state)
        with patch.dict('sys.modules', {'app': app_module}):
            assert tracker_routes._drone_settings()["cell_m"] is None
        assert "no config" in app_module.app.logger.warning.call_args.args[0]

    def test_a_customer_page_has_no_drone_view(self, app_client):
        page = app_client.get('/tracker').get_data(as_text=True)
        assert not re.search(r'<button[^>]*data-display="drone"', page)
        assert 'id="humInput"' not in page and 'data-fade=' not in page
        assert 'var DRONE = null;' in page
        # A remembered Drone display falls back rather than opening on nothing.
        assert "state.display === 'drone' && DRONE" in page

    def test_a_developer_page_offers_it_with_its_own_controls(self, app_client, developer_mode):
        page = app_client.get('/tracker').get_data(as_text=True)
        assert re.search(r'<button[^>]*data-display="drone"', page)
        for attr in ('data-fade="15"', 'data-fade="30"', 'data-floor="8"', 'data-dtracks="slow"'):
            assert attr in page
        dialog = re.search(r'<dialog[^>]*id="settingsDlg".*?</dialog>', page, re.S).group(0)
        for field in ('droneMInput', 'humInput', 'slowInput'):
            assert 'id="' + field + '"' in dialog
        drone = json.loads(re.search(r'var DRONE = (.+?);\n', page).group(1))
        assert drone["cell_m"] == pytest.approx(149.9, abs=0.01)

    def test_it_asks_the_node_for_the_shortest_window_it_serves(self, app_client, developer_mode):
        """The sidecar serves no less than 60 s, so the page asks for that and
        fades its own shorter window. The two minimums must match."""
        page = app_client.get('/tracker').get_data(as_text=True)
        assert f'var SERVER_MIN_WINDOW = {tracker_routes.MIN_VIEW_WINDOW_S};' in page
        assert "new EventSource('/tracker/events?window=' + requestWindow())" in page

    def test_the_settings_stay_in_the_browser(self, app_client, developer_mode):
        page = app_client.get('/tracker').get_data(as_text=True)
        for key in ('fade', 'floor', 'dtracks', 'droneM', 'hum', 'slowMs'):
            assert "remember('" + key + "'" in page
        assert re.findall(r"fetch\('([^']+)'", page) == ['/tracker/coverage/reset', '/tracker/clear']


# ── the coverage wedge ──────────────────────────────────────────────────────

def fake_reply(body, status=200):
    response = MagicMock()
    response.status_code = status
    response.content = json.dumps(body).encode()
    return response


def test_the_wedge_is_relayed_with_its_status(app_client):
    """A 404 or 503 from the sidecar means "no coverage on this tracker",
    which the page words differently from unreachable, so it is not masked."""
    body = {"enabled": True, "lobes": [], "held_km": [0.0] * 72}
    with patch.object(tracker_routes.requests, "get", return_value=fake_reply(body)) as mock_get:
        response = app_client.get('/tracker/coverage')
    assert response.status_code == 200
    assert response.get_json() == body
    assert mock_get.call_args.args[0].endswith("/coverage")

    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_reply({"error": "not found"}, status=404)):
        assert app_client.get('/tracker/coverage').status_code == 404


def test_an_unreachable_sidecar_is_a_502_for_the_wedge(app_client):
    with patch.object(tracker_routes.requests, "get",
                      side_effect=requests.ConnectionError("refused")):
        response = app_client.get('/tracker/coverage')
    assert response.status_code == 502
    assert "unreachable" in response.get_json()["error"]


def test_the_arcs_window_is_clamped_and_forwarded(app_client):
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_reply({"arcs": []})) as mock_get:
        app_client.get('/tracker/coverage/arcs?window=999999')
    assert mock_get.call_args.kwargs["params"] == {"window": 4 * 3600}


def test_a_replay_is_fetched_for_the_named_track(app_client):
    with patch.object(tracker_routes.requests, "get",
                      return_value=fake_reply({"id": "261017-00012C", "arcs": []})) as mock_get:
        response = app_client.get('/tracker/coverage/track/261017-00012C')
    assert response.status_code == 200
    assert mock_get.call_args.args[0].endswith("/coverage/track/261017-00012C")


@pytest.mark.parametrize("track_id", ["a.b", "a%2F..%2Fb", "x" * 41])
def test_a_track_id_that_could_reach_another_path_is_refused(app_client, track_id):
    with patch.object(tracker_routes.requests, "get") as mock_get:
        response = app_client.get('/tracker/coverage/track/' + track_id)
    assert response.status_code in (400, 404)
    mock_get.assert_not_called()


def test_resetting_the_wedge_is_forwarded(app_client):
    with patch.object(tracker_routes.requests, "post",
                      return_value=fake_reply({"ok": True})) as mock_post:
        response = app_client.post('/tracker/coverage/reset')
    assert response.status_code == 200
    assert response.get_json() == {"ok": True}
    assert mock_post.call_args.args[0].endswith("/coverage/reset")


def test_the_page_carries_the_wedge_view(app_client):
    body = app_client.get('/tracker').get_data(as_text=True)
    assert 'leaflet@1.9.4/dist/leaflet.js' in body
    assert '/static/tracker-wedge.js' in body
    assert 'data-display="wedge"' in body
    assert 'Processed range limit' in body
    assert 'Close-in, overhead' in body
    assert re.search(r'cartoKey: "[^"]*",', body)


def test_the_page_groups_a_stitched_aircraft_into_one_row(app_client):
    """retina-tracker links an aircraft's tracks by meta.stitch_id and the page keys its rows on
    it, falling back to the track's own id for a tracker that sends none. The grouping lives in
    the page's script, so this pins the contract it carries. See docs/features/tracker.md#stitched-tracks."""
    body = app_client.get('/tracker').get_data(as_text=True)
    assert "return (meta && meta.stitch_id) || id;" in body
    assert "getTrack: chainTrack," in body
    assert 'id="sdKeySame" hidden' in body


def test_stored_detections_colours_a_record_by_its_aircraft():
    """A stored record and its neighbours carry stitch_id too; Stored Detections colours by it,
    as the rail does, so one aircraft is one colour on both. See docs/features/tracker.md#stitched-tracks."""
    script = (Path(__file__).parent.parent / "static" / "tracker-stored.js").read_text()
    assert "function aircraftOf(r) { return r.stitch_id || r.track_id; }" in script
    assert "opts.colorFor(r.track_id)" not in script


def test_the_wedge_view_states_its_area_and_offers_the_arcs_control(app_client):
    """See docs/features/tracker.md#coverage-area and #the-arcs-control."""
    body = app_client.get('/tracker').get_data(as_text=True)
    # Hidden until the script has an area to state, and only in the wedge view.
    assert re.search(r'<span class="wedge-area wedge-only" id="wedgeArea" role="status" hidden', body)
    assert re.findall(r'data-arcs="(\w+)" aria-pressed="(\w+)"', body) == [
        ('on', 'true'), ('off', 'false')]
    assert "remember('arcs', v);" in body
    # A saved value with no button falls back, rather than leaving none pressed.
    assert "state.arcs = recall('arcs', 'on') === 'off' ? 'off' : 'on';" in body
    assert 'arcs: state.arcs' in body

    js = app_client.get('/static/tracker-wedge.js').get_data(as_text=True)
    assert 'function ringAreaKm2' in js
    assert "opts.units().fmtArea(areaKm2)" in js
    # The replay draws its arc whatever the control says: only drawTracks reads it.
    assert js.count('view.arcs') == 1
    # The Arcs guard wraps the stitched-row lookup; the arcs are keyed per track, so looking up
    # a joined row's stitch id would draw nothing. See docs/features/tracker.md#stitched-tracks.
    assert re.search(r"else if \(view\.arcs !== 'off'\) \{\s*//[^\n]*\n\s*var newest = "
                     r"latestArcs\[r\.ids \? r\.ids\[r\.ids\.length - 1\] : r\.id\];", js)
    assert 'fmtArea' in app_client.get('/static/units.js').get_data(as_text=True)


def test_the_wedge_view_states_an_effective_boresight(app_client):
    """See docs/features/tracker.md#effective-boresight."""
    body = app_client.get('/tracker').get_data(as_text=True)
    # Hidden until the script has a lobe to take a direction from, wedge view only,
    # and after the area so the two sit together in the middle of the bar.
    readout = '<span class="wedge-area wedge-only" id="wedgeBoresight" role="status" hidden'
    assert readout in body
    assert body.index('id="wedgeArea"') < body.index(readout) < body.index('data-arcs="on"')
    assert "boresightEl: document.getElementById('wedgeBoresight')," in body
    assert "boresightValueEl: document.getElementById('wedgeBoresightValue')," in body
    assert '</b>effective boresight</span>' in body
    assert '>Effective boresight</span>' in body

    js = app_client.get('/static/tracker-wedge.js').get_data(as_text=True)
    # Close-in slices are overhead traffic, not pattern: they never steer it.
    assert 'function main(i) { return held[i] > 0 && !close[i]; }' in js
    # Every gate lives in boresightOf, which the Node tests below exercise, and
    # it is cleared before every draw so a wedge that stops answering leaves
    # no line or number.
    assert re.search(r'boresight = null;\s*if \(g\) \{', js)
    assert js.count('boresightOf(coverage)') == 1
    assert 'opts.boresightEl.hidden = !boresight;' in js


# Runs the page's own boresightOf under Node. See docs/features/tracker.md#effective-boresight.
_WEDGE_JS = Path(__file__).resolve().parent.parent / 'static' / 'tracker-wedge.js'
_NODE = shutil.which('node')
_BORESIGHT_RUNNER = """
const fs = require('fs');
global.window = {};
eval(fs.readFileSync(process.argv[1], 'utf8'));
const W = window.TrackerWedge;
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
console.log(JSON.stringify(cases.map(c => {
    const r = W.boresightOf(c);
    return r ? W.fmtBearing(r.deg) : null;
})));
"""


def _wedge(lobes, **extra):
    """A 72-slice coverage answer, an hour and a half old with 30 aircraft.

    lobes: (first_bin, last_bin, km); bins wrap past 71, so (70, 75) lies across north.
    """
    held = [0.0] * 72
    for first, last, km in lobes:
        for b in range(first, last + 1):
            held[b % 72] = km
    cov = {'held_km': held, 'close_in': [False] * 72, 'bin_deg': 5,
           'now_ms': 90 * 60_000, 'since_ms': 0, 'aircraft': 30}
    cov.update(extra)
    return cov


def _boresights(*covs):
    out = subprocess.run([_NODE, '-e', _BORESIGHT_RUNNER, str(_WEDGE_JS)],
                         input=json.dumps(covs), capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(_NODE is None, reason='node is not installed')
class TestEffectiveBoresightMaths:
    def test_a_clear_main_lobe_is_stated(self):
        assert _boresights(
            _wedge([(12, 17, 50)]),                    # 60-90 degrees
            _wedge([(70, 75, 50)]),                    # 350-20 degrees, one lobe across north
            _wedge([(10, 14, 50), (17, 21, 50)]),      # a two-slice gap is bridged
            _wedge([(10, 19, 50), (40, 43, 25)]),      # a weak back lobe is ignored
        ) == ['75° ENE', '5° N', '80° E', '75° ENE']

    def test_two_similar_lobes_state_nothing_rather_than_flip(self):
        # Without the share test these read 195° SSW, then 15° NNE after one aircraft.
        assert _boresights(
            _wedge([(0, 5, 50.0), (36, 41, 50.1)]),
            _wedge([(0, 5, 51.0), (36, 41, 50.1)]),
        ) == [None, None]

    def test_omni_coverage_states_nothing_even_with_gaps(self):
        assert _boresights(
            _wedge([(0, 71, 60)]),
            _wedge([(0, 14, 60), (18, 32, 60), (36, 50, 60), (54, 68, 60)]),
            _wedge([(b, b + 5, 60) for b in range(0, 72, 9)]),
        ) == [None, None, None]

    def test_too_little_evidence_states_nothing(self):
        assert _boresights(
            _wedge([(12, 17, 50)], aircraft=9),
            _wedge([(12, 17, 50)], now_ms=59 * 60_000),
            _wedge([(12, 17, 50)], now_ms=None),       # an older tracker without now_ms
            _wedge([(12, 16, 50)]),                    # five slices
            _wedge([(13, 15, 12)], aircraft=2, now_ms=61 * 60_000),
        ) == [None, None, None, None, None]
        assert _boresights(_wedge([(12, 17, 50)], aircraft=10, now_ms=60 * 60_000)) == ['75° ENE']

    def test_close_in_slices_never_steer_it(self):
        cov = _wedge([(12, 17, 50), (40, 60, 8)])
        cov['close_in'] = [8 >= km > 0 for km in cov['held_km']]
        assert _boresights(cov) == ['75° ENE']

    def test_the_focus_cut_sits_near_215_degrees(self):
        assert _boresights(_wedge([(0, 42, 50)]), _wedge([(0, 43, 50)])) == ['108° ESE', None]

    def test_empty_and_malformed_answers_state_nothing(self):
        assert _boresights(
            _wedge([]),
            _wedge([(12, 17, 50)], bin_deg=None),
            {'aircraft': 30, 'now_ms': 90 * 60_000, 'since_ms': 0},
        ) == [None, None, None]

    def test_bearings_round_onto_the_compass(self):
        # A lobe centred a hair under 360 prints as 0° N, never 360°.
        cov = _wedge([(69, 74, 50)])
        cov['held_km'][69], cov['held_km'][74 % 72] = 50.5, 50.0
        assert _boresights(cov) == ['0° N']


# ── units ───────────────────────────────────────────────────────────────────

class TestTheUnitsToggle:
    """km or mi for this browser, shared with the radar page through
    static/units.js. See docs/features/tracker.md#units."""

    @pytest.fixture
    def page(self, app_client):
        return app_client.get('/tracker').get_data(as_text=True)

    def test_the_toggle_opens_on_kilometres(self, page):
        assert re.findall(r'data-units="(\w+)" aria-pressed="true"', page) == ['metric']
        assert '<script src="/static/units.js"></script>' in page

    def test_the_helper_is_served_and_keeps_one_shared_key(self, app_client):
        js = app_client.get('/static/units.js').get_data(as_text=True)
        assert "var KEY = 'display.units';" in js
        # Not a page's own view setting: the two pages share it.
        assert "'tracker." not in js and "'radar." not in js

    def test_only_what_is_drawn_converts(self, page):
        """The stream's columns go onto the plot through distOf; the narrow
        range and the out-of-view test stay in km."""
        assert "bin.x.push(U.distOf(trk.delay[i]));" in page
        assert "bin.x.push(U.distOf(cols.delay[i]));" in page
        assert "delText: U.fmtDist(narrowDelayRange()[1])" in page
        assert "peak velocity <b>' + U.fmtSpeedMps(m.max_velocity_ms || 0)" in page

    def test_the_narrow_delay_range_is_kept_in_kilometres(self):
        """Typed in the display unit, stored in km, so switching units keeps
        the same range; saved unchanged, the stored km is left alone."""
        js = controls()
        assert "var km = Math.round(U.distOf(state.narrowKm)) === dist ? state.narrowKm : U.kmOf(dist);" in js
        assert "saved.remember('narrowKm', km);" in js
        assert "validNarrowKm(parseFloat(saved.recall('narrowKm', defaultNarrowKm())))" in js

    def test_the_narrow_delay_range_reads_back_at_the_reach(self):
        """The gear accepts the reach rounded up in the display unit (60 km or
        38 mi for a 59.96 km reach), so a save is clipped to the reach, and a
        stored value up to the reach rounded up, which the previous build
        saved, reads as the reach rather than falling back to 30 km."""
        js = controls()
        assert "if (reach && km > reach) km = reach;" in js
        assert "cap = reach ? Math.ceil(reach) : MAX_NARROW_KM;" in js
        assert "return reach ? Math.min(km, reach) : km;" in js

    def test_a_switch_redraws_the_axis(self, page):
        assert "+ ':' + U.name," in page

    def test_a_press_switches_even_when_the_store_is_blocked(self, page):
        """Private mode: setItem throws, so the page converts from the value
        pressed rather than re-reading a store that cannot hold it."""
        assert "U = DisplayUnits.current(v);" in controls()
        assert "onUnitsChange: function (u) { U = u; scheduleRender(); }," in page

    def test_the_drone_view_hides_the_toggle(self, page):
        """The Drone view works in metres and m/s; its controls are its own."""
        ctl = re.search(r'<div class="scope-ctl no-drone">\s*<span class="scope-lab">Units</span>', page)
        assert ctl


# ── Stored Detections ───────────────────────────────────────────────────────

class TestStoredDetectionsRoutes:
    """The door onto retina-tracker's outside store: one page of the list, one
    whole record, and the store's counters. Nothing is cached or reshaped here,
    and every refusal keeps its status so the page can word each one.
    See docs/features/tracker.md#stored-detections."""

    LIST = {"schema": 1, "limit_hz": 300, "records": [{"id": 7, "track_id": "261117-000107"}]}

    def test_the_list_is_relayed_untouched(self, app_client):
        with patch.object(tracker_routes.requests, "get", return_value=fake_reply(self.LIST)) as mock_get:
            response = app_client.get('/tracker/outside')
        assert response.status_code == 200
        assert response.get_json() == self.LIST
        assert mock_get.call_args.args[0].endswith("/outside")
        assert mock_get.call_args.kwargs["params"] is None

    def test_paging_is_forwarded_and_the_limit_capped(self, app_client):
        """500 mirrors the tracker's own page cap; it clamps again on its side."""
        with patch.object(tracker_routes.requests, "get", return_value=fake_reply(self.LIST)) as mock_get:
            app_client.get('/tracker/outside?before=120&limit=9999')
        assert mock_get.call_args.kwargs["params"] == {"before": 120, "limit": 500}

    @pytest.mark.parametrize("query", ["before=abc", "before=0", "before=-3", "limit=1.5",
                                       "before=" + "9" * 19, "limit=%C2%B2", "before="])
    def test_a_malformed_cursor_is_refused_before_the_tracker_is_asked(self, app_client, query):
        with patch.object(tracker_routes.requests, "get") as mock_get:
            response = app_client.get('/tracker/outside?' + query)
        assert response.status_code == 400
        mock_get.assert_not_called()

    @pytest.mark.parametrize("status,error", [
        (404, "not found"),                       # a tracker older than the store
        (503, "outside store opening"),           # seconds after a restart
        (503, "unable to open database file"),    # the store stood down
    ])
    def test_a_refusal_keeps_its_status_and_reason(self, app_client, status, error):
        with patch.object(tracker_routes.requests, "get",
                          return_value=fake_reply({"error": error}, status=status)):
            response = app_client.get('/tracker/outside')
        assert response.status_code == status
        assert response.get_json() == {"error": error}

    def test_an_unreachable_tracker_is_a_502(self, app_client):
        with patch.object(tracker_routes.requests, "get", side_effect=requests.ConnectionError("refused")):
            response = app_client.get('/tracker/outside')
        assert response.status_code == 502
        assert "unreachable" in response.get_json()["error"]

    def test_one_record_is_fetched_by_its_id(self, app_client):
        record = {"id": 7, "track": {"t": [1]}, "neighbours": {"total": 0}}
        with patch.object(tracker_routes.requests, "get", return_value=fake_reply(record)) as mock_get:
            response = app_client.get('/tracker/outside/7')
        assert response.status_code == 200
        assert response.get_json() == record
        assert mock_get.call_args.args[0].endswith("/outside/7")

    def test_a_record_that_rolled_off_is_a_404(self, app_client):
        with patch.object(tracker_routes.requests, "get",
                          return_value=fake_reply({"error": "record not held"}, status=404)):
            assert app_client.get('/tracker/outside/118').status_code == 404

    @pytest.mark.parametrize("record_id", ["abc", "-1", "1.5", "..%2Fhealth", "status%2F..%2F..%2Fhealth"])
    def test_an_id_that_is_not_a_number_never_reaches_the_tracker(self, app_client, record_id):
        with patch.object(tracker_routes.requests, "get") as mock_get:
            response = app_client.get('/tracker/outside/' + record_id)
        assert response.status_code == 404
        mock_get.assert_not_called()

    def test_the_status_is_the_outside_block_of_health(self, app_client):
        health = MagicMock()
        health.json.return_value = {"ok": True, "outside": {"state": "open", "records": 37, "used_bytes": 1024}}
        with patch.object(tracker_routes.requests, "get", return_value=health) as mock_get:
            response = app_client.get('/tracker/outside/status')
        assert response.status_code == 200
        assert response.get_json() == {"outside": {"state": "open", "records": 37, "used_bytes": 1024}}
        assert mock_get.call_args.args[0].endswith("/health")

    def test_a_tracker_without_a_store_has_no_status(self, app_client):
        health = MagicMock()
        health.json.return_value = {"ok": True}
        with patch.object(tracker_routes.requests, "get", return_value=health):
            assert app_client.get('/tracker/outside/status').status_code == 404

    def test_an_unreachable_tracker_has_no_status(self, app_client):
        with patch.object(tracker_routes.requests, "get", side_effect=requests.ConnectionError("refused")):
            assert app_client.get('/tracker/outside/status').status_code == 502


class TestStoredDetectionsDisplay:
    """The display is a fourth button on the Tracker page, offered to every
    owner, reading through static/tracker-stored.js."""

    @pytest.fixture
    def page(self, app_client):
        return app_client.get('/tracker').get_data(as_text=True)

    def test_it_is_offered_to_everyone(self, page):
        assert 'data-display="stored"' in page
        assert '>Stored Detections</button>' in page

    def test_the_script_is_served_and_loaded(self, app_client, page):
        resp = app_client.get('/static/tracker-stored.js')
        assert resp.status_code == 200
        js = resp.get_data(as_text=True)
        assert 'window.TrackerStored' in js
        assert page.index('/static/tracker-stored.js') < page.index('TrackerStored.create(')

    def test_it_reads_only_and_never_writes(self, app_client):
        """No POST anywhere: the store has no delete or annotate, and a
        display must not grow one."""
        js = app_client.get('/static/tracker-stored.js').get_data(as_text=True)
        assert 'POST' not in js and 'method:' not in js
        assert set(re.findall(r"getJson\('([^'?]+)", js)) == {'/tracker/outside', '/tracker/outside/', '/tracker/outside/status'}

    def test_a_remembered_choice_survives_the_display_check(self, page):
        """The display is remembered per browser; 'stored' must not fall back
        to the scope on the next load."""
        assert "['wedge', 'stored'].indexOf(state.display) === -1" in page

    def test_a_link_to_a_record_opens_it(self, page):
        assert "new URLSearchParams(location.search).get('record')" in page
        assert "if (linkedRecord !== null) stored.open(linkedRecord);" in page

    def test_the_live_stream_controls_are_hidden_in_this_display(self, page):
        for label in ('Doppler', 'Delay', 'View', 'Detections'):
            ctl = re.search(r'<div class="scope-ctl[^"]*">\s*<span class="scope-lab">' + label + '</span>', page)
            assert ctl and 'no-stored' in ctl.group(0), label
        assert re.search(r'id="clearBufferBtn" class="[^"]*no-stored', page)
        assert '<div class="trk-body no-stored">' in page
        # The stream rewrites its status line's class; the hiding class must survive that.
        assert "statusEl.className = 'scope-status no-stored'" in page
