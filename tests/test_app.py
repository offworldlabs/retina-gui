"""Tests for Flask app routes."""
import importlib
import json
import os
import re
from unittest.mock import MagicMock, patch

import pytest
import yaml


class TestSharedServiceSingletons:
    """Anything owning a socket, a thread or in-memory run state must exist
    exactly once per process.

    app.py's module body executes twice: systemd runs it as `__main__`
    (`python3 src/app.py`), and the first time a route does
    `from app import ...` Python imports the same file again under the name
    `app`. Anything constructed at app.py's module level therefore exists
    twice in a single process.

    That was not academic. When retina-gui still fed the sidecar, two
    RetinaTrackerClient instances produced two connections to a socket that
    accepted one at a time: one served, one left unread in the kernel backlog
    forever. Which won was a startup race, and when the calibrator held the
    loser its frames and its RESET went nowhere, silently, because
    confirmed-track events arrived over a file tail that kept working
    regardless.

    retina-gui no longer feeds that socket, so that particular failure is
    gone, but the rule it taught is not: a second instance is a second tail
    thread over the same file and a second set of listeners, and the
    calibrator holding one while the page holds another is the same class of
    bug. Constructing them in services.py fixes it, because that module is
    only reachable under one name. These assertions fail if one migrates
    back.
    """

    def test_services_are_shared_not_reconstructed_by_app(self):
        import app
        import services

        for name in ("retina_tracker_client", "calibrator",
                     "blah2_client", "apply_service", "device_state",
                     "config_mgr"):
            assert getattr(app, name) is getattr(services, name), (
                f"app.{name} is a second instance — it must be imported from "
                "services, not constructed in app.py, which runs twice")

    def test_the_calibrator_uses_the_shared_sidecar_client(self):
        import services

        assert services.calibrator._tracker_client is services.retina_tracker_client


class TestIndexRoute:
    """Test the home page (/)."""

    def test_index_loads(self, app_client):
        """Index page should load successfully."""
        response = app_client.get('/')
        assert response.status_code == 200
        assert b'OWL-OS' in response.data

    def test_index_shows_node_id(self, app_client):
        """Index should display node ID from config."""
        response = app_client.get('/')
        assert response.status_code == 200
        assert b'ret7a000001' in response.data

    def test_index_shows_node_id_unknown(self, app_client_no_node_id):
        """Index should show 'Unknown' when node_id is missing."""
        response = app_client_no_node_id.get('/')
        assert response.status_code == 200
        assert b'Unknown' in response.data

    def test_index_links_to_config(self, app_client):
        """Index should have link to /config page."""
        response = app_client.get('/')
        assert response.status_code == 200
        assert b'href="/config"' in response.data

    def test_services_section(self, app_client):
        """Index should show the Services section heading in radar mode."""
        response = app_client.get('/')
        assert response.status_code == 200
        assert b'Services' in response.data

    def test_ssh_keys_on_config_page(self, app_client):
        """SSH keys should be on config page, not index."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'SSH Access' in response.data
        assert b'Add key' in response.data

    def test_index_shows_version_labels(self, app_client):
        """Index should show owl-os and retina-node version labels."""
        response = app_client.get('/')
        assert response.status_code == 200
        assert b'owl-os' in response.data
        assert b'retina-node' in response.data


class TestMenderVersions:
    """Test MenderClient.get_versions() method."""

    def test_versions_parsed_correctly(self):
        """Should parse owl-os and retina-node versions from mender output."""
        from mender import MenderClient
        mock_output = """rootfs-image.version=v0.5.0
rootfs-image.owl-os-pi5.version=v0.5.0
data-docker.mender-docker-compose.retina-node.version=retina-node-v0.3.2
artifact_name=owl-os-pi5-v0.5.0"""

        client = MenderClient()
        with patch('mender.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=mock_output)
            owl_os, retina_node = client.get_versions()

        assert owl_os == 'v0.5.0'
        assert retina_node == 'v0.3.2'

    def test_retina_node_not_installed(self):
        """Should return None for retina-node if not in mender output."""
        from mender import MenderClient
        mock_output = """rootfs-image.version=v0.5.0
rootfs-image.owl-os-pi5.version=v0.5.0
artifact_name=owl-os-pi5-v0.5.0"""

        client = MenderClient()
        with patch('mender.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=mock_output)
            owl_os, retina_node = client.get_versions()

        assert owl_os == 'v0.5.0'
        assert retina_node is None

    def test_mender_not_available(self):
        """Should return None, None if mender-update not found."""
        from mender import MenderClient

        client = MenderClient()
        with patch('mender.subprocess.run') as mock_run:
            mock_run.side_effect = FileNotFoundError()
            owl_os, retina_node = client.get_versions()

        assert owl_os is None
        assert retina_node is None

    def test_mender_command_fails(self):
        """Should return None, None if mender-update returns error."""
        from mender import MenderClient

        client = MenderClient()
        with patch('mender.subprocess.run') as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout='', stderr='error')
            owl_os, retina_node = client.get_versions()

        assert owl_os is None
        assert retina_node is None


class TestConfigPageRoute:
    """Test the config page (/config)."""

    def test_config_page_loads(self, app_client):
        """Config page should load with all sections."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'Capture' in response.data
        assert b'Location' in response.data
        assert b'ADS-B Truth' in response.data
        assert b'tar1090' in response.data

    def test_config_shows_capture_values(self, app_client):
        """Capture values from user.yml should appear."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'value="2000000" selected' in response.data  # fs value (select)
        assert b'503000000' in response.data  # fc value
        assert b'RspDuo' in response.data  # device type

    def test_config_shows_location_values(self, app_client):
        """Location values from user.yml should appear."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'37.7749' in response.data  # rx latitude
        # Not the stored rx name: Location shows the node's own name instead.
        # See tests/test_config_layout.py and
        # docs/features/config-editor.md#receiver-name
        assert b'Example RX' not in response.data

    def test_config_shows_truth_values(self, app_client):
        """Truth/ADS-B values from user.yml should appear."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'tar1090.example.com' in response.data  # tar1090 server
        assert b'localhost:49155' in response.data  # adsb2dd

    def test_config_shows_tar1090_values_split(self, app_client):
        """tar1090 adsb_source should be split into 3 fields."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'192.0.2.10' in response.data  # host
        assert b'30005' in response.data  # port
        assert b'beast_in' in response.data  # protocol

    def test_config_no_retina_node(self, app_client_no_retina):
        """Should show message when retina-node not installed, but cloud services visible."""
        response = app_client_no_retina.get('/config')
        assert response.status_code == 200
        assert b'retina-node is installed' in response.data
        # Cloud Services should still be visible, on the node page, which
        # works without the radar and so carries no such message.
        response = app_client_no_retina.get('/config/node')
        assert response.status_code == 200
        assert b'Cloud Services' in response.data
        assert b'retina-node is installed' not in response.data
        assert b'cloudServicesToggle' in response.data

    def test_config_shows_apply_button(self, app_client):
        """Config page should have Apply changes button when retina-node installed."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'Apply changes' in response.data

    def test_no_signal_help_starts_hidden(self, app_client):
        """The meter script reveals it; the page must not show it on load."""
        response = app_client.get('/config')
        assert b'id="noSignalHelp" style="display:none;' in response.data
        assert b'id="restartRadarBtn"' in response.data
        assert b'data-safe-settings' in response.data

    def test_overload_help_starts_hidden(self, app_client):
        """The meter script reveals it while a tuner stays overloaded."""
        response = app_client.get('/config')
        assert b'id="overloadHelp" style="display:none;' in response.data
        assert b'id="overloadQuickCalBtn"' in response.data
        assert response.data.count(b'data-safe-settings>Use safe settings') == 2

    def test_safe_settings_are_the_least_sensitive_the_form_accepts(self):
        """Use safe settings fills these fields and submits. A renamed field
        would be silently skipped, and a value off the calibrator's limits
        would no longer be the safest setting."""
        import re

        from calibrator import GAIN_REDUCTION_MAX, LNA_STATE_MAX
        from config_schema import CaptureFormConfig

        with open(os.path.join(os.path.dirname(__file__), '..',
                               'templates', 'config.html')) as f:
            src = f.read()
        block = src[src.index('var SAFE_SETTINGS = {'):]
        block = block[:block.index('};')]
        settings = dict(re.findall(r"'capture\.(\w+)': (\d+)", block))
        assert settings == {
            'device_gainReductionA': str(GAIN_REDUCTION_MAX),
            'device_gainReductionB': str(GAIN_REDUCTION_MAX),
            'device_lnaState': str(LNA_STATE_MAX),
        }
        fields = getattr(CaptureFormConfig, 'model_fields', None) or CaptureFormConfig.__fields__
        assert set(settings) <= set(fields)

    def test_cloud_services_toggle_not_hardcoded_checked(self, app_client):
        """Cloud services toggle should not hardcode checked attribute."""
        response = app_client.get('/config')
        assert response.status_code == 200
        assert b'id="cloudServicesToggle" checked' not in response.data


class TestConfigSaveRoute:
    """Test the /config/save POST route.

    Note: The form uses flat field names like 'capture.device_type' not nested
    'capture.device.type' because we use flat Pydantic schemas for validation.
    """

    def test_save_accepts_an_empty_location(self, app_client, user_config_file):
        """A node legitimately has no location until its owner picks a tower,
        so clearing every field must be allowed rather than rejected."""
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '', 'location.rx_longitude': '',
            'location.rx_altitude': '', 'location.rx_name': '',
            'location.tx_latitude': '', 'location.tx_longitude': '',
            'location.tx_altitude': '', 'location.tx_name': '',
        }, follow_redirects=False)

        assert response.status_code == 302

    def test_save_rejects_a_partial_location(self, app_client, user_config_file):
        """blah2 derives its whole bistatic solution from these six numbers, and
        a missing one becomes NaN rather than an error, so the radar would run
        and silently associate nothing. This is where an owner finds out."""
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '42.241528',
            'location.rx_longitude': '-72.648361',
            'location.rx_altitude': '619.2',
            'location.rx_name': 'ret8a000001',
        }, follow_redirects=False)

        # Re-renders the form with errors rather than redirecting.
        assert response.status_code == 200
        assert b'all six coordinates or none' in response.data

    def test_save_valid_config(self, app_client, user_config_file):
        """Valid config should be saved to user.yml."""
        response = app_client.post('/config/save', data={
            'capture.fs': '1000000',
            'capture.fc': '500000000',
            'capture.device_type': 'RspDuo',
            'capture.device_agcSetPoint': '-40',
            'capture.device_gainReductionA': '35',
            'capture.device_gainReductionB': '30',
            'capture.device_lnaState': '5',
            'capture.device_dabNotch': 'on',
            'capture.device_rfNotch': 'on',
            'capture.device_bandwidthNumber': '5'
        }, follow_redirects=False)

        # Should redirect on success
        assert response.status_code == 302

        # Check file was updated
        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        assert saved['capture']['fs'] == 1000000
        assert saved['capture']['fc'] == 500000000
        assert saved['capture']['device']['gainReduction'] == [35, 30]
        assert saved['capture']['device']['lnaState'] == 5

    # The capture section as the page shows the 503 MHz merged config, so a
    # test changes only what an owner would. See conftest.sample_merged_config.
    SHOWN_CAPTURE = {
        'capture.fs': '2000000',
        'capture.fc': '503000000',
        'capture.device_type': 'RspDuo',
        'capture.device_agcSetPoint': '-50',
        'capture.device_gainReductionA': '40',
        'capture.device_gainReductionB': '40',
        'capture.device_lnaState': '4',
        'capture.device_dabNotch': 'on',
        'capture.device_rfNotch': 'on',
        'capture.device_bandwidthNumber': '0',
    }

    def _save_capture(self, app_client, user_config_file, **changes):
        form = dict(self.SHOWN_CAPTURE)
        for key, value in changes.items():
            if value is None:
                form.pop('capture.' + key)  # an unticked box is not posted
            else:
                form['capture.' + key] = value
        response = app_client.post('/config/save', data=form, follow_redirects=False)
        assert response.status_code == 302
        with open(user_config_file) as f:
            saved = yaml.safe_load(f)['capture']
        # user.yml keeps only what differs from the merged config, so read
        # through to it for the rest.
        return {'fs': saved.get('fs', 2000000),
                'dabNotch': saved.get('device', {}).get('dabNotch', True),
                'rfNotch': saved.get('device', {}).get('rfNotch', True)}

    def test_a_new_fc_brings_its_band_s_sample_rate_and_notches(self, app_client, user_config_file):
        """Picking an FM tower on the page drops fs to 250 kHz and turns off
        the FM notch, without the owner touching either.
        See docs/features/towers.md#capture-settings-follow-the-band"""
        capture = self._save_capture(app_client, user_config_file, fc='98500000')
        assert capture == {'fs': 250000, 'dabNotch': True, 'rfNotch': False}

    def test_what_the_owner_changed_in_the_same_save_is_kept(self, app_client, user_config_file):
        """A box left as the page showed it cannot be told from one the owner
        meant to keep, so it follows the band: only a change is the owner's."""
        capture = self._save_capture(app_client, user_config_file, fc='98500000',
                                     fs='500000', device_dabNotch=None)
        assert capture == {'fs': 500000, 'dabNotch': False, 'rfNotch': False}

    def test_an_unchanged_fc_leaves_the_owner_s_settings_alone(self, app_client, user_config_file):
        """Only a change of fc moves them: an owner who turned the FM notch off
        on a UHF tower keeps it off on every later save."""
        capture = self._save_capture(app_client, user_config_file, device_rfNotch=None)
        assert capture == {'fs': 2000000, 'dabNotch': True, 'rfNotch': False}

    def test_save_unchecked_checkbox(self, app_client, user_config_file):
        """Unchecked checkboxes should be saved as False."""
        response = app_client.post('/config/save', data={
            'capture.fs': '2000000',
            'capture.fc': '503000000',
            'capture.device_type': 'RspDuo',
            'capture.device_agcSetPoint': '-50',
            'capture.device_gainReductionA': '40',
            'capture.device_gainReductionB': '40',
            'capture.device_lnaState': '4',
            # dabNotch and rfNotch NOT included (unchecked)
            'capture.device_bandwidthNumber': '0'
        }, follow_redirects=False)

        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        assert saved['capture']['device']['dabNotch'] is False
        assert saved['capture']['device']['rfNotch'] is False

    def test_save_invalid_gain_reduction(self, app_client):
        """Invalid gain reduction should show validation error."""
        response = app_client.post('/config/save', data={
            'capture.fs': '2000000',
            'capture.fc': '503000000',
            'capture.device_type': 'RspDuo',
            'capture.device_agcSetPoint': '-50',
            'capture.device_gainReductionA': '100',  # Invalid: > 59
            'capture.device_gainReductionB': '40',
            'capture.device_lnaState': '4',
            'capture.device_dabNotch': 'on',
            'capture.device_rfNotch': 'on',
            'capture.device_bandwidthNumber': '0'
        })

        # Should return 200 with form (not redirect)
        assert response.status_code == 200
        assert b'is-invalid' in response.data
        assert b'less than or equal to 59' in response.data

    def test_save_invalid_lna_state(self, app_client):
        """Invalid LNA state should show validation error."""
        response = app_client.post('/config/save', data={
            'capture.fs': '2000000',
            'capture.fc': '503000000',
            'capture.device_type': 'RspDuo',
            'capture.device_agcSetPoint': '-50',
            'capture.device_gainReductionA': '40',
            'capture.device_gainReductionB': '40',
            'capture.device_lnaState': '0',  # Invalid: < 1
            'capture.device_dabNotch': 'on',
            'capture.device_rfNotch': 'on',
            'capture.device_bandwidthNumber': '0'
        })

        assert response.status_code == 200
        assert b'is-invalid' in response.data
        assert b'greater than or equal to 1' in response.data

    def test_save_invalid_agc_set_point(self, app_client):
        """Positive AGC set point should show validation error."""
        response = app_client.post('/config/save', data={
            'capture.fs': '2000000',
            'capture.fc': '503000000',
            'capture.device_type': 'RspDuo',
            'capture.device_agcSetPoint': '10',  # Invalid: > 0
            'capture.device_gainReductionA': '40',
            'capture.device_gainReductionB': '40',
            'capture.device_lnaState': '4',
            'capture.device_dabNotch': 'on',
            'capture.device_rfNotch': 'on',
            'capture.device_bandwidthNumber': '0'
        })

        assert response.status_code == 200
        assert b'is-invalid' in response.data

    def test_save_preserves_other_sections(self, app_client, user_config_file):
        """Saving capture should preserve other config sections."""
        # Add another section to the config
        with open(user_config_file) as f:
            config = yaml.safe_load(f)
        config['other_section'] = {'foo': 'bar'}
        with open(user_config_file, 'w') as f:
            yaml.dump(config, f)

        # Save capture config
        response = app_client.post('/config/save', data={
            'capture.fs': '500000',
            'capture.fc': '503000000',
            'capture.device_type': 'RspDuo',
            'capture.device_agcSetPoint': '-50',
            'capture.device_gainReductionA': '40',
            'capture.device_gainReductionB': '40',
            'capture.device_lnaState': '4',
            'capture.device_dabNotch': 'on',
            'capture.device_rfNotch': 'on',
            'capture.device_bandwidthNumber': '0'
        }, follow_redirects=False)

        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        # Other section should still exist
        assert saved.get('other_section') == {'foo': 'bar'}
        # Capture should be updated
        assert saved['capture']['fs'] == 500000


class TestLocationSave:
    """Test saving location config.

    Note: The form uses flat field names like 'location.rx_latitude' not nested
    'location.rx.latitude' because we use flat Pydantic schemas for validation.
    """

    def test_save_valid_location(self, app_client, user_config_file):
        """Valid location should save."""
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '40.7128',
            'location.rx_longitude': '-74.0060',
            'location.rx_altitude': '10',
            'location.tx_latitude': '40.0',
            'location.tx_longitude': '-74.0',
            'location.tx_altitude': '100',
            'location.tx_name': 'Transmitter',
        }, follow_redirects=False)
        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        assert saved['location']['rx']['latitude'] == 40.7128
        # Not posted: the server names the receiver after the node, and this
        # node is unnamed. See docs/features/config-editor.md#receiver-name
        assert saved['location']['rx']['name'] == 'ret7a000001'

    def test_save_invalid_latitude(self, app_client):
        """An out-of-range latitude marks its own box and says why.

        Asserting only the banner is what let this go unnoticed: the location
        block never consulted config_errors, so the page came back telling the
        owner to fix the highlighted fields with nothing highlighted anywhere.
        """
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '100',  # Invalid > 90
            'location.rx_longitude': '-74.0',
            'location.rx_altitude': '10',
            'location.rx_name': 'Test',
            'location.tx_latitude': '40.0',
            'location.tx_longitude': '-74.0',
            'location.tx_altitude': '100',
            'location.tx_name': 'Transmitter',
        })
        assert response.status_code == 200
        assert b'Please fix the highlighted fields below' in response.data
        assert b'name="location.rx_latitude" class="ds-input mono is-invalid"' in response.data
        assert b'less than or equal to 90' in response.data
        # Only the offending box, not a blanket highlight over the section.
        assert b'name="location.rx_longitude" class="ds-input mono is-invalid"' not in response.data

    def test_save_invalid_longitude(self, app_client):
        """An out-of-range longitude marks its own box and says why."""
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '40.0',
            'location.rx_longitude': '200',  # Invalid > 180
            'location.rx_altitude': '10',
            'location.rx_name': 'Test',
            'location.tx_latitude': '40.0',
            'location.tx_longitude': '-74.0',
            'location.tx_altitude': '100',
            'location.tx_name': 'Transmitter',
        })
        assert response.status_code == 200
        assert b'Please fix the highlighted fields below' in response.data
        assert b'name="location.rx_longitude" class="ds-input mono is-invalid"' in response.data
        assert b'less than or equal to 180' in response.data
        assert b'name="location.rx_latitude" class="ds-input mono is-invalid"' not in response.data

    def test_save_overlong_transmitter_name(self, app_client):
        """An over-length transmitter name marks its own box.

        maxlength on the input constrains typing, not the programmatic
        assignment the Tower preset picker makes, and the form is novalidate,
        so this arrives without the owner having typed anything wrong.
        """
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '40.0',
            'location.rx_longitude': '-74.0',
            'location.rx_altitude': '10',
            'location.rx_name': 'Test',
            'location.tx_latitude': '40.0',
            'location.tx_longitude': '-74.0',
            'location.tx_altitude': '100',
            'location.tx_name': 'A' * 33,
        })
        assert response.status_code == 200
        assert b'Please fix the highlighted fields below' in response.data
        assert b'name="location.tx_name" class="ds-input is-invalid"' in response.data
        assert b'at most 32 characters' in response.data

    def test_save_invalid_transmitter_coordinates_are_highlighted(self, app_client):
        """The transmitter half of the section is wired up too."""
        response = app_client.post('/config/save', data={
            'location.rx_latitude': '40.0',
            'location.rx_longitude': '-74.0',
            'location.rx_altitude': '10',
            'location.rx_name': 'Test',
            'location.tx_latitude': '442.2',
            'location.tx_longitude': '-74.0',
            'location.tx_altitude': '100',
            'location.tx_name': 'Transmitter',
        })
        assert response.status_code == 200
        assert b'name="location.tx_latitude" class="ds-input mono is-invalid"' in response.data
        assert b'less than or equal to 90' in response.data


class TestTar1090Save:
    """Test saving tar1090 config with adsb_source join.

    Note: With layered config, only values that differ from merged config
    are saved to user.yml. So if adsblol_fallback=True is already in merged,
    it won't be in user.yml after save.
    """

    def test_adsb_source_joined_on_save(self, app_client, user_config_file):
        """3 adsb_source fields should be joined to comma-separated string."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '10.0.0.1',
            'tar1090.adsb_source_port': '30006',
            'tar1090.adsb_source_protocol': 'raw_in',
            'tar1090.adsblol_fallback': 'on',
            'tar1090.adsblol_radius': '50',
        }, follow_redirects=False)

        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        # adsb_source changed so should be saved
        assert saved['tar1090']['adsb_source'] == '10.0.0.1,30006,raw_in'
        # adsblol_radius changed (was 40, now 50) so should be saved
        assert saved['tar1090']['adsblol_radius'] == 50
        # adsblol_fallback=True is same as merged config, might not be saved
        # (only values that differ are saved)

    def test_blank_adsb_source_saved_as_explicit_blank(self, app_client, user_config_file):
        """Clearing all three boxes must save, and must stay cleared."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '',
            'tar1090.adsb_source_port': '',
            'tar1090.adsb_source_protocol': '',
            'tar1090.adsblol_fallback': 'on',
            'tar1090.adsblol_radius': '50',
        }, follow_redirects=False)

        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        # Written as "" rather than left out: default.yml ships a source of its
        # own, so an omitted key would merge that default straight back in.
        assert saved['tar1090']['adsb_source'] == ''

    def test_complete_adsb_source_saves_with_fallback_off(self, app_client, user_config_file):
        """adsb.lol only excuses an empty source; a full one never needed it."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '10.0.0.1',
            'tar1090.adsb_source_port': '30006',
            'tar1090.adsb_source_protocol': 'raw_in',
            # adsblol_fallback unchecked, so the browser does not post it
            'tar1090.adsblol_radius': '50',
        }, follow_redirects=False)

        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        assert saved['tar1090']['adsb_source'] == '10.0.0.1,30006,raw_in'
        assert saved['tar1090']['adsblol_fallback'] is False

    def test_blank_adsb_source_rejected_without_fallback(self, app_client):
        """With adsb.lol off too, an empty source leaves the node no ADS-B at all."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '',
            'tar1090.adsb_source_port': '',
            'tar1090.adsb_source_protocol': '',
            # adsblol_fallback unchecked, so the browser does not post it
            'tar1090.adsblol_radius': '50',
        })

        assert response.status_code == 200
        assert b'an ADS-B source is required unless adsb.lol fallback' in response.data

    def test_partial_adsb_source_rejected(self, app_client):
        """A host with no port or protocol would join into a broken "host,,"."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '10.0.0.1',
            'tar1090.adsb_source_port': '',
            'tar1090.adsb_source_protocol': '',
            'tar1090.adsblol_fallback': 'on',
            'tar1090.adsblol_radius': '50',
        })

        assert response.status_code == 200
        assert b'Please fix the highlighted fields below' in response.data
        # The complaint has to reach the empty boxes. A banner with nothing
        # highlighted is what made the original bug so hard to place.
        assert b'required when an ADS-B source is set' in response.data

    def test_invalid_port(self, app_client):
        """Port > 65535 should show error banner."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '10.0.0.1',
            'tar1090.adsb_source_port': '70000',  # Invalid
            'tar1090.adsb_source_protocol': 'raw_in',
            'tar1090.adsblol_fallback': 'on',
            'tar1090.adsblol_radius': '50',
        })
        assert response.status_code == 200
        assert b'Please fix the highlighted fields below' in response.data

    def test_invalid_radius(self, app_client):
        """Radius > 500 should show error banner."""
        response = app_client.post('/config/save', data={
            'tar1090.adsb_source_host': '10.0.0.1',
            'tar1090.adsb_source_port': '30005',
            'tar1090.adsb_source_protocol': 'raw_in',
            'tar1090.adsblol_fallback': 'on',
            'tar1090.adsblol_radius': '600',  # Invalid > 500
        })
        assert response.status_code == 200
        assert b'Please fix the highlighted fields below' in response.data


class TestTruthSave:
    """Test saving truth.adsb config.

    Note: Truth fields use 'truth.' prefix directly (e.g., 'truth.enabled')
    since AdsbTruthConfig is a flat schema.

    With layered config, only values that differ from merged config are saved.
    """

    def test_save_valid_truth_config(self, app_client, user_config_file):
        """Valid truth config should save changed values."""
        response = app_client.post('/config/save', data={
            'truth.enabled': 'on',
            'truth.tar1090': 'server.example.com',  # Different from merged
            'truth.adsb2dd': 'localhost:49155',     # Same as merged
            'truth.delay_tolerance': '3.0',         # Different from merged (was 2.0)
            'truth.doppler_tolerance': '6.0',       # Different from merged (was 5.0)
        }, follow_redirects=False)

        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        # Changed values should be saved
        assert saved['truth']['adsb']['tar1090'] == 'server.example.com'
        assert saved['truth']['adsb']['delay_tolerance'] == 3.0
        assert saved['truth']['adsb']['doppler_tolerance'] == 6.0
        # enabled=True and adsb2dd are same as merged, might not be saved

    def test_invalid_delay_tolerance(self, app_client):
        """Delay tolerance <= 0 should show error."""
        response = app_client.post('/config/save', data={
            'truth.enabled': 'on',
            'truth.tar1090': 'server.example.com',
            'truth.adsb2dd': 'localhost:49155',
            'truth.delay_tolerance': '0',  # Invalid: must be > 0
            'truth.doppler_tolerance': '5.0',
        })
        assert response.status_code == 200
        assert b'is-invalid' in response.data

    def test_invalid_doppler_tolerance(self, app_client):
        """Doppler tolerance <= 0 should show error."""
        response = app_client.post('/config/save', data={
            'truth.enabled': 'on',
            'truth.tar1090': 'server.example.com',
            'truth.adsb2dd': 'localhost:49155',
            'truth.delay_tolerance': '2.0',
            'truth.doppler_tolerance': '-1',  # Invalid: must be > 0
        })
        assert response.status_code == 200
        assert b'is-invalid' in response.data


class TestRetinaTrackerKeyIsDropped:
    """retina-tracker stopped reading min_snr in v0.5.0, so the page no longer
    offers it. A node that still has the key in user.yml is cleaned up by the
    next save. See docs/features/config-editor.md#no-tracking-section."""

    def test_a_save_drops_a_stale_retina_tracker_block(self, app_client, user_config_file):
        """Nothing writes the key now, and an old one does not survive."""
        with open(user_config_file, 'w') as f:
            yaml.safe_dump({'retina_tracker': {'min_snr': 4.5},
                            'tar1090': {'adsblol_radius': 77}}, f)

        response = app_client.post('/config/save', data={
            'tar1090.adsblol_fallback': 'on',
            'tar1090.adsblol_radius': '55',
        }, follow_redirects=False)
        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f)
        assert 'retina_tracker' not in saved

    def test_a_posted_min_snr_is_ignored_rather_than_stored(self, app_client, user_config_file):
        """The field is gone from the page; a hand-crafted POST must not
        resurrect it."""
        response = app_client.post('/config/save', data={
            'retina_tracker.min_snr': '4.5',
        }, follow_redirects=False)
        assert response.status_code == 302

        with open(user_config_file) as f:
            saved = yaml.safe_load(f) or {}
        assert 'retina_tracker' not in saved


class TestApplyConfigRoute:
    """The /config/apply POST + /config/apply/status GET pair.

    Apply is asynchronous now (see apply_service.py): the POST only starts
    the work and returns, so these cover the route's contract with the
    service. The service's own behaviour — coalescing, phase reporting,
    error capture — is covered in test_apply_service.py.
    """

    def test_apply_not_installed(self, app_client_no_retina):
        """Apply should fail when retina-node not installed."""
        response = app_client_no_retina.post('/config/apply')
        assert response.status_code == 400
        data = json.loads(response.data)
        assert data['success'] is False
        assert 'not installed' in data['error']

    def test_apply_starts_the_service_and_returns_immediately(self, app_client):
        import app as app_module
        with patch.object(app_module, 'apply_service') as svc:
            svc.request.return_value = {'state': 'running', 'phase': 'merging'}
            response = app_client.post('/config/apply')

        assert response.status_code == 202
        data = json.loads(response.data)
        assert data['success'] is True
        assert data['status']['state'] == 'running'
        svc.request.assert_called_once_with()

    def test_repeat_apply_is_delegated_not_duplicated(self, app_client):
        """The route always forwards to the one shared service, which is what
        makes a second click coalesce rather than start a second docker
        compose run. The coalescing itself is covered in test_apply_service.py.
        """
        import app as app_module
        with patch.object(app_module, 'apply_service') as svc:
            svc.request.return_value = {'state': 'running', 'queued': True}
            app_client.post('/config/apply')
            response = app_client.post('/config/apply')

        assert svc.request.call_count == 2
        assert json.loads(response.data)['status']['queued'] is True

    def test_apply_status_reports_the_service_status(self, app_client):
        import app as app_module
        with patch.object(app_module, 'apply_service') as svc:
            svc.get_status.return_value = {
                'state': 'running', 'phase': 'settling',
                'phase_label': 'Waiting for the SDR to settle',
                'settle_remaining': 12,
            }
            response = app_client.get('/config/apply/status')

        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['phase'] == 'settling'
        assert data['settle_remaining'] == 12


class TestRfStatusRoute:
    """/config/rf-status feeds the signal peak meter: blah2's peaks, plus its
    overload flags and onset counts while they are fresh. A stale overload
    state means blah2 has stopped, so it must not read as a live overload.
    See docs/features/config-editor.md#overload-indicator."""

    PEAKS = {'peakDbfsA': -2.0, 'peakDbfsB': -23.0, 'timestamp': 1, 'receivedAt': 1}

    def _get(self, app_client, rf, overload):
        import app as app_module
        with patch.object(app_module, 'blah2_client') as client:
            client.get_rf_status.return_value = rf
            client.get_overload_status.return_value = overload
            response = app_client.get('/config/rf-status')
        assert response.status_code == 200
        return json.loads(response.data), client

    def _overload(self, age_ms):
        import time
        return {'overloadA': True, 'overloadB': False, 'timestamp': 1,
                'receivedAt': time.time() * 1000 - age_ms,
                'overloadCountA': 4, 'overloadCountB': 0}

    def test_fresh_overload_state_is_merged_with_the_peaks(self, app_client):
        data, _ = self._get(app_client, dict(self.PEAKS), self._overload(1000))
        assert data['peakDbfsA'] == -2.0
        assert data['overloadA'] is True
        assert data['overloadB'] is False
        assert data['overloadCountA'] == 4
        assert data['overloadCountB'] == 0

    def test_stale_overload_state_is_left_out(self, app_client):
        data, _ = self._get(app_client, dict(self.PEAKS), self._overload(60_000))
        assert data['peakDbfsA'] == -2.0
        assert 'overloadA' not in data
        assert 'overloadCountA' not in data

    def test_overload_state_without_a_receipt_time_is_left_out(self, app_client):
        overload = self._overload(0)
        del overload['receivedAt']
        data, _ = self._get(app_client, dict(self.PEAKS), overload)
        assert 'overloadA' not in data

    def test_older_blah2_without_counts_still_reports_the_flags(self, app_client):
        overload = self._overload(0)
        del overload['overloadCountA'], overload['overloadCountB']
        data, _ = self._get(app_client, dict(self.PEAKS), overload)
        assert data['overloadA'] is True
        assert 'overloadCountA' not in data

    def test_no_peaks_means_no_overload_lookup(self, app_client):
        """With no peak data the meter is in its no-signal path, so a second
        call to a blah2_api that may be down would only add a timeout."""
        data, client = self._get(app_client, None, self._overload(0))
        assert data == {}
        client.get_overload_status.assert_not_called()


class TestNavigationLockedToConfigDuringCalibration:
    """A run is only visible in one place — the modal on /config — while it
    owns the SDR for up to 15 minutes and blocks every config change.
    Navigating away stranded it: nothing else in the GUI showed it was
    happening, and the Cancel button existed only on that page. So while one
    is running, GET navigation is held on /config."""

    def _calibrating(self, app_module, running=True):
        return patch.object(app_module.calibrator, 'is_running', return_value=running)

    def test_home_redirects_to_config(self, app_client):
        import app as app_module
        with self._calibrating(app_module):
            response = app_client.get('/')
        assert response.status_code == 302
        assert response.headers['Location'].endswith('/config')

    def test_config_page_itself_is_reachable(self, app_client):
        import app as app_module
        with self._calibrating(app_module):
            response = app_client.get('/config')
        assert response.status_code == 200

    def test_the_modals_own_endpoints_keep_working(self, app_client):
        """Redirecting these would break the very window doing the watching
        and cancelling."""
        import app as app_module
        with self._calibrating(app_module):
            for path in ('/calibrate/status', '/config/apply/status'):
                assert app_client.get(path).status_code == 200, path

    def test_static_assets_are_not_redirected(self, app_client):
        import app as app_module
        with self._calibrating(app_module):
            response = app_client.get('/static/common.css')
        assert response.status_code != 302

    def test_nothing_is_locked_when_no_run_is_going(self, app_client):
        import app as app_module
        with self._calibrating(app_module, running=False):
            assert app_client.get('/').status_code == 200

    def test_posts_are_left_to_their_own_guards(self, app_client):
        """A 409 with a reason is more use to a caller than a redirect to
        HTML, and those guards already exist."""
        import app as app_module
        with self._calibrating(app_module):
            response = app_client.post('/api/mode', data=json.dumps({'mode': 'spectrum'}),
                                       content_type='application/json')
        assert response.status_code == 409

    def test_the_wizard_is_not_locked_and_cannot_loop(self, app_client):
        """/config redirects into the wizard while it is in progress, so
        locking navigation to /config during the wizard would bounce the
        browser between the two forever."""
        import app as app_module
        with self._calibrating(app_module), \
             patch.object(app_module.device_state, 'is_setup_wizard_in_progress',
                          return_value=True):
            response = app_client.get('/set-up')
        assert response.status_code != 302

    def test_a_stale_lock_file_does_not_lock_the_whole_gui(self, app_client):
        """The lock outlives a crashed GUI by design. Keying navigation off
        it would strand the user with no reachable way to clear it, so only
        the in-memory signal is used here."""
        import app as app_module
        with patch.object(app_module.calibrator, 'is_running', return_value=False), \
             patch.object(app_module.device_state, 'is_calibration_locked',
                          return_value=(True, {})):
            assert app_client.get('/').status_code == 200


class TestWizardRedirectDoesNotStrandTheWizard:
    """The wizard guard on the config blueprint is a page guard, but
    @bp.before_request applies it to every route in that blueprint —
    including /config/apply/status, which the wizard's own tower step polls.

    Observed on a real node: the tower step saved the tower correctly and
    the queued apply finished in 0.74s, but every poll was answered with a
    302 to /set-up. fetch() follows redirects, so the browser got the setup
    page as a 200 of text/html, .json() rejected, and the step's catch-all
    re-polled forever — leaving "Saving configuration..." on screen for 53
    minutes with the skip button hidden.

    Same rule the calibration guard already follows above: never redirect the
    status endpoint the watching window depends on.
    """

    @staticmethod
    def _in_wizard(client):
        client.post('/set-up/save-step', json={'step': 'towers'})

    def test_the_wizards_own_poll_endpoint_keeps_working(self, app_client):
        self._in_wizard(app_client)
        response = app_client.get('/config/apply/status')
        assert response.status_code == 200
        assert response.headers['Content-Type'].startswith('application/json')
        json.loads(response.data)  # must parse — this is what fetch().json() does

    def test_the_config_page_is_still_blocked(self, app_client):
        """The exemption is one exact path, not a /config prefix. Widening it
        would quietly disable the guard this class is built around."""
        self._in_wizard(app_client)
        response = app_client.get('/config')
        assert response.status_code == 302
        assert response.headers['Location'].endswith('/set-up')

    def test_mutating_config_routes_are_still_blocked(self, app_client):
        self._in_wizard(app_client)
        for path in ('/config/save', '/config/apply'):
            response = app_client.post(path, data={})
            assert response.status_code == 302, path

    def test_the_tower_step_can_read_its_own_progress(self, app_client):
        """End to end: save a tower mid-wizard, then poll as setup.js does.

        Deliberately asserts the poll stays readable rather than that the
        apply reaches a terminal state — the work is a real docker restart
        that a unit test cannot drive to completion. Readability is the whole
        bug: before the fix every one of these polls raised JSONDecodeError
        on the setup page's HTML, and the step had no state to act on.
        """
        self._in_wizard(app_client)
        saved = app_client.post('/towers/select', json={
            'rx_latitude': 42.2371916, 'rx_longitude': -72.6835149,
            'rx_altitude': 16, 'tx_latitude': 42.241528,
            'tx_longitude': -72.648361, 'tx_altitude': 619.2,
            'tx_callsign': 'KTST-TV', 'frequency_mhz': 213.0,
        })
        assert saved.status_code == 202

        for _ in range(5):
            response = app_client.get('/config/apply/status')
            assert response.status_code == 200
            status = json.loads(response.data)  # raised JSONDecodeError before
            assert status['state'] in ('queued', 'running', 'done', 'failed'), status
            if status['state'] != 'running':
                break


class TestConfigChangesDuringCalibration:
    """A config apply restarts the whole stack, which pulls the SDR out from
    under an Auto-Calibrate run.

    Demonstrated on a live node before this guard existed: clicking Apply
    Changes mid-run recreated all seven containers, after which every retune
    failed and the run carried on to report an ordinary-looking "no confirmed
    track" — a plausible negative result from a search that had stopped
    happening. /api/mode and /mender/install each grew their own calibration
    check; /config/apply and /towers/select, added later, did not.

    The check now lives in ApplyService.request(), the one place every
    config-driven restart funnels through, so a future route cannot reopen
    the same hole by forgetting it.
    """

    def _calibrating(self, app_module):
        return patch.object(app_module.calibrator, 'is_running', return_value=True)

    def test_config_apply_refused(self, app_client):
        import app as app_module
        with self._calibrating(app_module):
            response = app_client.post('/config/apply')

        assert response.status_code == 409
        body = json.loads(response.data)
        assert body['success'] is False
        assert 'Auto-calibration is running' in body['error']

    def test_tower_select_refused(self, app_client):
        import app as app_module
        payload = {"rx_latitude": -33.8688, "rx_longitude": 151.2093,
                   "rx_altitude": 45.0, "tx_latitude": -33.82,
                   "tx_longitude": 151.185, "tx_altitude": 100.0,
                   "tx_callsign": "ATN6"}
        with self._calibrating(app_module):
            response = app_client.post('/towers/select', data=json.dumps(payload),
                                       content_type='application/json')

        assert response.status_code == 409
        assert 'Auto-calibration is running' in json.loads(response.data)['error']

    def test_config_save_refused(self, app_client):
        """Refused at the save, not just the apply that follows it —
        otherwise the change lands in user.yml unapplied and is swept into
        the next merge, including /calibrate/apply's own."""
        import app as app_module
        with self._calibrating(app_module):
            response = app_client.post('/config/save', data={'capture.fc': '99000000'})

        assert response.status_code == 200  # re-rendered form, not a redirect
        assert b'Auto-calibration is running' in response.data

    def test_a_stale_lock_file_also_refuses(self, app_client):
        """is_running() is blind to a run left behind by a crashed GUI, so
        the on-disk lock is checked too."""
        import app as app_module
        with patch.object(app_module.calibrator, 'is_running', return_value=False), \
             patch.object(app_module.device_state, 'is_calibration_locked',
                          return_value=(True, {})):
            response = app_client.post('/config/apply')

        assert response.status_code == 409
        assert 'Auto-calibration is running' in json.loads(response.data)['error']

    def test_allowed_again_once_the_run_finishes(self, app_client):
        import app as app_module
        with patch.object(app_module.calibrator, 'is_running', return_value=False), \
             patch.object(app_module.device_state, 'is_calibration_locked',
                          return_value=(False, None)), \
             patch.object(app_module, 'apply_service') as svc:
            svc.request.return_value = {'state': 'running'}
            response = app_client.post('/config/apply')

        assert response.status_code == 202
        svc.request.assert_called_once()

    def test_guard_lives_in_apply_service_not_only_the_routes(self):
        """The point of the fix: a new caller of request() inherits the
        refusal without having to remember it."""
        from apply_service import ApplyService, ConfigChangeRefused

        service = ApplyService('/tmp/nowhere',
                               guard=lambda: (False, 'Auto-calibration is running'))
        with pytest.raises(ConfigChangeRefused) as excinfo:
            service.request()
        assert 'Auto-calibration is running' in excinfo.value.reason


class TestApplyDuringMenderInstall:
    """A Mender install replaces the compose manifests an apply's
    config-merger runs against, and mender-update's own docker commands sit
    outside the restart lock — so an apply can genuinely run concurrently
    with them. It would also report success having skipped the restart
    entirely, since the install sets mode.txt to 'spectrum'."""

    def _installing(self, app_module):
        return patch.object(app_module.device_state, 'is_any_update_in_progress',
                            return_value=(True, 'Installing retina-node-v0.5.0'))

    def test_config_apply_refused(self, app_client):
        import app as app_module
        with self._installing(app_module), \
             patch.object(app_module, 'apply_service') as svc:
            response = app_client.post('/config/apply')

        assert response.status_code == 409
        body = json.loads(response.data)
        assert body['success'] is False
        assert 'Installing retina-node-v0.5.0' in body['error']
        svc.request.assert_not_called()

    def test_tower_select_refused(self, app_client):
        import app as app_module
        payload = {"rx_latitude": -33.8688, "rx_longitude": 151.2093,
                   "rx_altitude": 45.0, "tx_latitude": -33.82,
                   "tx_longitude": 151.185, "tx_altitude": 100.0,
                   "tx_callsign": "ATN6"}
        with self._installing(app_module), \
             patch.object(app_module, 'apply_service') as svc:
            response = app_client.post('/towers/select', data=json.dumps(payload),
                                       content_type='application/json')

        assert response.status_code == 409
        assert 'Installing' in json.loads(response.data)['error']
        svc.request.assert_not_called()

    def test_mode_switch_refused(self, app_client):
        import app as app_module
        with self._installing(app_module), patch('subprocess.run') as mock_run:
            response = app_client.post('/api/mode', data=json.dumps({'mode': 'spectrum'}),
                                       content_type='application/json')

        assert response.status_code == 409
        assert 'Installing' in json.loads(response.data)['error']
        assert mock_run.call_count == 0, "touched docker during an install"

    def test_allowed_again_once_the_install_finishes(self, app_client):
        import app as app_module
        with patch.object(app_module.device_state, 'is_any_update_in_progress',
                          return_value=(False, None)), \
             patch.object(app_module, 'apply_service') as svc:
            svc.request.return_value = {'state': 'running'}
            response = app_client.post('/config/apply')

        assert response.status_code == 202
        svc.request.assert_called_once_with()


class TestSSHKeysRoutes:
    """Test SSH key management routes."""

    def test_add_valid_ssh_key(self, app_client, temp_dir):
        """Valid SSH key should be added."""
        valid_key = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl test@example.com'

        response = app_client.post('/ssh-keys', data={
            'ssh_key': valid_key
        }, follow_redirects=False)

        assert response.status_code == 302

        # Check key was written
        auth_keys_file = os.path.join(temp_dir, 'authorized_keys')
        with open(auth_keys_file) as f:
            content = f.read()
        assert valid_key in content

    def test_add_invalid_ssh_key(self, app_client):
        """Invalid SSH key should redirect back to config."""
        response = app_client.post('/ssh-keys', data={
            'ssh_key': 'not-a-valid-key'
        })
        assert response.status_code == 302

    def test_add_ssh_key_with_shell_chars(self, app_client):
        """SSH key with shell metacharacters should be rejected."""
        malicious_key = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 test; rm -rf /'

        response = app_client.post('/ssh-keys', data={
            'ssh_key': malicious_key
        })
        assert response.status_code == 302

    def test_delete_ssh_key(self, app_client, temp_dir):
        """SSH key should be deletable."""
        # First add a key
        valid_key = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl test@example.com'
        app_client.post('/ssh-keys', data={'ssh_key': valid_key})

        # Then delete it
        response = app_client.post('/ssh-keys/delete', data={
            'ssh_key': valid_key
        }, follow_redirects=False)

        assert response.status_code == 302

        # Check key was removed
        auth_keys_file = os.path.join(temp_dir, 'authorized_keys')
        with open(auth_keys_file) as f:
            content = f.read()
        assert valid_key not in content


class TestParseFlatFormData:
    """Test form data parsing with flat field names."""

    def test_parse_flat_capture_fields(self):
        """Flat capture fields should be parsed correctly."""
        from config_manager import ConfigManager

        capture, location, truth, tar1090 = ConfigManager.parse_flat_form_data({
            'capture.fs': '2000000',
            'capture.fc': '503000000',
            'capture.device_type': 'RspDuo',
            'capture.device_gainReductionA': '40',
            'capture.device_gainReductionB': '35'
        })

        assert capture['fs'] == 2000000
        assert capture['fc'] == 503000000
        assert capture['device_type'] == 'RspDuo'
        assert capture['device_gainReductionA'] == 40
        assert capture['device_gainReductionB'] == 35

    def test_parse_flat_location_fields(self):
        """Flat location fields should be parsed correctly."""
        from config_manager import ConfigManager

        capture, location, truth, tar1090 = ConfigManager.parse_flat_form_data({
            'location.rx_latitude': '37.7749',
            'location.rx_longitude': '-122.4194',
            'location.rx_altitude': '23',
            'location.rx_name': 'Example RX'
        })

        assert location['rx_latitude'] == 37.7749
        assert location['rx_longitude'] == -122.4194
        assert location['rx_altitude'] == 23
        assert location['rx_name'] == 'Example RX'

    def test_parse_integer_conversion(self):
        """String integers should be converted to int."""
        from config_manager import ConfigManager

        capture, _, _, _ = ConfigManager.parse_flat_form_data({
            'capture.fs': '12345'
        })
        assert capture['fs'] == 12345
        assert isinstance(capture['fs'], int)

    def test_parse_float_conversion(self):
        """String floats should be converted to float."""
        from config_manager import ConfigManager

        _, location, _, _ = ConfigManager.parse_flat_form_data({
            'location.rx_latitude': '37.7749'
        })
        assert location['rx_latitude'] == 37.7749
        assert isinstance(location['rx_latitude'], float)

    def test_parse_negative_values(self):
        """Negative values should be parsed correctly."""
        from config_manager import ConfigManager

        capture, location, _, _ = ConfigManager.parse_flat_form_data({
            'capture.device_agcSetPoint': '-50',
            'location.rx_longitude': '-122.4194'
        })
        assert capture['device_agcSetPoint'] == -50
        assert location['rx_longitude'] == -122.4194

    def test_parse_boolean_true(self):
        """Boolean true values should be converted."""
        from config_manager import ConfigManager

        capture, _, _, _ = ConfigManager.parse_flat_form_data({
            'capture.device_dabNotch': 'on'
        })
        assert capture['device_dabNotch'] is True

    def test_parse_empty_string_skipped(self):
        """Empty strings should be skipped."""
        from config_manager import ConfigManager

        capture, _, _, _ = ConfigManager.parse_flat_form_data({
            'capture.fs': '123',
            'capture.fc': ''
        })
        assert 'fs' in capture
        assert 'fc' not in capture

    def test_parse_string_preserved(self):
        """Non-numeric strings should stay as strings."""
        from config_manager import ConfigManager

        capture, _, _, _ = ConfigManager.parse_flat_form_data({
            'capture.device_type': 'RspDuo'
        })
        assert capture['device_type'] == 'RspDuo'
        assert isinstance(capture['device_type'], str)


class TestFlattenCaptureForForm:
    """Test gainReduction migration handling in flatten_capture_for_form."""

    def test_legacy_scalar_gain_reduction(self):
        """A pre-split scalar gainReduction should populate both fields, not crash."""
        from config_manager import ConfigManager

        flat = ConfigManager.flatten_capture_for_form({
            'device': {'gainReduction': 40}
        })
        assert flat['device_gainReductionA'] == 40
        assert flat['device_gainReductionB'] == 40

    def test_list_gain_reduction(self):
        """The new two-element list should map to the two fields independently."""
        from config_manager import ConfigManager

        flat = ConfigManager.flatten_capture_for_form({
            'device': {'gainReduction': [25, 50]}
        })
        assert flat['device_gainReductionA'] == 25
        assert flat['device_gainReductionB'] == 50

    def test_missing_gain_reduction(self):
        """No gainReduction at all should leave both fields None, not crash."""
        from config_manager import ConfigManager

        flat = ConfigManager.flatten_capture_for_form({
            'device': {}
        })
        assert flat['device_gainReductionA'] is None
        assert flat['device_gainReductionB'] is None


class TestSetupRoute:
    """Test the /set-up wizard route."""

    def test_setup_page_loads(self, app_client):
        """Setup page should load successfully."""
        response = app_client.get('/set-up')
        assert response.status_code == 200
        assert b'Setup' in response.data

    def test_setup_page_no_retina(self, app_client_no_retina):
        """Setup page should load even when retina-node not installed."""
        response = app_client_no_retina.get('/set-up')
        assert response.status_code == 200


class TestSystemStepWhileYouWait:
    """The duration and checklist shown on the OWL-OS update step.

    Both belong to a wait that is actually going to happen. A node that needs
    no update clicks straight past this step, so telling it to set aside half
    an hour and go check its antenna cabling would be false.
    """

    @staticmethod
    def _system_panel(app_client):
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="system"')
        return html[start:html.index('data-step="radar"')]

    @staticmethod
    def _setup_js():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            return f.read()

    def test_block_is_on_the_system_step(self, app_client):
        """And on that step alone, since setup.js reaches for it by id."""
        panel = self._system_panel(app_client)
        assert 'id="systemUpdateWait"' in panel

    def test_hidden_until_an_update_is_known_to_be_needed(self, app_client):
        """The step opens on "Checking for updates…", where nothing is known
        yet. Shipping this visible would promise a 30-minute wait to every
        node, including the ones that need nothing."""
        panel = self._system_panel(app_client)
        start = panel.index('id="systemUpdateWait"')
        assert 'display:none' in panel[start:start + 120]

    def test_states_the_duration(self, app_client):
        panel = self._system_panel(app_client)
        assert '30 minutes' in panel

    def test_carries_the_full_checklist(self, app_client):
        """Four items, and the reference/surveillance inputs are not
        interchangeable, so the input numbers are part of the copy."""
        panel = self._system_panel(app_client)
        assert 'While You Wait' in panel
        assert 'Reconfirm:' in panel
        assert 'Reference antenna is connected to input 1' in panel
        assert 'Surveillance antenna is connected to input 2' in panel
        assert 'antenna cables are &lt;70ft' in panel
        assert 'properly grounded in case of lightning strike' in panel
        assert 'AHJ requirements' in panel

    def test_less_than_sign_is_escaped(self, app_client):
        """`<70ft` unescaped opens a tag and eats the rest of the line."""
        panel = self._system_panel(app_client)
        assert '<70ft' not in panel
        assert '&lt;70ft' in panel

    def test_revealed_on_both_update_paths(self, app_client):
        """An update already downloading (showStage) and one still being
        prepared server-side (showPreparing) are both real waits."""
        js = self._setup_js()
        stage = js[js.index('function showStage('):js.index('function showPreparing(')]
        assert 'showUpdateWait(true);' in stage
        prep = js[js.index('function showPreparing('):js.index('function clearStuckTimer(')]
        assert 'showUpdateWait(true);' in prep

    def test_taken_away_when_the_node_needs_nothing(self, app_client):
        """Reached both by a node that was already current and by one that
        has just finished updating and rebooted back in. Neither is waiting
        for anything, so neither should still be reading the checklist."""
        js = self._setup_js()
        start = js.index("status.innerHTML = 'System is up to date")
        assert 'showUpdateWait(false);' in js[start - 200:start]


class TestPackagesStepWhileYouWait:
    """The same checklist on the RETINA package install step."""

    @staticmethod
    def _radar_panel(app_client):
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="radar"')
        return html[start:html.index('data-step="location"')]

    @staticmethod
    def _setup_js():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            return f.read()

    def test_block_is_on_the_packages_step(self, app_client):
        panel = self._radar_panel(app_client)
        assert 'id="radarInstallWait"' in panel

    def test_hidden_until_an_install_is_known_to_be_needed(self, app_client):
        """A node already on the latest version clicks straight past."""
        panel = self._radar_panel(app_client)
        start = panel.index('id="radarInstallWait"')
        assert 'display:none' in panel[start:start + 120]

    def test_carries_the_same_checklist(self, app_client):
        panel = self._radar_panel(app_client)
        assert 'While You Wait' in panel
        assert 'Reference antenna is connected to input 1' in panel
        assert 'Surveillance antenna is connected to input 2' in panel
        assert 'antenna cables are &lt;70ft' in panel
        assert 'AHJ requirements' in panel

    def test_does_not_add_a_second_duration(self, app_client):
        """The package card already says "~600 MB \u00b7 5\u201310 minutes".
        A second figure below it is what later disagrees with the first, and
        the OS step's 30 minutes is not this step's wait at all."""
        panel = self._radar_panel(app_client)
        assert '30 minutes' not in panel
        assert 'usually takes' not in panel

    def test_revealed_when_an_install_is_required_or_running(self, app_client):
        """Both ways in: a fresh page that finds a newer version, and a reload
        landing on an install already running in the background."""
        js = self._setup_js()
        hook = js[js.index('enterHooks.radar = function()'):
                  js.index('leaveHooks.location = function()')]
        assert hook.count('showRadarWait(true);') == 2

    def test_taken_away_when_packages_are_current(self, app_client):
        js = self._setup_js()
        start = js.index("status.innerHTML = 'Packages are up to date")
        assert 'showRadarWait(false);' in js[start - 200:start]


class TestWhileYouWaitIsSharedByBothSteps:
    """Two steps show this checklist. It has one source.

    Held twice, a reworded bullet gets fixed on the step someone happened to
    be looking at and left stale on the other, and nothing would fail.
    """

    def test_checklist_lives_in_exactly_one_template(self):
        setup_dir = os.path.join(os.path.dirname(__file__), '..',
                                 'templates', 'setup')
        holders = []
        for name in sorted(os.listdir(setup_dir)):
            if not name.endswith('.html'):
                continue
            with open(os.path.join(setup_dir, name)) as f:
                if 'Reference antenna is connected to input 1' in f.read():
                    holders.append(name)
        assert holders == ['_while_you_wait.html'], holders

    def test_both_steps_render_it(self, app_client):
        """One source, but it must actually reach both pages."""
        html = app_client.get('/set-up').data.decode()
        assert html.count('Reference antenna is connected to input 1') == 2
        assert html.count('id="systemUpdateWait"') == 1
        assert html.count('id="radarInstallWait"') == 1


class TestMenderCheckOs:
    """Test the /mender/check-os endpoint."""

    @patch('mender.get_latest_owl_os_from_github')
    @patch('app.mender')
    def test_check_os_idle(self, mock_mender, mock_github, app_client):
        """Should return version info when idle."""
        mock_mender.get_versions.return_value = ('v0.1.0', 'v0.3.5')
        mock_github.return_value = ('os-v0.2.0', None)

        response = app_client.get('/mender/check-os')
        data = json.loads(response.data)
        assert data['installing'] is False
        assert data['current_version'] == 'v0.1.0'
        assert data['latest_version'] == 'os-v0.2.0'
        assert data['update_available'] is True

    @patch('mender.get_latest_owl_os_from_github')
    @patch('app.mender')
    def test_check_os_up_to_date(self, mock_mender, mock_github, app_client):
        """Should show no update when versions match."""
        mock_mender.get_versions.return_value = ('os-v0.2.0', 'v0.3.5')
        mock_github.return_value = ('os-v0.2.0', None)

        response = app_client.get('/mender/check-os')
        data = json.loads(response.data)
        assert data['installing'] is False
        assert data['update_available'] is False

    @patch('mender.get_latest_owl_os_from_github')
    @patch('app.mender')
    def test_check_os_no_current_version(self, mock_mender, mock_github, app_client):
        """Should show update available when no current version."""
        mock_mender.get_versions.return_value = (None, None)
        mock_github.return_value = ('os-v0.2.0', None)

        response = app_client.get('/mender/check-os')
        data = json.loads(response.data)
        assert data['update_available'] is True

    @patch('mender.get_latest_owl_os_from_github')
    @patch('app.mender')
    def test_check_os_github_error(self, mock_mender, mock_github, app_client):
        """Should return error when GitHub fails."""
        mock_mender.get_versions.return_value = ('v0.1.0', None)
        mock_github.return_value = (None, 'GitHub API error: 403')

        response = app_client.get('/mender/check-os')
        data = json.loads(response.data)
        assert 'error' in data

    @patch('app.device_state')
    @patch('app.mender')
    def test_check_os_installing_stage_from_lock(self, mock_mender, mock_ds, app_client):
        """Stage should be read from the install lock when no mender-update status exists."""
        mock_mender.get_versions.return_value = ('v0.1.0', None)
        mock_ds.is_any_update_in_progress.return_value = (True, 'Installing owl-os-pi5-v0.2.0')
        mock_ds.is_install_locked.return_value = (True, {
            'version': 'owl-os-pi5-v0.2.0',
            'started_at': '2026-01-01T00:00:00',
            'stage': 'rebooting',
        })
        mock_ds._get_mender_update_status.return_value = None

        response = app_client.get('/mender/check-os')
        data = json.loads(response.data)
        assert data['installing'] is True
        assert data['stage'] == 'rebooting'
        assert data['version'] == 'owl-os-pi5-v0.2.0'

    @patch('app.device_state')
    @patch('app.mender')
    def test_check_os_installing_stage_defaults_to_downloading(self, mock_mender, mock_ds, app_client):
        """Stage should default to 'downloading' when lock has no stage field yet."""
        mock_mender.get_versions.return_value = ('v0.1.0', None)
        mock_ds.is_any_update_in_progress.return_value = (True, 'Installing owl-os-pi5-v0.2.0')
        mock_ds.is_install_locked.return_value = (True, {
            'version': 'owl-os-pi5-v0.2.0',
            'started_at': '2026-01-01T00:00:00',
        })
        mock_ds._get_mender_update_status.return_value = None

        response = app_client.get('/mender/check-os')
        data = json.loads(response.data)
        assert data['installing'] is True
        assert data['stage'] == 'downloading'


class TestSetupWizardStepRoutes:
    """Test /set-up/save-step and /set-up/complete endpoints."""

    def test_save_step(self, app_client):
        """Should save wizard step."""
        response = app_client.post('/set-up/save-step',
                                   data=json.dumps({"step": "system"}),
                                   content_type='application/json')
        data = json.loads(response.data)
        assert data['success'] is True

    def test_save_step_missing_field(self, app_client):
        """Should fail without step field."""
        response = app_client.post('/set-up/save-step',
                                   data=json.dumps({}),
                                   content_type='application/json')
        assert response.status_code == 400

    def test_complete_wizard(self, app_client):
        """Should clear wizard state."""
        response = app_client.post('/set-up/complete')
        data = json.loads(response.data)
        assert data['success'] is True


class TestTelemetryConsentRoute:
    """Test POST /set-up/consent.

    Until this writes, no node in the fleet can register with
    retina-telemetry — it refuses without all three records and will never
    synthesise one.
    """

    def test_consent_writes_the_records(self, app_client):
        import app as app_module
        assert app_module.device_state.get_telemetry_consent() is None

        response = app_client.post('/set-up/consent',
                                   data=json.dumps({}),
                                   content_type='application/json')

        assert json.loads(response.data)['success'] is True
        consent = app_module.device_state.get_telemetry_consent()
        assert set(consent) == {"licence", "remote_management", "publication"}
        assert consent['publication']['choice'] == 'public'

    def test_consent_is_independent_of_wizard_completion(self, app_client):
        """The re-consent path for the deployed fleet: a node that has already
        finished setup re-runs /set-up, ticks, continues, and abandons. Nothing
        about completing the wizard may be required for the record to land."""
        import app as app_module
        app_module.device_state.mark_setup_wizard_completed()

        app_client.post('/set-up/consent', data=json.dumps({}),
                        content_type='application/json')

        assert app_module.device_state.get_telemetry_consent() is not None


def test_a_desktop_node_refuses_the_host_only_routes(app_client, tmp_path, monkeypatch):
    """Each refuses before it writes or shells out, and the two main pages ask
    the host nothing. See docs/features/desktop-mode.md#hidden-features."""
    import app as app_module
    import remote_access
    refused = {'SDRconnect': ['GET /api/sdrconnect/ready'], 'Node naming': ['POST /node-name', 'POST /node-name/apply'],
               'Wi-Fi setup': ['GET /network/status', 'GET /network/wifi/scan', 'POST /network/wifi/connect',
                               'GET /network/wifi/connect/status'], 'The fleet view': ['GET /summary', 'GET /api/fleet/peers'],
               'SSH keys': ['POST /ssh-keys', 'POST /ssh-keys/delete'], 'Remote access': [
                   'POST /remote-access/password', 'POST /remote-access/generate', 'POST /remote-access/shell',
                   'POST /remote-access/toggle'], 'Claiming by email': ['POST /set-up/claim']}
    # A tunnel token on disk, so a Pi's config page would ask systemd about cloudflared.
    token = tmp_path / 'tunnel-token'
    token.write_text('0123456789abcdef' * 4)
    monkeypatch.setattr(remote_access.tunnel_status, '__defaults__', (str(token), 'cloudflared.service'))
    monkeypatch.setenv('RETINA_PLATFORM', 'desktop')
    with patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='')) as run:
        for feature, routes in refused.items():
            for route in routes:
                method, path = route.split()
                response = app_client.open(path, method=method)
                assert (response.status_code, response.get_json()) == (
                    404, {'error': f'{feature} is not available on a desktop node'}), route
        response = app_client.post('/api/mode', json={'mode': 'sdrconnect'})
        assert (response.status_code, response.get_json()) == (409, {'error': 'SDRconnect is not available on a desktop node'})
        assert run.call_args_list == []
        assert [app_client.get(path).status_code for path in ('/', '/config')] == [200, 200]
        with app_module.app.test_request_context('/'):
            assert app_module.inject_globals()['fleet_nodes'] == []
    host_tools = {'systemctl', 'nmcli', 'avahi-browse', 'owl-mdns-identity', 'pkill', 'cloudflared'}
    assert [c.args[0] for c in run.call_args_list if os.path.basename(c.args[0][0]) in host_tools] == []


def test_a_desktop_node_offers_setup_until_the_wizard_completes(app_client, monkeypatch):
    """The stack is installed before the GUI runs, so its version says nothing about setup.
    See docs/features/desktop-mode.md#setup-wizard."""
    import app as app_module
    monkeypatch.setenv('RETINA_PLATFORM', 'desktop')
    monkeypatch.setattr(app_module.device_state, 'is_setup_wizard_in_progress', lambda: False)
    monkeypatch.setattr('mender.installed_stack_version', lambda: '1.2.3')
    os.remove(app_module.device_state.setup_wizard_completed_flag)  # backfilled at start from the fixture's config
    page = app_client.get('/').data
    assert b'href="/set-up"' in page and b'Welcome to RETINA Node' in page
    app_module.device_state.mark_setup_wizard_completed()
    assert b'href="/set-up"' not in app_client.get('/').data


def test_a_desktop_node_starts_without_touching_the_host(app_client, temp_dir, tmp_path, monkeypatch):
    """No systemctl, pkill or support access marker at boot: their host services
    are not there. The stack repair still runs, through compose."""
    import app as app_module
    import services
    os.remove(os.path.join(temp_dir, 'remote-access-enabled'))  # written by the fixture's start, as a Pi
    open(os.path.join(temp_dir, 'cloud-services-disabled'), 'w').close()  # a Pi then stops the Mender units
    (tmp_path / 'desktop.env').write_text('DATA_DIR=/srv/retina-node\n')
    monkeypatch.setenv('RETINA_PLATFORM', 'desktop')
    monkeypatch.setenv('RETINA_DESKTOP_ENV', str(tmp_path / 'desktop.env'))
    with patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='', stderr='')) as run:
        importlib.reload(services)
        importlib.reload(app_module)
    argvs = [c.args[0] for c in run.call_args_list]
    assert [argv for argv in argvs if argv[0] in ('systemctl', 'pkill')] == []
    assert ['docker', 'compose', '-p', 'retina-node', 'stop', 'retina-spectrum'] in argvs
    assert not os.path.exists(os.path.join(temp_dir, 'remote-access-enabled'))


def test_a_desktop_node_without_an_id_speaks_only_of_linking(app_client_no_node_id, monkeypatch):
    monkeypatch.setenv('RETINA_PLATFORM', 'desktop')
    for path in ('/', '/config', '/set-up'):
        page = app_client_no_node_id.get(path).data.decode()
        shown = re.sub(r'<!--.*?-->|<script.*?</script>', '', page, flags=re.S).lower()
        for words in ('mender', 'remote management', 'cloud services', 'node claim', 'automatic updates', 'ask for your email', '>unknown'):
            assert words not in shown, (path, words)
        assert 'not linked yet' in shown, path
