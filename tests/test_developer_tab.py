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
    assert recorder.posts == [("start", {"minutes": "max", "delay": 0.0})]
    assert body["available"] is True and body["phase"] == "idle"
    app_client.post("/developer/recorder/start", json={})                       # the button's default
    app_client.post("/developer/recorder/start", json={"minutes": "8", "delay": "3"})
    assert recorder.posts[1:] == [("start", {"minutes": "max", "delay": 0.0}), ("start", {"minutes": 8.0, "delay": 3.0})]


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


# ── Download ───────────────────────────────────────────────────


def test_download_passes_the_tar_straight_through(app_client, developer_mode, recorder):
    r = app_client.get("/developer/recorder/download?name=rec-20261218T141804Z")
    assert r.status_code == 200 and r.data == b"tar-bytes"
    assert r.headers["Content-Disposition"] == 'attachment; filename="rec-20261218T141804Z.tar"'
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
