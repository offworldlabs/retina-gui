"""Tests for the Developer tab and its front for the raw signal recorder.

The tab and every route under /developer exist only in developer mode. The
recorder itself is another service (iq-recorder, retina-node dev build); here
it is a stand-in, and what is checked is what retina-gui sends it and relays.
See docs/features/config-editor.md#developer-mode.
"""

import pytest
import requests

import routes.developer as developer


class FakeRecorder:
    """Stands in for iq-recorder: remembers what it was sent, answers like it."""

    def __init__(self):
        self.posts = []
        self.downloads = []
        self.download_answer = (200, [b"tar-", b"bytes"])
        self.down = False
        self.status = {"phase": "idle", "message": "Nothing recorded since this service started.", "refusals": [],
                       "max_minutes_now": 15.0, "saved_in": None, "recordings": []}

    def get(self, url, timeout=None, params=None, stream=False):
        if self.down:
            raise requests.ConnectionError("refused")
        if url == "http://127.0.0.1:8091/download":
            assert stream and timeout
            self.downloads.append(params["name"])
            return _Stream(*self.download_answer)
        assert url == "http://127.0.0.1:8091/status" and timeout
        return _Response(200, self.status)

    def post(self, url, data=None, timeout=None, allow_redirects=True):
        if self.down:
            raise requests.ConnectionError("refused")
        assert allow_redirects is False and timeout
        self.posts.append((url.rsplit("/", 1)[-1], data))
        return _Response(303, None)


class _Response:
    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


class _Stream:
    def __init__(self, status_code, chunks):
        self.status_code, self._chunks, self.closed = status_code, chunks, False
        self.headers = {"Content-Length": str(sum(len(c) for c in chunks))}

    def iter_content(self, _size):
        yield from self._chunks

    def close(self):
        self.closed = True


TEST_NODE = "ret7a000001"   # the node id in the tests' config


@pytest.fixture
def recorder(monkeypatch):
    fake = FakeRecorder()
    monkeypatch.setattr(developer.requests, "get", fake.get)
    monkeypatch.setattr(developer.requests, "post", fake.post)
    return fake


# ── Off: the customer node ─────────────────────────────────────


def test_no_tab_and_no_routes_without_developer_mode(app_client, recorder):
    assert 'href="/developer"' not in app_client.get("/").data.decode()
    assert 'href="/developer"' not in app_client.get("/config").data.decode()
    assert app_client.get("/developer").status_code == 404
    assert app_client.get("/developer/recorder/status").status_code == 404
    for action in ("start", "cancel", "delete"):
        assert app_client.post(f"/developer/recorder/{action}", json={}).status_code == 404
    assert recorder.posts == [], "nothing may reach the recorder from a customer node"


# ── On: a developer's node ───────────────────────────────────


def test_the_tab_appears_next_to_home_and_config(app_client, developer_mode):
    page = app_client.get("/").data.decode()
    config = page.index('href="/config"')
    assert config < page.index('href="/developer">Developer</a>') < page.index("</div>", config)
    assert 'href="/developer">Developer</a>' in app_client.get("/config").data.decode()


def test_the_page_renders_with_the_start_button_and_marks_its_tab(app_client, developer_mode):
    page = app_client.get("/developer").data.decode()
    assert "Raw signal recorder" in page and 'id="recStart"' in page and "Start recording" in page
    assert 'class="nav-tab active" href="/developer"' in page


def test_status_is_relayed(app_client, developer_mode, recorder):
    recorder.status.update(phase="recording", saved_in="/data/iq-recordings/rec-20261218T150000Z", frames_saved=40)
    body = app_client.get("/developer/recorder/status").get_json()
    assert body["available"] is True and body["phase"] == "recording" and body["max_minutes_now"] == 15.0
    assert body["saved_in"] == "/data/iq-recordings/rec-20261218T150000Z"


def test_start_sends_max_and_returns_the_status(app_client, developer_mode, recorder):
    body = app_client.post("/developer/recorder/start", json={"minutes": "max", "delay": 0}).get_json()
    assert recorder.posts == [("start", {"minutes": "max", "delay": 0.0, "node": TEST_NODE})]
    assert body["available"] is True and body["phase"] == "idle"
    app_client.post("/developer/recorder/start", json={})                       # the button's default
    app_client.post("/developer/recorder/start", json={"minutes": "8", "delay": "3"})
    assert recorder.posts[1:] == [("start", {"minutes": "max", "delay": 0.0, "node": TEST_NODE}),
                                  ("start", {"minutes": 8.0, "delay": 3.0, "node": TEST_NODE})]


@pytest.mark.parametrize("body", [{"minutes": "lots"}, {"minutes": 5, "delay": "soon"}, {"minutes": None}])
def test_start_refuses_values_that_are_not_numbers(app_client, developer_mode, recorder, body):
    response = app_client.post("/developer/recorder/start", json=body)
    assert response.status_code == 400 and response.get_json()["refusals"]
    assert recorder.posts == []


def test_cancel_and_delete(app_client, developer_mode, recorder):
    app_client.post("/developer/recorder/cancel", json={})
    app_client.post("/developer/recorder/delete", json={"name": "rec-20261218T150000Z"})
    assert recorder.posts == [("cancel", {}), ("delete", {"name": "rec-20261218T150000Z"})]


@pytest.mark.parametrize("name", ["", "..", "../flags", "rec-20261218T150000Z/..", "rec-1", 7, None, "rec-20261218T150000Z\n"])
def test_delete_only_passes_on_a_recording_name(app_client, developer_mode, recorder, name):
    response = app_client.post("/developer/recorder/delete", json={"name": name})
    assert response.status_code == 400
    assert recorder.posts == []


def test_a_recorder_that_is_down_is_reported_not_raised(app_client, developer_mode, recorder):
    recorder.down = True
    body = app_client.get("/developer/recorder/status").get_json()
    assert body["available"] is False and "not running" in body["error"]
    response = app_client.post("/developer/recorder/start", json={})
    assert response.status_code == 200 and response.get_json()["available"] is False
    assert "Raw signal recorder" in app_client.get("/developer").data.decode(), "the page still loads"


def test_posts_need_the_csrf_token(app_client, developer_mode, recorder):
    from app import app

    app.config["WTF_CSRF_ENABLED"] = True
    try:
        response = app_client.post("/developer/recorder/start", json={})
        assert response.status_code == 400
        assert recorder.posts == []
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


# ── The node id in a recording's name ──────────────────────────

@pytest.fixture
def node_id(monkeypatch):
    import app as app_module
    monkeypatch.setattr(app_module, "get_node_id", lambda: "reta1b2c3d4")
    return "reta1b2c3d4"


def test_start_hands_the_recorder_this_nodes_id(app_client, developer_mode, recorder, node_id):
    """The recorder cannot see the node's identity file, so each start carries the id."""
    app_client.post("/developer/recorder/start", json={})
    assert recorder.posts == [("start", {"minutes": "max", "delay": 0.0, "node": "reta1b2c3d4"})]


def test_a_node_with_no_id_sends_none_and_changes_no_name(app_client, developer_mode, recorder, monkeypatch):
    import app as app_module
    monkeypatch.setattr(app_module, "get_node_id", lambda: "Unknown")   # its answer when there is no id
    r = app_client.get("/developer/recorder/download?name=rec-20261218T141804Z")
    assert r.data == b"tar-bytes"
    assert r.headers["Content-Disposition"] == 'attachment; filename="rec-20261218T141804Z.tar"'
    app_client.post("/developer/recorder/start", json={})
    assert recorder.posts == [("start", {"minutes": "max", "delay": 0.0})]


def test_only_letters_and_digits_of_the_id_are_sent(app_client, developer_mode, recorder, monkeypatch):
    import app as app_module
    monkeypatch.setattr(app_module, "get_node_id", lambda: "re/t..a-1 " + "x" * 40)
    app_client.post("/developer/recorder/start", json={})
    sent = recorder.posts[0][1]["node"]
    assert sent.isalnum() and sent.startswith("reta1x") and len(sent) == 32


def test_a_recording_named_for_its_node_is_deleted_and_downloaded(app_client, developer_mode, recorder, node_id):
    name = "rec-reta1b2c3d4-20261229T184500Z"
    app_client.post("/developer/recorder/delete", json={"name": name})
    assert recorder.posts == [("delete", {"name": name})]
    r = app_client.get("/developer/recorder/download?name=" + name)
    assert r.status_code == 200 and recorder.downloads == [name] and r.data == b"tar-bytes"
    assert r.headers["Content-Disposition"] == f'attachment; filename="{name}.tar"'


def test_an_older_recording_downloads_under_this_nodes_id(app_client, developer_mode, recorder, node_id):
    """Two nodes started in the same second: the recorder is asked for the name
    it knows, and the file the browser saves says which node it came from."""
    r = app_client.get("/developer/recorder/download?name=rec-20261218T141804Z")
    assert recorder.downloads == ["rec-20261218T141804Z"] and r.data == b"tar-bytes"
    assert r.headers["Content-Disposition"] == 'attachment; filename="rec-reta1b2c3d4-20261218T141804Z.tar"'


@pytest.mark.parametrize("name", ["rec--20261218T141804Z", "rec-a/b-20261218T141804Z", "rec-..-20261218T141804Z",
                                  "rec-a b-20261218T141804Z", "rec-" + "x" * 33 + "-20261218T141804Z",
                                  "rec-reta1b2c3d4-20261218T141804Z/.."])
def test_a_name_with_a_bad_node_part_is_not_a_recording_name(app_client, developer_mode, recorder, name):
    assert app_client.get("/developer/recorder/download", query_string={"name": name}).status_code == 404
    assert app_client.post("/developer/recorder/delete", json={"name": name}).status_code == 400
    assert recorder.downloads == [] and recorder.posts == []


# ── Download ───────────────────────────────────────────────────


def test_download_passes_the_tar_straight_through(app_client, developer_mode, recorder):
    r = app_client.get("/developer/recorder/download?name=rec-20261218T141804Z")
    assert r.status_code == 200 and r.data == b"tar-bytes"
    assert r.headers["Content-Disposition"] == f'attachment; filename="rec-{TEST_NODE}-20261218T141804Z.tar"'
    assert r.headers["Content-Length"] == "9" and r.mimetype == "application/x-tar"
    assert recorder.downloads == ["rec-20261218T141804Z"]


@pytest.mark.parametrize("name", ["", "..", "../../etc/passwd", "rec-20261218T141804Z/..", "rec-1"])
def test_download_only_asks_for_a_recording_name(app_client, developer_mode, recorder, name):
    assert app_client.get("/developer/recorder/download", query_string={"name": name}).status_code == 404
    assert recorder.downloads == []


@pytest.mark.parametrize("upstream,expect", [(404, 404), (409, 409), (500, 404)])
def test_download_refusals_are_passed_on(app_client, developer_mode, recorder, upstream, expect):
    recorder.download_answer = (upstream, [b"no"])
    assert app_client.get("/developer/recorder/download?name=rec-20261218T141804Z").status_code == expect


def test_download_without_developer_mode_or_recorder(app_client, recorder, developer_mode):
    recorder.down = True
    assert app_client.get("/developer/recorder/download?name=rec-20261218T141804Z").status_code == 502


def test_download_is_not_there_outside_developer_mode(app_client, recorder):
    assert app_client.get("/developer/recorder/download?name=rec-20261218T141804Z").status_code == 404
    assert recorder.downloads == []


def test_the_page_offers_download_beside_delete(app_client, developer_mode):
    page = app_client.get("/developer").data.decode()
    assert "/developer/recorder/download?name=" in page and "'Download'" in page


def test_the_delayed_start_is_always_in_view(app_client, developer_mode):
    page = app_client.get("/developer").data.decode()
    assert "Or start later" in page and "<details" not in page


# ── Detection profiles ─────────────────────────────────────────


def test_every_profile_is_a_valid_processing_save():
    """A profile only fills the form, so each must pass what the save checks."""
    from config_schema import PROCESSING_EDITABLE_FIELDS, ProcessingFormConfig, model_values

    base = {"detection_minDoppler": 15, "detection_minDelay": 5, "ambiguity_delayMax": 400,
            "detection_pfa": 1e-5, "detection_nTrain": 6, "detection_nGuard": 2,
            "detection_nCentroid": 6, "clutter_enable": True}
    editable = {name for name, _ in PROCESSING_EDITABLE_FIELDS}
    assert [p["id"] for p in developer.DETECTION_PROFILES] == ["drone", "plane", "all"]
    for profile in developer.DETECTION_PROFILES:
        values = model_values(ProcessingFormConfig(**{**base, **profile["values"]}))
        assert developer._processing_errors(values) == {}, profile["id"]
        assert set(profile["values"]) <= editable


def test_the_page_lists_the_three_profiles_with_their_differences(app_client, developer_mode):
    page = app_client.get("/developer").data.decode()
    section = page.split('<section id="profile"')[1].split("</section>")[0]
    for profile in developer.DETECTION_PROFILES:
        assert f'data-profile="{profile["id"]}"' in section
        assert profile["summary"] in section
    assert "Minimum Doppler" in section and "no limit" in section
    assert "<form" not in section  # it fills the Processing form, and saves nothing itself


def test_a_save_is_refused_during_the_setup_wizard(app_client, developer_mode, monkeypatch):
    from app import device_state
    monkeypatch.setattr(device_state, "is_setup_wizard_in_progress", lambda: True)
    response = app_client.post("/developer/processing/save", data={})
    assert response.status_code == 302 and response.headers["Location"].endswith("/set-up")


# ── Detections download ────────────────────────────────────────


class _Sse:
    def __init__(self, chunks): self.chunks = chunks
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def raise_for_status(self): pass
    def iter_content(self, chunk_size=None): return iter(self.chunks)


def test_the_download_is_a_404_outside_developer_mode(app_client):
    assert app_client.get("/developer/detections/download").status_code == 404


def test_the_download_wraps_the_snapshot_untouched_under_a_header(app_client, developer_mode, monkeypatch):
    import json
    asked = {}

    def get(url, params=None, stream=False, timeout=None):
        asked.update(url=url, params=params)
        return _Sse([b"event: snapshot\ndata: {\"tracks\": {}, \"detections\":", b" {}}\n\n", b": keepalive\n\n"])
    monkeypatch.setattr(developer.requests, "get", get)
    response = app_client.get("/developer/detections/download?window=900")
    assert response.status_code == 200 and asked["params"] == {"window": 900}
    assert asked["url"].endswith("/events")
    assert 'attachment; filename="detections-' in response.headers["Content-Disposition"]
    assert response.headers["Content-Disposition"].endswith('-900s.json"')
    body = json.loads(response.data)
    assert body["snapshot"] == {"tracks": {}, "detections": {}}
    assert body["requested_window_s"] == 900 and "process" in body["settings"]
    assert b'"snapshot": {"tracks": {}, "detections": {}}' in response.data


def test_a_download_with_no_tracker_or_no_snapshot_is_a_502(app_client, developer_mode, monkeypatch):
    def refuse(*a, **k):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(developer.requests, "get", refuse)
    assert app_client.get("/developer/detections/download").status_code == 502
    monkeypatch.setattr(developer.requests, "get", lambda *a, **k: _Sse([b": keepalive\n\n"]))
    assert app_client.get("/developer/detections/download").status_code == 502
    monkeypatch.setattr(developer.requests, "get", lambda *a, **k: _Sse([b"data: not json\n\n"]))
    assert app_client.get("/developer/detections/download").status_code == 502


def test_the_page_has_its_sections_in_order(app_client, developer_mode):
    import re
    page = app_client.get("/developer").data.decode()
    assert re.findall(r'<h2 class="cfg-group">([^<]+)</h2>', page) == ["Drone Testing", "Data", "Recording"]
    assert re.findall(r'<section id="([^"]+)"', page) == ["profile", "processing", "approach", "detections"]


def test_the_approach_section_has_the_switch_and_the_units_choice(app_client, developer_mode):
    page = app_client.get("/developer").data.decode()
    section = page.split('<section id="approach"')[1].split("</section>")[0]
    assert 'id="approachOn"' in section
    assert 'id="approachUnits"' in section and 'value="imperial"' in section and 'value="metric"' in section
