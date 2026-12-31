"""Tests for how the two Configuration pages are laid out.

Node Settings (/config/node) and Radar Settings (/config) are grouped around
how an owner thinks about the node. These hold which sections each page has
and their order, and the property the grouping must not break: every radar
field is inside the form Apply changes submits, and nothing else is, apart
from the Processing section's, which are inside a form of their own. That
section and its Testing group exist only in developer mode, so the layout is
checked in both modes. See docs/features/config-editor.md#page-layout.
"""

import os
import re

import pytest

# Each page's side nav, as (group, [(section id, label), ...]).
NODE_URL, RADAR_URL = "/config/node", "/config"
NODE_LAYOUT = [
    ("Node", [("identifiers", "Identifiers"), ("claim", "Node Claim"),
              ("contact", "How We Reach You"), ("network", "Network")]),
    ("Setup", [("wizard", "Setup Wizard"), ("tutorial", "Tutorial")]),
    ("Support", [("cloud", "Cloud Services"), ("remote", "Remote Support")]),
]
RADAR_LAYOUT = [
    ("Radar", [("mode", "Mode"), ("cached-towers", "Cached Towers"), ("tower", "Tower"),
               ("capture", "Capture")]),
    ("ADS-B", [("truth", "ADS-B Truth"), ("tar1090", "tar1090")]),
    ("Access", [("ssh", "SSH Access")]),
]
# The sections Apply changes saves, in this order. Mode is in the Radar group
# but outside the form: it is staged by its own control.
FORM_SECTIONS = ["cached-towers", "tower", "capture", "truth", "tar1090"]
# Developer mode adds one group, first, to the radar page only.
# See docs/features/config-editor.md#developer-mode
DEVELOPER_RADAR_LAYOUT = [("Testing", [("processing", "Processing")])] + RADAR_LAYOUT


def section_ids(layout):
    return [section for _, sections in layout for section, _ in sections]


class FakeTelemetry:
    """Stands in for the reader of retina-telemetry's status document."""

    def __init__(self, status):
        self._status = status

    def read(self):
        return self._status


@pytest.fixture
def telemetry(monkeypatch):
    """Control what this node believes about its own telemetry."""
    import app as app_module

    def set_status(status):
        monkeypatch.setattr(app_module, "telemetry_status", FakeTelemetry(status))

    set_status(None)
    return set_status


@pytest.fixture
def page(app_client, telemetry):
    """The radar page."""
    return app_client.get(RADAR_URL).data.decode()


@pytest.fixture
def node_page(app_client, telemetry):
    return app_client.get(NODE_URL).data.decode()


@pytest.fixture(params=["customer", "developer"])
def radar_laid_out(request, app_client, telemetry, temp_dir):
    """The radar page and the layout it must have, with developer mode off and on."""
    if request.param == "developer":
        open(os.path.join(temp_dir, "developer-mode"), "w").close()
        return app_client.get(RADAR_URL).data.decode(), DEVELOPER_RADAR_LAYOUT
    return app_client.get(RADAR_URL).data.decode(), RADAR_LAYOUT


@pytest.fixture(params=["node-customer", "node-developer", "radar-customer", "radar-developer"])
def laid_out(request, app_client, telemetry, temp_dir):
    """Each page and the layout it must have, with developer mode off and on."""
    which, mode = request.param.split("-")
    if mode == "developer":
        open(os.path.join(temp_dir, "developer-mode"), "w").close()
    if which == "node":
        return app_client.get(NODE_URL).data.decode(), NODE_LAYOUT
    return (app_client.get(RADAR_URL).data.decode(),
            DEVELOPER_RADAR_LAYOUT if mode == "developer" else RADAR_LAYOUT)


def section(body, section_id):
    """One section's markup, from its opening tag to its closing one."""
    return body.split(f'<section id="{section_id}"')[1].split("</section>")[0]


def named_fields(markup):
    """Every opening tag of a field that would be posted, as raw text."""
    return re.findall(r'<(?:input|select|textarea)\b[^>]*\bname="[^"]+"[^>]*>', markup)


def field_name(tag):
    return re.search(r'name="([^"]+)"', tag).group(1)


# ── Order ──────────────────────────────────────────────────────


def test_the_side_nav_is_grouped_as_designed(laid_out):
    page, layout = laid_out
    nav = page.split('<aside class="side"')[1].split("</aside>")[0]
    found = re.findall(r'<h3>([^<]+)</h3>|<a href="#([^"]+)"[^>]*>([^<]+)</a>', nav)
    groups = []
    for heading, section_id, label in found:
        if heading:
            groups.append((heading, []))
        else:
            groups[-1][1].append((section_id, label))
    assert groups == layout


def test_the_page_is_in_the_same_order_as_the_side_nav(laid_out):
    page, layout = laid_out
    assert re.findall(r'<section id="([^"]+)" class="cfg-section"', page) == section_ids(layout)


def test_each_group_is_titled_in_the_page_above_its_first_section(laid_out):
    page, layout = laid_out
    main = page.split("<main>")[1].split("</main>")[0]
    found = re.findall(r'<h2 class="cfg-group">([^<]+)</h2>|<section id="([^"]+)" class="cfg-section"', main)
    groups = []
    for title, section_id in found:
        if title:
            groups.append((title, []))
        else:
            groups[-1][1].append(section_id)
    assert groups == [(title, [section_id for section_id, _ in sections])
                      for title, sections in layout]


def test_each_section_is_headed_with_its_side_nav_label(laid_out):
    """One name per section, written the same in both places."""
    page, layout = laid_out
    for _, sections in layout:
        for section_id, label in sections:
            assert f"<h2>{label}</h2>" in section(page, section_id), section_id


def test_the_scrollspy_knows_every_section_in_page_order(laid_out):
    page, layout = laid_out
    listed = re.search(r"var sectionIds = (\[.*?\]);", page, re.S).group(1)
    assert re.findall(r"'([^']+)'", listed) == section_ids(layout)


# ── The form ───────────────────────────────────────────────────


def form_markup(page):
    return page.split('<form action="/config/save"')[1].split("</form>")[0]


def processing_form_markup(page):
    """The Processing form's markup, or "" outside developer mode."""
    if '<form action="/config/processing/save"' not in page:
        return ""
    return page.split('<form action="/config/processing/save"')[1].split("</form>")[0]


def test_the_form_wraps_the_tower_capture_and_ads_b_sections_and_nothing_else(radar_laid_out):
    page, _ = radar_laid_out
    assert re.findall(r'<section id="([^"]+)"', form_markup(page)) == FORM_SECTIONS


def test_no_section_is_on_both_pages_and_none_is_lost(app_client, telemetry):
    """The split moved sections; it must not have dropped or doubled one."""
    node = re.findall(r'<section id="([^"]+)"', app_client.get(NODE_URL).data.decode())
    radar = re.findall(r'<section id="([^"]+)"', app_client.get(RADAR_URL).data.decode())
    assert node == section_ids(NODE_LAYOUT) and radar == section_ids(RADAR_LAYOUT)
    assert not set(node) & set(radar)


def test_the_node_page_posts_no_radar_field_and_has_no_apply_bar(node_page):
    """Radar fields live on the radar page alone, with the form that saves them."""
    assert '<form action="/config/save"' not in node_page
    assert 'id="applyBtn"' not in node_page
    main = node_page.split("<main>")[1].split("</main>")[0]
    assert not [f for f in named_fields(main) if "." in field_name(f)]


def test_each_page_is_one_tab_and_marks_its_own_as_active(app_client, telemetry):
    for url, tab, heading in ((NODE_URL, "Node", "Node Settings"), (RADAR_URL, "Radar", "Radar Settings")):
        body = app_client.get(url).data.decode()
        subnav = body.split('<div class="subnav">')[1].split("</div>")[0]
        assert re.findall(r'<a class="nav-tab active"[^>]*>([^<]+)</a>', subnav) == [tab]
        assert f"<h1>{heading}" in body


def test_the_form_posts_every_radar_field_on_the_page(radar_laid_out):
    """A radar field outside the form is silently left out of the POST, which
    the server reads as that setting having been cleared."""
    page, _ = radar_laid_out
    main = page.split("<main>")[1].split("</main>")[0]
    main = main.replace(processing_form_markup(page), "")
    radar = {field_name(f) for f in named_fields(main) if "." in field_name(f)}
    inside = {field_name(f) for f in named_fields(form_markup(page))}

    assert {n.split(".")[0] for n in radar} == {
        "capture", "location", "truth", "tar1090"}
    assert radar <= inside, sorted(radar - inside)
    # No field reaches into the form from outside it either.
    assert not [f for f in named_fields(main) if 'form="configForm"' in f]


def test_the_processing_form_posts_every_processing_field_and_only_those(app_client, telemetry, developer_mode):
    """The Processing section saves on its own, so its fields must all be in
    its own form, and none of them anywhere else."""
    page = app_client.get("/config").data.decode()
    main = page.split("<main>")[1].split("</main>")[0]
    everywhere = [field_name(f) for f in named_fields(main) if field_name(f).startswith("process.")]
    inside = [field_name(f) for f in named_fields(processing_form_markup(page))
              if field_name(f) != "csrf_token"]
    assert inside and all(n.startswith("process.") for n in inside)
    assert sorted(everywhere) == sorted(inside)
    assert "<form" not in processing_form_markup(page)


def test_the_form_holds_no_nested_form(radar_laid_out):
    """A nested <form> is dropped by the parser, so the fields after it would
    post on their own and Apply changes would save a subset of the page."""
    page, _ = radar_laid_out
    assert "<form" not in form_markup(page)


def test_a_save_stores_fields_from_every_group_in_the_form(app_client, user_config_file):
    """The server's side of the same thing: Radar and ADS-B fields arrive in
    one POST and are stored."""
    import yaml

    response = app_client.post("/config/save", data={
        "capture.fs": "1000000",
        "capture.fc": "500000000",
        "capture.device_type": "RspDuo",
        "capture.device_agcSetPoint": "-40",
        "capture.device_gainReductionA": "35",
        "capture.device_gainReductionB": "30",
        "capture.device_lnaState": "5",
        "capture.device_dabNotch": "on",
        "capture.device_rfNotch": "on",
        "capture.device_bandwidthNumber": "5",
        "location.rx_latitude": "40.0",
        "location.rx_longitude": "-75.0",
        "location.rx_altitude": "30",
        "location.tx_latitude": "40.5",
        "location.tx_longitude": "-75.5",
        "location.tx_altitude": "250",
        "location.tx_name": "KTST-TV",
        "truth.enabled": "on",
        "truth.tar1090": "tar1090.example.com",
        "truth.adsb2dd": "localhost:49155",
        "truth.delay_tolerance": "3.5",
        "truth.doppler_tolerance": "6.5",
        "tar1090.adsblol_fallback": "on",
        "tar1090.adsblol_radius": "77",
    }, follow_redirects=False)
    assert response.status_code == 302

    with open(user_config_file) as f:
        saved = yaml.safe_load(f)
    assert saved["capture"]["device"]["lnaState"] == 5
    assert saved["location"]["tx"]["name"] == "KTST-TV"
    assert saved["truth"]["adsb"]["delay_tolerance"] == 3.5
    assert saved["tar1090"]["adsblol_radius"] == 77


# ── Tower ──────────────────────────────────────────────────────


def test_the_center_frequency_is_shown_with_the_tower_not_in_capture(page):
    """Shown in the Tower section's Transmitter block, but still the capture
    setting it always was. See docs/features/config-editor.md#tower-section."""
    tower = section(page, "tower")
    names = [field_name(f) for f in named_fields(tower)]
    assert names.index("location.tx_name") < names.index("capture.fc") < names.index("location.tx_latitude")
    assert "capture.fc" not in [field_name(f) for f in named_fields(section(page, "capture"))]
    main = page.split("<main>")[1].split("</main>")[0]
    assert [field_name(f) for f in named_fields(main)].count("capture.fc") == 1


def test_the_center_frequency_reports_its_own_error_where_it_is_shown(app_client, telemetry):
    """The Tower section is hand-built, so it has to look the error up itself."""
    page = app_client.post("/config/save", data={"capture.fc": "not a number"}).data.decode()
    field = [f for f in named_fields(section(page, "tower")) if field_name(f) == "capture.fc"][0]
    assert "is-invalid" in field


@pytest.mark.parametrize("bad", ["-5", "0", "999", "2000000001"])
def test_a_center_frequency_the_sdr_cannot_tune_is_refused_and_not_saved(app_client, telemetry, user_config_file, bad):
    """The browser's own check can be bypassed, so the server has to hold the range."""
    import yaml

    with open(user_config_file) as f:
        before = yaml.safe_load(f)
    page = app_client.post("/config/save", data={"capture.fc": bad}).data.decode()
    field = [f for f in named_fields(section(page, "tower")) if field_name(f) == "capture.fc"][0]
    assert "is-invalid" in field
    with open(user_config_file) as f:
        assert yaml.safe_load(f) == before


def test_the_center_frequency_box_carries_the_tuning_range(page):
    from config_schema import FC_MAX_HZ, FC_MIN_HZ

    field = [f for f in named_fields(section(page, "tower")) if field_name(f) == "capture.fc"][0]
    assert f'min="{FC_MIN_HZ}"' in field and f'max="{FC_MAX_HZ}"' in field


@pytest.mark.parametrize("good", [1000, 98100000, 503000000, 2000000000])
def test_the_tuning_range_takes_every_frequency_a_node_uses(good):
    from config_schema import CaptureFormConfig

    fields = {"fs": 2000000, "device_type": "RspDuo", "device_agcSetPoint": -60, "device_gainReductionA": 40,
              "device_gainReductionB": 40, "device_lnaState": 4, "device_dabNotch": True, "device_rfNotch": True,
              "device_bandwidthNumber": 0}
    assert CaptureFormConfig(fc=good, **fields).fc == good


def test_a_staged_mode_change_counts_as_an_unsaved_change(page):
    """Mode is not a form field, so the counter has to be told about it."""
    assert "mode.dataset.staged === '1'" in page
    assert "segmented.dataset.staged = selectedMode !== loadedMode ? '1' : ''" in page
    assert "document.addEventListener('owl:mode-staged', update)" in page


def test_the_mode_row_can_wrap_on_a_narrow_screen(page):
    assert 'class="toggle-row mode-row"' in section(page, "mode")
    import os

    with open(os.path.join(os.path.dirname(__file__), "..", "static", "common.css")) as f:
        assert ".toggle-row.mode-row { flex-wrap: wrap; }" in f.read()


def test_cached_towers_holds_the_tower_list_and_no_radar_field(page):
    cached = section(page, "cached-towers")
    assert 'id="towerPresetSelect"' in cached and 'id="towerManageList"' in cached
    assert not named_fields(cached)


# ── The receiver goes by the node's name ───────────────────────


@pytest.fixture
def named(monkeypatch):
    """Give the node a name, or none."""
    import app as app_module

    def set_name(name):
        monkeypatch.setattr(app_module.node_name, "get", lambda: name)

    return set_name


def test_the_tower_section_shows_the_node_s_name_and_cannot_change_it(app_client, telemetry, named):
    named("Sample Rooftop")
    tower = section(app_client.get("/config").data.decode(), "tower")
    assert re.search(r'id="rxNameDisplay">\s*Sample Rooftop\s*<', tower)
    assert '<input type="text" name="location.rx_name"' not in tower
    assert 'href="/config/node#identifiers"' in tower


def test_the_tower_section_does_not_post_the_receiver_name(app_client, telemetry, named):
    """The server decides it on every write, so the page posts no copy the
    browser could change. See docs/features/config-editor.md#receiver-name."""
    named("Sample Rooftop")
    tower = section(app_client.get("/config").data.decode(), "tower")
    assert 'name="location.rx_name"' not in tower


def test_an_unnamed_node_s_receiver_goes_by_its_id(app_client, telemetry, named):
    """The same value the setup wizard writes."""
    named("")
    tower = section(app_client.get("/config").data.decode(), "tower")
    assert re.search(r'id="rxNameDisplay">\s*ret7a000001\s*<', tower)


def test_a_save_writes_the_node_s_name_as_the_receiver_name(app_client, user_config_file, named):
    """Decided server-side, so it lands even though the form posts no copy."""
    import yaml

    named("Sample Rooftop")
    response = app_client.post("/config/save", data={
        "location.rx_latitude": "40.0", "location.rx_longitude": "-75.0",
        "location.rx_altitude": "30", "location.tx_latitude": "40.5",
        "location.tx_longitude": "-75.5", "location.tx_altitude": "250",
        "location.tx_name": "KTST-TV",
    }, follow_redirects=False)
    assert response.status_code == 302

    with open(user_config_file) as f:
        saved = yaml.safe_load(f)
    assert saved["location"]["rx"]["name"] == "Sample Rooftop"


def test_a_numeric_node_name_stays_a_string(app_client, user_config_file, named):
    """parse_flat_form_data used to coerce the posted copy, so a node named
    "1234" was stored as an int and "true" as a bool."""
    import yaml

    named("1234")
    response = app_client.post("/config/save", data={
        "location.rx_latitude": "40.0", "location.rx_longitude": "-75.0",
        "location.rx_altitude": "30", "location.tx_latitude": "40.5",
        "location.tx_longitude": "-75.5", "location.tx_altitude": "250",
        "location.tx_name": "KTST-TV",
    }, follow_redirects=False)
    assert response.status_code == 302

    with open(user_config_file) as f:
        saved = yaml.safe_load(f)
    assert saved["location"]["rx"]["name"] == "1234"


def test_a_posted_receiver_name_is_ignored(app_client, user_config_file, named):
    """The browser cannot set it, however the POST is crafted."""
    import yaml

    named("Sample Rooftop")
    response = app_client.post("/config/save", data={
        "location.rx_latitude": "40.0", "location.rx_longitude": "-75.0",
        "location.rx_altitude": "30", "location.tx_latitude": "40.5",
        "location.tx_longitude": "-75.5", "location.tx_altitude": "250",
        "location.tx_name": "KTST-TV",
        "location.rx_name": "Somewhere Else",
    }, follow_redirects=False)
    assert response.status_code == 302

    with open(user_config_file) as f:
        saved = yaml.safe_load(f)
    assert saved["location"]["rx"]["name"] == "Sample Rooftop"


# ── Identifiers ────────────────────────────────────────────────


def test_identifiers_shows_the_name_the_address_and_the_local_id(node_page):
    identifiers = section(node_page, "identifiers")
    assert 'id="nodeNameInput"' in identifiers
    assert "http://ret7a000001.local" in identifiers
    assert re.search(r'id="nodeLocalId">\s*ret7a000001\s*<', identifiers)


def test_identifiers_shows_the_server_id_once_the_node_has_one(app_client, telemetry):
    telemetry({"state": "streaming", "detail": None, "node_ref": "ndexample0000001",
               "node_id": "ret7a000001", "stale": False, "last_report": None, "claim": None})
    identifiers = section(app_client.get(NODE_URL).data.decode(), "identifiers")
    assert re.search(r'id="nodeServerId">\s*ndexample0000001\s*<', identifiers)


@pytest.mark.parametrize("status", [
    None,                                               # no telemetry package
    {"state": "registering", "detail": None, "node_ref": None, "node_id": "ret7a000001",
     "stale": False, "last_report": None, "claim": None},   # not registered yet
])
def test_identifiers_says_so_when_there_is_no_server_id(app_client, telemetry, status):
    telemetry(status)
    identifiers = section(app_client.get(NODE_URL).data.decode(), "identifiers")
    assert "Not assigned yet" in identifiers
    assert "None" not in identifiers.split('id="nodeServerId"')[1].split("</div>")[0]


# ---------------------------------------------------------------------------
# Wording an owner reads elsewhere
# ---------------------------------------------------------------------------

def _owner_text(path):
    """A template or script with its comments taken out."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith(("//", "*", "/*")))


def test_nothing_an_owner_reads_still_sends_them_to_the_configuration_page():
    """There is no tab of that name now: the wizard and the tutorial's
    description name the Node or Radar tab, and Views instead of Home."""
    root = os.path.join(os.path.dirname(__file__), "..")
    setup_dir = os.path.join(root, "templates", "setup")
    paths = [os.path.join(setup_dir, name) for name in sorted(os.listdir(setup_dir))]
    paths += [os.path.join(root, "templates", "config.html"), os.path.join(root, "static", "setup.js"),
              os.path.join(root, "templates", "login.html")]
    for path in paths:
        text = _owner_text(path)
        assert "Configuration page" not in text, path
        assert "from Configuration" not in text and "under Configuration" not in text, path
        assert "Home and" not in text, path


# ── Desktop node ───────────────────────────────────────────────


def test_a_desktop_node_hides_the_host_only_settings(app_client, telemetry, monkeypatch):
    monkeypatch.setenv("RETINA_PLATFORM", "desktop")
    radar = app_client.get("/config").data.decode()
    node = app_client.get("/config/node").data.decode()
    home = app_client.get("/").data.decode()
    setup = app_client.get("/set-up").data.decode()
    for body in (radar, node, home, setup):
        for host_only in ('id="network"', 'id="ssh"', 'id="cloud"', 'id="remote"', "/network/",
                          "/ssh-keys", ">Access<", ">Support<", "/mender/cloud-services", "/remote-access/", "/node-name",
                          "/api/sdrconnect/ready", '<nav class="nav">', 'href="/summary"',
                          'owl-os <span class="mono">', 'data-mode="sdrconnect"'):
            assert host_only not in body, host_only
    assert 'data-mode="radar"' in radar and 'data-mode="spectrum"' in radar
    assert 'id="identifiers"' in node and 'id="claim"' not in node
    assert "RETINA Node Setup" in setup
