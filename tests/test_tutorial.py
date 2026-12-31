"""Tests for the guided tutorial.

The tour is drawn in the browser, so what can be held here is everything the
browser is handed: where a run starts, which steps it has, and that every
step still has something on its page to point at.
"""

import json
import re
import struct
from pathlib import Path

import pytest

import tutorial

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SELF = "ret7a000001"      # the node_id the app_client fixture writes
OTHER = "ret4a000001"


class FakePeers:
    """Stands in for the mDNS PeerDirectory, which needs a LAN to be real."""

    def __init__(self, *nodes):
        self._nodes = list(nodes)

    def peers(self):
        return self._nodes


def node(node_id, is_self=False):
    return {"node_id": node_id, "friendly_name": "", "hostname": f"{node_id}.local",
            "address": "192.0.2.10", "port": "80", "is_self": is_self, "healthz": None}


@pytest.fixture
def fleet(monkeypatch):
    """Give the running app a peer directory the test controls."""
    import app as app_module

    def set_nodes(*nodes):
        monkeypatch.setattr(app_module, "peers", FakePeers(*nodes))

    set_nodes(node(SELF, is_self=True))
    return set_nodes


def two_nodes(fleet):
    fleet(node(SELF, is_self=True), node(OTHER))


def payload_in(body):
    """The tour payload a page was rendered with, or None when it has none."""
    found = re.search(r"window\.OWL_TUTORIAL = (.*?);</script>", body)
    return json.loads(found.group(1)) if found else None


# ── The steps themselves ───────────────────────────────────────


def test_every_step_says_a_sentence_or_two():
    """A card is a caption, not a manual."""
    for step in tutorial.STEPS:
        body = step["body"]
        assert body.endswith("."), step["title"]
        assert 1 <= len(re.findall(r"[.!?](?:\s|$)", body)) <= 2, step["title"]


def test_the_pages_are_toured_in_order_and_the_tour_closes_on_summary():
    pages = [s["page"] for s in tutorial.STEPS]
    assert pages[-1] == "/summary"
    assert pages[:-1] == sorted(pages[:-1], key=["/summary", "/", "/config/node", "/config"].index)
    assert [s["closing"] for s in tutorial.STEPS] == [False] * (len(pages) - 1) + [True]


def test_a_single_node_skips_summary_s_opening_steps_but_not_the_closing_one():
    steps = tutorial.steps_for(include_summary=False)
    assert steps[0]["page"] == "/"
    assert [s["title"] for s in steps if s["page"] == "/summary"] == ["That's everything"]
    assert len(tutorial.steps_for(include_summary=True)) == len(tutorial.STEPS)


def test_the_closing_step_points_at_the_links_and_the_wiki():
    step = tutorial.STEPS[-1]
    assert [t["name"] for t in step["targets"]] == ["summary-resources", "summary-help"]
    assert step["link"]["url"] == "https://github.com/offworldlabs/owl-os/wiki"


def image_size(path):
    """Width and height of a PNG or JPEG, read from its header."""
    data = path.read_bytes()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])       # IHDR is always first
    assert data[:2] == b"\xff\xd8", path
    at = 2
    while at < len(data):
        marker, length = data[at + 1], struct.unpack(">H", data[at + 2:at + 4])[0]
        # The frame header (SOF0-SOF15, bar the three that are not frames).
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        at += 2 + length
    raise AssertionError(f"no frame header in {path}")


def test_every_example_image_exists_at_the_size_the_step_declares():
    """The card is laid out from the declared size, before the image loads."""
    images = [s["image"] for s in tutorial.STEPS if s["image"]]
    assert len({image["url"] for image in images}) == 6
    for image in images:
        path = PROJECT_ROOT / image["url"].lstrip("/")
        assert path.is_file(), image["url"]
        assert image_size(path) == (image["width"], image["height"]), image["url"]
        assert image["alt"]


def test_every_mark_is_on_its_image():
    """A mark is a point in the image's own pixels, so resizing the file moves it."""
    marked = [s["image"] for s in tutorial.STEPS if s["image"] and s["image"]["marks"]]
    assert marked
    for image in marked:
        for mark in image["marks"]:
            assert 0 <= mark["x"] <= image["width"] and 0 <= mark["y"] <= image["height"], image["url"]


def test_the_pages_are_joined_by_click_through_steps():
    """Summary hands over to Home, Home to Node Settings, and Node Settings to
    Radar Settings, each by a click on the page.

    Each is the last step on its page, so the click always changes page.
    """
    clicks = [i for i, s in enumerate(tutorial.STEPS) if s["click"]]
    assert [tutorial.STEPS[i]["page"] for i in clicks] == ["/summary", "/", "/config/node"]
    for i in clicks:
        assert tutorial.STEPS[i + 1]["page"] != tutorial.STEPS[i]["page"]


def test_the_last_step_is_not_a_click_through():
    assert not tutorial.STEPS[-1]["click"]


def test_the_controller_step_links_to_the_wiki():
    step = next(s for s in tutorial.STEPS if s["title"] == "Controller")
    assert step["link"]["url"].endswith("/wiki/3-Understanding-Node-Data")


# ── Starting a run ─────────────────────────────────────────────


def test_one_node_starts_on_home(app_client, fleet):
    response = app_client.get("/tutorial")
    assert response.status_code == 302
    assert response.headers["Location"] == "/?tutorial=1"


def test_several_nodes_start_on_summary(app_client, fleet):
    two_nodes(fleet)
    assert app_client.get("/tutorial").headers["Location"] == "/summary?tutorial=1&summary=1"


def test_demo_tours_summary_on_a_single_node_and_stays_in_demo(app_client, fleet):
    assert (app_client.get("/tutorial?demo=1").headers["Location"]
            == "/summary?tutorial=1&summary=1&demo=1")
    body = app_client.get("/summary?tutorial=1&demo=1").data.decode()
    run = payload_in(body)
    assert all(step["url"].endswith("&demo=1") for step in run["steps"])
    assert run["exit_url"] == "/summary?demo=1"


def test_a_run_cannot_start_mid_wizard(app_client, fleet):
    import app as app_module

    app_module.device_state.save_setup_wizard_step("location")
    response = app_client.get("/tutorial")
    assert response.headers["Location"] == "/set-up"


# ── What a page is handed ──────────────────────────────────────


def test_a_page_without_the_parameter_has_no_tour(app_client, fleet):
    body = app_client.get("/").data.decode()
    assert payload_in(body) is None
    assert "tutorial.js" not in body
    assert "tutorial.css" not in body


def test_a_step_page_carries_the_whole_run(app_client, fleet):
    body = app_client.get("/?tutorial=1").data.decode()
    run = payload_in(body)
    assert run["current"] == 0
    assert [s["url"] for s in run["steps"][:2]] == ["/?tutorial=1", "/?tutorial=2"]
    assert len(run["steps"]) == len(tutorial.steps_for(include_summary=False))
    assert run["exit_url"] == "/summary"
    assert "/static/tutorial.js" in body
    assert "/static/tutorial.css" in body


def test_step_numbers_follow_the_run_not_the_full_list(app_client, fleet):
    """With Summary toured, Home's first step is no longer step 1."""
    two_nodes(fleet)
    summary_steps = sum(1 for s in tutorial.STEPS if s["page"] == "/summary" and not s["closing"])
    assert payload_in(app_client.get("/?tutorial=1&summary=1").data.decode()) is None
    run = payload_in(app_client.get(f"/?tutorial={summary_steps + 1}&summary=1").data.decode())
    assert run["current"] == summary_steps
    assert run["steps"][summary_steps]["title"] == "Your node's Views page"


# ── A run keeps its shape ──────────────────────────────────────
#
# A step number is a position in the run's own step list, so the two are only
# meaningful together and the run has to say which list it means. Working it
# out again from the node count on every request renumbered a tour under its
# owner the moment a peer appeared or dropped.
# See docs/features/tutorial.md#which-steps-run.


def test_every_step_url_carries_the_run_shape(app_client, fleet):
    two_nodes(fleet)
    run = payload_in(app_client.get("/summary?tutorial=1&summary=1").data.decode())
    assert all("summary=1" in step["url"] for step in run["steps"])


def test_a_peer_appearing_does_not_renumber_a_running_tour(app_client, fleet):
    before = payload_in(app_client.get("/?tutorial=1").data.decode())
    two_nodes(fleet)
    assert payload_in(app_client.get("/?tutorial=1").data.decode()) == before


def test_a_peer_dropping_does_not_renumber_a_running_tour(app_client, fleet):
    two_nodes(fleet)
    url = "/summary?tutorial=1&summary=1"
    before = payload_in(app_client.get(url).data.decode())
    fleet(node(SELF, is_self=True))
    assert payload_in(app_client.get(url).data.decode()) == before


def test_demo_tours_summary_without_being_told_twice(app_client, fleet):
    """`demo=1` is the whole tour by definition, so it implies the shape and a
    link that carries only `demo=1` still works."""
    run = payload_in(app_client.get("/summary?tutorial=1&demo=1").data.decode())
    assert run is not None and run["steps"][0]["page"] == "/summary"


def test_the_tour_navigates_by_replacing_history(app_client, fleet):
    """A whole run occupies the one history entry it started in. Pushing an
    entry per step left Skip looking undone as soon as the owner pressed Back,
    because the entry behind them still carried ?tutorial=.
    See docs/features/tutorial.md#skip."""
    js = (PROJECT_ROOT / "static" / "tutorial.js").read_text()
    assert "window.location.replace(" in js
    assert "window.location.assign(" not in js


@pytest.mark.parametrize("url", [
    "/config?tutorial=1",      # a Home step, asked of Config
    "/?tutorial=0",
    "/?tutorial=999",
    "/?tutorial=banana",
    "/?tutorial=",
])
def test_a_link_that_names_no_step_here_renders_the_plain_page(app_client, fleet, url):
    response = app_client.get(url)
    assert response.status_code == 200
    assert payload_in(response.data.decode()) is None


def test_the_wizard_page_never_runs_the_tour(app_client, fleet):
    assert payload_in(app_client.get("/set-up?tutorial=1").data.decode()) is None


# ── Every step has something to point at ───────────────────────


def tokens_on(body):
    found = set()
    for value in re.findall(r'data-tutorial="([^"]+)"', body):
        found.update(value.split())
    return found


def test_every_target_exists_on_its_page(app_client, fleet):
    """A step whose target was renamed or removed would point at nothing.

    Home is fetched in demo mode because the tower row and telemetry card it
    points at are only drawn once a node has a tower and a telemetry package.
    """
    two_nodes(fleet)
    pages = {
        "/summary": tokens_on(app_client.get("/summary").data.decode()),
        "/": tokens_on(app_client.get("/?demo=1").data.decode()),
        "/config/node": tokens_on(app_client.get("/config/node").data.decode()),
        "/config": tokens_on(app_client.get("/config").data.decode()),
    }
    for step in tutorial.STEPS:
        for target in step["targets"]:
            assert target["name"] in pages[step["page"]], (step["title"], target["name"])


def test_a_desktop_tour_stays_on_the_pages_a_desktop_node_has(app_client, fleet, monkeypatch):
    monkeypatch.setenv("RETINA_PLATFORM", "desktop")
    two_nodes(fleet)
    steps = tutorial.steps_for(include_summary=True)
    titles = [s["title"] for s in steps]
    assert "/summary" not in {s["page"] for s in steps}
    assert "Wi-Fi network" not in titles and "SSH Access" not in titles
    assert (steps[-1]["page"], steps[-1]["title"], steps[-1]["targets"]) == ("/", "That's everything", [])
    assert (steps[-1]["centred"], steps[-1]["welcome"]) == (True, False)
    assert tutorial.payload("/", len(steps), True)["exit_url"] == "/"
    pages = {"/": tokens_on(app_client.get("/?demo=1").data.decode()),
             "/config/node": tokens_on(app_client.get("/config/node").data.decode()),
             "/config": tokens_on(app_client.get("/config").data.decode())}
    for s in steps:
        for target in s["targets"]:
            assert target["name"] in pages[s["page"]], (s["title"], target["name"])


def test_no_token_is_left_without_a_step(app_client, fleet):
    """The reverse: markup tagged for a step that no longer exists."""
    two_nodes(fleet)
    used = {t["name"] for s in tutorial.STEPS for t in s["targets"]}
    for url in ("/summary", "/?demo=1", "/config/node", "/config"):
        assert tokens_on(app_client.get(url).data.decode()) <= used, url


# ── The two ways in ────────────────────────────────────────────


def test_the_wizard_recommends_the_tour_on_its_last_step(app_client, fleet):
    body = app_client.get("/set-up").data.decode()
    complete = body.split('data-step="complete"')[1].split("<!--")[0]
    assert "recommend" in complete
    assert 'href="/tutorial"' in body.split('id="stepBtns-complete"')[1].split("</div>")[0]


def test_the_last_step_offers_no_way_out_until_completion_is_saved(app_client, fleet):
    """Both ways out of the wizard start hidden, and there is a way to retry.

    save-step {complete} is what clears the wizard state, and until it lands
    Home, Configuration and /tutorial all redirect back into the wizard. A
    Start tutorial link offered before it returned sent the owner round in a
    circle. See docs/features/setup-wizard.md#completion.
    """
    body = app_client.get("/set-up").data.decode()
    buttons = body.split('id="stepBtns-complete"')[1].split("</div>")[0]
    links = re.findall(r"<a\s[^>]*>", buttons)
    assert links, buttons
    for link in links:
        assert "display:none" in link, link
    assert 'id="completeRetryBtn"' in buttons

    js = (PROJECT_ROOT / "static" / "setup.js").read_text()
    # The one save-step call that is not fire-and-forget.
    assert "postJSON('/set-up/save-step', { step: 'complete' }).then(" in js


def test_a_click_on_the_last_step_cannot_cancel_the_return_to_radar():
    """/set-up/complete survives the page being left.

    Both links on the last step navigate away, and a navigation cancels an
    ordinary fetch still in the browser: a node left in Spectrum then finished
    setup with no radar. keepalive lets the request outlive the page, and it is
    sent before the links are shown. See docs/features/setup-wizard.md#completion.
    """
    js = (PROJECT_ROOT / "static" / "setup.js").read_text()
    assert "keepalive: !!keepalive" in js
    finish = js.split("function finishSetup()")[1].split("\n    }\n")[0]
    send = finish.index("postJSON('/set-up/complete', null, true)")
    assert send < finish.index("ways.forEach(function(a) { a.style.display = ''; })")


def test_the_wizard_in_demo_mode_starts_the_tour_in_demo_mode(app_client, fleet):
    body = app_client.get("/set-up?demo=1").data.decode()
    assert 'href="/tutorial?demo=1"' in body


def test_config_can_launch_the_tour_alone(app_client, fleet):
    body = app_client.get("/config/node").data.decode()
    section = body.split('<section id="tutorial"')[1].split("</section>")[0]
    assert 'href="/tutorial"' in section
    assert 'href="#tutorial"' in body.split('<aside class="side"')[1].split("</aside>")[0]


def test_the_closing_step_is_served_on_summary_at_the_end_of_either_run(app_client, fleet):
    """A single node's run never toured Summary, and still ends there."""
    last = len(tutorial.steps_for(include_summary=False))
    run = payload_in(app_client.get(f"/summary?tutorial={last}").data.decode())
    assert run["current"] == last - 1 and run["steps"][-1]["title"] == "That's everything"
    assert payload_in(app_client.get("/summary?tutorial=1").data.decode()) is None

    two_nodes(fleet)
    last = len(tutorial.STEPS)
    run = payload_in(app_client.get(f"/summary?tutorial={last}&summary=1").data.decode())
    assert run["current"] == last - 1


# ── The welcome ────────────────────────────────────────────────


class TestTheWelcome:
    def test_every_run_opens_with_the_welcome_on_its_first_page(self):
        with_summary = tutorial.steps_for(include_summary=True)
        without = tutorial.steps_for(include_summary=False)
        assert with_summary[0]["welcome"] and with_summary[0]["page"] == "/summary"
        assert without[0]["welcome"] and without[0]["page"] == "/"
        assert with_summary[1]["title"] == "List of nodes"
        assert without[1]["title"] == "Your node's Views page"

    def test_the_welcome_points_at_nothing_and_says_two_sentences(self):
        welcome = tutorial.STEPS[0]
        assert welcome["targets"] == []
        assert len(re.findall(r"[.!?](?:\s|$)", welcome["body"])) == 2

    def test_the_welcome_greets_the_owner_by_first_name(self, app_client):
        app_client.post('/set-up/contact',
                        data=json.dumps({"first_name": "Ada", "last_name": "Lovelace"}),
                        content_type='application/json')
        body = app_client.get('/?tutorial=1').data.decode()
        assert '"title": "Welcome, Ada!"' in body
        assert '"welcome": true' in body

    def test_without_a_contact_name_it_is_a_plain_welcome(self, app_client):
        """The node's name is not a person, so it does not stand in."""
        app_client.post("/node-name", data={"name": "Sample Rooftop"})
        body = app_client.get('/?tutorial=1').data.decode()
        assert '"title": "Welcome!"' in body
        assert "Sample Rooftop!" not in body

    def test_the_overlay_does_not_call_the_welcome_empty(self):
        js = (PROJECT_ROOT / "static" / "tutorial.js").read_text()
        assert "all.length === 0 && !steps[current].welcome" in js
        assert "card.classList.toggle('tut-welcome', !!step.welcome)" in js
