"""Tests for the operator-assigned node name."""

import os
import re
import stat

import pytest

from node_name import MAX_LENGTH, NodeName


@pytest.fixture
def names(tmp_path):
    return NodeName(str(tmp_path / "node-name"), dev_mode=True)


def test_unset_reads_as_empty(names):
    assert names.get() == ""


def test_round_trip(names):
    assert names.set("Sample Rooftop") == (True, None)
    assert names.get() == "Sample Rooftop"


def test_surrounding_whitespace_is_dropped(names):
    names.set("  Roof  ")
    assert names.get() == "Roof"


def test_clearing_the_name_is_allowed(names):
    """Empty means "list me by identifier", which is a legitimate choice."""
    names.set("Roof")
    assert names.set("") == (True, None)
    assert names.get() == ""


def test_a_name_can_be_replaced(names):
    names.set("Old")
    names.set("New")
    assert names.get() == "New"


def test_too_long_is_refused(names):
    ok, error = names.set("x" * (MAX_LENGTH + 1))
    assert ok is False
    assert "characters" in error
    assert names.get() == "", "nothing written when validation fails"


def test_exactly_the_limit_is_allowed(names):
    assert names.set("x" * MAX_LENGTH)[0] is True


@pytest.mark.parametrize("bad", ['<script>', 'a & b', 'say "hi"', "it's",
                                 "line\nbreak", "tab\there", "nul\x00byte"])
def test_characters_that_would_break_the_advertisement_are_refused(names, bad):
    """These land in an XML service file and a DNS-SD TXT record. The identity
    script escapes them as a second line of defence, but no legitimate node
    name needs them, so they are refused outright here."""
    ok, error = names.set(bad)
    assert ok is False
    assert error


def test_unicode_is_fine(names):
    assert names.set("Rooftop Café Sample 🦉")[0] is True
    assert names.get() == "Rooftop Café Sample 🦉"


def test_the_file_is_world_readable(names):
    """owl-mdns-identity reads it at boot to build the advertisement."""
    names.set("Roof")
    mode = stat.S_IMODE(os.stat(names.name_file).st_mode)
    assert mode & stat.S_IROTH


def test_an_unwritable_location_reports_rather_than_raises(tmp_path):
    names = NodeName(str(tmp_path / "missing" / "sub" / "node-name"),
                     dev_mode=True)
    (tmp_path / "missing").mkdir(mode=0o500)
    try:
        ok, error = names.set("Roof")
    finally:
        (tmp_path / "missing").chmod(0o700)
    assert ok is False
    assert "Could not save" in error


def test_a_rename_re_advertises(tmp_path):
    """The rename only reaches other nodes when the identity script reruns."""
    called = []
    script = tmp_path / "owl-mdns-identity"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)

    names = NodeName(str(tmp_path / "node-name"), dev_mode=False,
                     identity_script=str(script))
    names._republish = lambda: called.append(True)
    names.set("Roof")
    assert called == [True]


def test_re_advertising_failure_does_not_lose_the_name(tmp_path, monkeypatch):
    """The name is saved before the script runs, so a failure there delays the
    rename reaching the network rather than dropping it."""
    script = tmp_path / "owl-mdns-identity"
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)

    def boom(*a, **k):
        raise OSError("no exec")

    monkeypatch.setattr("node_name.subprocess.run", boom)
    names = NodeName(str(tmp_path / "node-name"), dev_mode=False,
                     identity_script=str(script))
    assert names.set("Roof") == (True, None)
    assert names.get() == "Roof"


def test_dev_mode_does_not_shell_out(tmp_path, monkeypatch):
    monkeypatch.setattr("node_name.subprocess.run",
                        lambda *a, **k: pytest.fail("should not run"))
    names = NodeName(str(tmp_path / "node-name"), dev_mode=True)
    assert names.set("Roof")[0] is True


def test_a_missing_identity_script_is_not_an_error(tmp_path, monkeypatch):
    """Standalone installs have retina-gui without the owl-os units."""
    monkeypatch.setattr("node_name.subprocess.run",
                        lambda *a, **k: pytest.fail("should not run"))
    names = NodeName(str(tmp_path / "node-name"), dev_mode=False,
                     identity_script=str(tmp_path / "nope"))
    assert names.set("Roof")[0] is True


# ── Over HTTP ──────────────────────────────────────────────────

def test_saving_a_name_over_http(app_client):
    import app as app_module

    response = app_client.post("/node-name", data={"name": "Sample Rooftop"})
    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "name": "Sample Rooftop"}
    assert app_module.node_name.get() == "Sample Rooftop"


def test_a_rejected_name_comes_back_as_a_400_with_a_reason(app_client):
    response = app_client.post("/node-name", data={"name": "<script>"})
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["ok"] is False
    assert payload["error"]


def test_the_name_appears_on_the_config_page(app_client):
    app_client.post("/node-name", data={"name": "Sample Rooftop"})
    body = app_client.get("/config").data.decode()
    assert "Sample Rooftop" in body


def test_the_config_page_shows_this_node_s_own_address(app_client):
    """owl.local is shared, so the address worth bookmarking is the node's."""
    body = app_client.get("/config").data.decode()
    assert "http://ret7a000001.local" in body


def test_renaming_is_not_offered_on_the_home_page(app_client):
    """It lives in the Identifiers section of the config page, with the other
    settings that save on their own rather than with the config form."""
    body = app_client.get("/", headers={"Host": "ret7a000001.local"}).data.decode()
    assert "nodeNameInput" not in body


# ── Applying a rename ──────────────────────────────────────────
# The Node tab's Apply: the name, and the radar config's rx.name with it.
# See docs/features/config-editor.md#applying-a-rename.


def _yaml(path):
    import yaml
    with open(path) as f:
        return yaml.safe_load(f) or {}


@pytest.fixture
def apply_service(app_client):
    """The apply service, stood in for, with its guard saying yes."""
    from unittest.mock import patch

    import app as app_module
    with patch.object(app_module, "apply_service") as svc:
        svc.check.return_value = (True, None)
        svc.request.return_value = {"state": "running"}
        yield svc


def test_applying_a_rename_writes_the_receiver_name_and_starts_one_apply(
        app_client, user_config_file, apply_service):
    import app as app_module
    before = _yaml(user_config_file)

    response = app_client.post("/node-name/apply", data={"name": "  Sample Rooftop "})

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "name": "Sample Rooftop", "applying": True,
                                   "status": {"state": "running"}}
    apply_service.request.assert_called_once_with()
    after = _yaml(user_config_file)
    assert after["location"]["rx"]["name"] == "Sample Rooftop"
    assert app_module.node_name.get() == "Sample Rooftop"
    # Nothing else in user.yml was touched.
    assert {k: v for k, v in after.items() if k != "location"} == \
           {k: v for k, v in before.items() if k != "location"}


def test_clearing_the_name_gives_the_receiver_the_node_id(app_client, user_config_file, apply_service):
    """The same fallback every other writer uses."""
    app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})
    assert app_client.post("/node-name/apply", data={"name": ""}).get_json()["applying"]
    assert _yaml(user_config_file)["location"]["rx"]["name"] == "ret7a000001"


def test_a_name_the_radar_already_has_restarts_nothing(app_client, user_config_file, apply_service):
    import app as app_module
    running = app_module.config_mgr.load_merged_config()["location"]["rx"]["name"]
    before = _yaml(user_config_file)

    body = app_client.post("/node-name/apply", data={"name": running}).get_json()

    assert body == {"ok": True, "name": running, "applying": False}
    apply_service.request.assert_not_called()
    assert _yaml(user_config_file) == before


def test_a_rename_keeps_a_tower_that_is_saved_but_not_applied(app_client, user_config_file, apply_service):
    """user.yml is ahead of the running config when an apply failed or waits."""
    import yaml
    saved = _yaml(user_config_file)
    saved.setdefault("location", {})["tx"] = {"latitude": 10.0, "longitude": 20.0, "altitude": 100, "name": "KTST-TV"}
    saved.setdefault("capture", {})["fc"] = 98100000
    with open(user_config_file, "w") as f:
        yaml.safe_dump(saved, f)

    app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})

    after = _yaml(user_config_file)
    assert after["location"]["rx"].pop("name") == "Sample Rooftop"
    saved["location"].get("rx", {}).pop("name", None)
    assert after == saved


def test_renaming_back_after_a_failed_restart_corrects_user_yml(app_client, user_config_file, apply_service):
    """The running config still has the old name, but the next merge would not."""
    import app as app_module
    running = app_module.config_mgr.load_merged_config()["location"]["rx"]["name"]
    app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})

    assert app_client.post("/node-name/apply", data={"name": running}).get_json()["applying"]
    assert _yaml(user_config_file)["location"]["rx"]["name"] == running


def test_an_unwritable_user_yml_changes_nothing_and_says_so(app_client, apply_service, monkeypatch):
    import app as app_module

    def refuse(_config):
        raise OSError("read-only file system")
    monkeypatch.setattr(app_module.config_mgr, "save_user_config", refuse)

    response = app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})

    assert response.status_code == 500
    assert "was not changed" in response.get_json()["error"]
    assert app_module.node_name.get() == ""
    apply_service.request.assert_not_called()


def test_a_broken_user_yml_is_reported_and_left_alone(app_client, user_config_file, apply_service):
    import app as app_module
    with open(user_config_file, "w") as f:
        f.write("location: [broken")

    response = app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})

    assert response.status_code == 500 and response.get_json()["ok"] is False
    assert app_module.node_name.get() == ""
    with open(user_config_file) as f:
        assert f.read() == "location: [broken"


def test_a_label_that_cannot_be_saved_puts_user_yml_back(app_client, user_config_file, apply_service, monkeypatch):
    import app as app_module
    monkeypatch.setattr(app_module.node_name, "set", lambda name: (False, "Could not save the name"))
    before = _yaml(user_config_file)

    assert app_client.post("/node-name/apply", data={"name": "Sample Rooftop"}).status_code == 400
    assert _yaml(user_config_file) == before
    apply_service.request.assert_not_called()


def test_a_refused_apply_changes_nothing(app_client, user_config_file, apply_service):
    """Refused before the write: neither the name nor user.yml moves."""
    import app as app_module
    apply_service.check.return_value = (False, "Auto-calibration is running.")
    before = _yaml(user_config_file)

    response = app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})

    assert response.status_code == 409
    assert response.get_json() == {"ok": False, "error": "Auto-calibration is running."}
    assert app_module.node_name.get() == ""
    assert _yaml(user_config_file) == before
    apply_service.request.assert_not_called()


def test_an_update_in_progress_refuses_the_rename(app_client, user_config_file, apply_service, monkeypatch):
    import app as app_module
    monkeypatch.setattr(app_module.device_state, "is_any_update_in_progress",
                        lambda: (True, "An update is installing"))

    response = app_client.post("/node-name/apply", data={"name": "Sample Rooftop"})

    assert response.status_code == 409
    assert "An update is installing" in response.get_json()["error"]
    assert app_module.node_name.get() == ""
    apply_service.request.assert_not_called()


def test_a_name_that_is_too_long_is_refused_before_anything_is_checked(app_client, apply_service):
    response = app_client.post("/node-name/apply", data={"name": "x" * 200})
    assert response.status_code == 400
    assert response.get_json()["ok"] is False
    apply_service.request.assert_not_called()


def test_a_node_with_no_location_only_saves_the_name(app_client, user_config_file, apply_service):
    """No receiver to name yet: the tower step writes it when the node is sited."""
    import yaml

    import app as app_module
    merged = app_module.config_mgr.load_merged_config()
    merged.pop("location", None)
    with open(os.environ["MERGED_CONFIG_PATH"], "w") as f:
        yaml.safe_dump(merged, f)
    before = _yaml(user_config_file)

    body = app_client.post("/node-name/apply", data={"name": "Sample Rooftop"}).get_json()

    assert body == {"ok": True, "name": "Sample Rooftop", "applying": False}
    assert _yaml(user_config_file) == before
    apply_service.request.assert_not_called()


def test_the_wizard_keeps_its_own_route_and_is_not_offered_this_one(app_client, apply_service, monkeypatch):
    """Mid-wizard, /node-name stays open and the applying route bounces."""
    import app as app_module
    monkeypatch.setattr(app_module.device_state, "is_setup_wizard_in_progress", lambda: True)

    assert app_client.post("/node-name/apply", data={"name": "Sample Rooftop"}).status_code == 302
    assert app_client.post("/node-name", data={"name": "Sample Rooftop"}).status_code == 200
    apply_service.request.assert_not_called()


def test_the_node_tab_s_button_applies(app_client):
    body = app_client.get("/config/node").data.decode()
    identifiers = body.split('<section id="identifiers"')[1].split("</section>")[0]
    assert re.search(r'id="nodeNameSave"[^>]*>Apply</button>', identifiers)
    assert "fetch('/node-name/apply'" in body
