"""Tests for tower finder proxy routes and tower selection."""
import json
import os
import re
import sys
from unittest.mock import MagicMock, patch

import yaml

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))


SAMPLE_TOWER_RESPONSE = {
    "towers": [
        {
            "rank": 1,
            "callsign": "ATN6",
            "name": "ABC Tower Gore Hill",
            "state": "NSW",
            "frequency_mhz": 177.5,
            "band": "VHF",
            "latitude": -33.820079,
            "longitude": 151.185,
            "distance_km": 5.9,
            "bearing_deg": 337.5,
            "bearing_cardinal": "NNW",
            "received_power_dbm": -7.7,
            "eirp_dbm": 79.1,
            "altitude_m": 122.5,
            "antenna_height_m": 77.3,
            "elevation_m": 45.2,
            # The expected-area ranking fields. `distance_class` used to sit
            # here and was removed from the finder's contract; keeping it in
            # this fixture is what let the wizard render "undefined" in the
            # suitability column with a green suite.
            "expected_area_km2": 16872.0,
            "best_azimuth_deg": 210.0,
            "horizon_km": 73.8,
            "frequency_matched": False,
            "shared_callsigns": [],
        }
    ],
    "query": {
        "latitude": -33.8688,
        "longitude": 151.2093,
        "altitude_m": 0,
        "radius_km": 80,
        "source": "au",
        "ranking": "expected_area_mmr",
    },
    "count": 1,
}


class TestTowerSearch:
    """Tests for POST /towers/search proxy route."""

    @patch('routes.towers.http_requests.get')
    def test_search_returns_towers(self, mock_get, app_client):
        """Proxy returns tower data from retina-server API."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = SAMPLE_TOWER_RESPONSE
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        resp = app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['count'] == 1
        assert data['towers'][0]['callsign'] == 'ATN6'

        mock_get.assert_called_once()
        assert '/api/towers' in mock_get.call_args[0][0]

    def test_search_missing_body(self, app_client):
        """Returns 400 when request body is missing."""
        resp = app_client.post('/towers/search', json={})
        assert resp.status_code == 400

    def test_search_missing_lon(self, app_client):
        """Returns 400 when lon missing."""
        resp = app_client.post('/towers/search', json={'lat': -33.8688})
        assert resp.status_code == 400

    @patch('routes.towers.http_requests.get')
    def test_search_timeout(self, mock_get, app_client):
        """Returns 504 on timeout."""
        import requests
        mock_get.side_effect = requests.Timeout()

        resp = app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})
        assert resp.status_code == 504
        data = json.loads(resp.data)
        assert 'timed out' in data['error'].lower()

    @patch('routes.towers.http_requests.get')
    def test_search_upstream_error(self, mock_get, app_client):
        """Returns 502 when retina-server API is unreachable."""
        import requests
        mock_get.side_effect = requests.ConnectionError()

        resp = app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})
        assert resp.status_code == 502

    @patch('routes.towers.http_requests.get')
    def test_search_forwards_body(self, mock_get, app_client):
        """Forwards entire JSON body to retina-server API."""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"towers": [], "count": 0}
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        body = {'lat': 38.9, 'lon': -77.0, 'altitude': 50, 'limit': 10, 'source': 'us', 'radius_km': 100}
        app_client.post('/towers/search', json=body)

        # The plain (no-measurements) search forwards via query params on a GET;
        # the JSON-body form is the measurement-enriched POST branch.
        forwarded = mock_get.call_args[1]['params']
        assert forwarded['lat'] == 38.9
        assert forwarded['lon'] == -77.0
        assert forwarded['altitude'] == 50
        assert forwarded['source'] == 'us'

    @patch('routes.towers.http_requests.get')
    def test_search_caches_results_for_auto_calibrate(self, mock_get, app_client):
        """A successful search with towers populates the device_state cache
        that Auto-Calibrate's alternate-tower lookup prefers."""
        import app as app_module
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = SAMPLE_TOWER_RESPONSE
        mock_get.return_value = mock_resp

        app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        cached = app_module.device_state.get_towers_cache()
        assert cached is not None
        assert cached['lat'] == -33.8688
        assert cached['towers'][0]['callsign'] == 'ATN6'

    @patch('routes.towers.http_requests.get')
    def test_search_does_not_cache_empty_results(self, mock_get, app_client):
        """An empty/no-towers response must not overwrite an existing cache
        with nothing."""
        import app as app_module
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": [], "count": 0}
        mock_get.return_value = mock_resp

        app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        assert app_module.device_state.get_towers_cache() is None

    @patch('routes.towers.http_requests.get')
    def test_search_caches_only_the_best_few(self, mock_get, app_client):
        """The tower-finder can return dozens of results (its own default,
        uncapped by the wizard's search request) — only the best
        MAX_CACHED_TOWERS get cached, keeping /config's Tower picker usable.
        The full, uncapped list still goes back to the wizard's own response."""
        import app as app_module
        many_towers = [
            {"callsign": f"T{i}", "frequency_mhz": 100.0 + i, "latitude": 0, "longitude": 0}
            for i in range(50)
        ]
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": many_towers, "count": 50}
        mock_get.return_value = mock_resp

        resp = app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        assert len(resp.get_json()['towers']) == 50

        cached = app_module.device_state.get_towers_cache()
        assert len(cached['towers']) == 5
        assert [t['callsign'] for t in cached['towers']] == ['T0', 'T1', 'T2', 'T3', 'T4']

    def _search_with(self, mock_get, app_client, areas):
        import app as app_module
        towers = [
            {"callsign": f"T{i}", "frequency_mhz": 500.0 + 6 * i, "latitude": 0, "longitude": 0, "rank": i + 1,
             **({} if area is None else {"expected_area_km2": area})}
            for i, area in enumerate(areas)
        ]
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": towers, "count": len(towers)}
        mock_get.return_value = mock_resp
        resp = app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})
        assert len(resp.get_json()['towers']) == len(towers)
        cached = app_module.device_state.get_towers_cache()
        return [t['callsign'] for t in cached['towers']] if cached else None

    @patch('routes.towers.http_requests.get')
    def test_search_caches_good_towers_ahead_of_higher_ranked_weak_ones(self, mock_get, app_client):
        """Auto-Calibrate tries what is cached. The finder's rank is spread
        across sites, so a tower it ranks first can still be one nothing will
        be detected on."""
        kept = self._search_with(mock_get, app_client, [100, 3000, 1000, 9000, 2500, 2600, 2700, 2800])
        assert kept == ['T1', 'T3', 'T4', 'T5', 'T6']

    @patch('routes.towers.http_requests.get')
    def test_search_fills_up_with_towers_worth_testing_but_nothing_below(self, mock_get, app_client):
        kept = self._search_with(mock_get, app_client, [400, 1999.9, 2000, 0, 500, 499.9])
        assert kept == ['T2', 'T1', 'T4']

    @patch('routes.towers.http_requests.get')
    def test_search_with_nothing_worth_keeping_still_moves_the_saved_position(self, mock_get, app_client):
        """The cache's lat/lon is where /set-up resumes the search after a
        reload. Leaving an older site's file in place sent the reloaded search,
        and the tower save after it, to the old site."""
        import app as app_module
        app_module.device_state.save_towers_cache(1.0, 2.0, [{"callsign": "KTST-TV", "latitude": 1, "longitude": 2}])
        kept = self._search_with(mock_get, app_client, [10, 499, 0])
        assert kept == []
        cached = app_module.device_state.get_towers_cache()
        assert (cached['lat'], cached['lon']) == (-33.8688, 151.2093)

    @patch('routes.towers.http_requests.get')
    def test_search_with_one_unrated_tower_among_rated_ones_does_not_keep_it(self, mock_get, app_client):
        kept = self._search_with(mock_get, app_client, [None, 5000, 700])
        assert kept == ['T1', 'T2']

    @patch('routes.towers.http_requests.get')
    def test_search_trims_an_overlong_name_before_caching(self, mock_get, app_client):
        """Picking a preset assigns straight into location.tx_name, which
        maxlength does not constrain and novalidate does not catch, so an
        over-long finder result would fail the save with no user mistake."""
        import app as app_module
        from config_schema import TX_NAME_MAX_LENGTH
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": [{
            "callsign": "C" * 40,
            "name": "Some Very Long Broadcast Facility Name Indeed",
            "frequency_mhz": 177.5,
            "latitude": -33.82,
            "longitude": 151.185,
        }], "count": 1}
        mock_get.return_value = mock_resp

        app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        cached = app_module.device_state.get_towers_cache()['towers'][0]
        assert cached['callsign'] == 'C' * TX_NAME_MAX_LENGTH
        # Trimmed too: the picker falls back callsign -> name, and a facility
        # name runs long far more readily than a callsign does.
        assert len(cached['name']) == TX_NAME_MAX_LENGTH

    @patch('routes.towers.http_requests.get')
    def test_search_drops_towers_with_unusable_coordinates(self, mock_get, app_client):
        """A tower whose position cannot be a position is no use to the preset
        picker or to Auto-Calibrate's alternate-tower list."""
        import app as app_module
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": [
            {"callsign": "BAD_LAT", "frequency_mhz": 100.0, "latitude": 442.2, "longitude": 151.0},
            {"callsign": "BAD_LON", "frequency_mhz": 101.0, "latitude": -33.8, "longitude": 999.0},
            {"callsign": "NO_POS", "frequency_mhz": 102.0},
            {"callsign": "GOOD", "frequency_mhz": 103.0, "latitude": -33.8, "longitude": 151.0},
        ], "count": 4}
        mock_get.return_value = mock_resp

        resp = app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        # The wizard's own response is untouched; only the cache is screened.
        assert len(resp.get_json()['towers']) == 4

        cached = app_module.device_state.get_towers_cache()
        assert [t['callsign'] for t in cached['towers']] == ['GOOD']

    @patch('routes.towers.http_requests.get')
    def test_search_keeps_the_best_few_after_screening(self, mock_get, app_client):
        """Screening runs before the cap, so a dropped result does not cost a
        slot in the picker."""
        import app as app_module
        towers = [{"callsign": "BAD", "frequency_mhz": 99.0, "latitude": 442.2, "longitude": 0}]
        towers += [{"callsign": f"T{i}", "frequency_mhz": 100.0 + i, "latitude": 0, "longitude": 0}
                   for i in range(10)]
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": towers, "count": len(towers)}
        mock_get.return_value = mock_resp

        app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        cached = app_module.device_state.get_towers_cache()
        assert [t['callsign'] for t in cached['towers']] == ['T0', 'T1', 'T2', 'T3', 'T4']

    @patch('routes.towers.http_requests.get')
    def test_search_does_not_clear_the_cache_when_nothing_survives(self, mock_get, app_client):
        """Same rule as an empty response: a stale cache beats no cache."""
        import app as app_module
        app_module.device_state.save_towers_cache(0, 0, [
            {"callsign": "KEEP", "frequency_mhz": 100.0, "latitude": 0, "longitude": 0},
        ])
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"towers": [
            {"callsign": "BAD", "frequency_mhz": 99.0, "latitude": 442.2, "longitude": 0},
        ], "count": 1}
        mock_get.return_value = mock_resp

        app_client.post('/towers/search', json={'lat': -33.8688, 'lon': 151.2093})

        cached = app_module.device_state.get_towers_cache()
        assert [t['callsign'] for t in cached['towers']] == ['KEEP']


class TestTowerCacheAdd:
    """Tests for POST /towers/cache/add route."""

    def test_add_creates_cache_when_none_exists(self, app_client):
        """Adding a tower manually works even if the wizard was never run."""
        import app as app_module
        assert app_module.device_state.get_towers_cache() is None

        resp = app_client.post('/towers/cache/add', json={
            'callsign': 'Manual FM', 'frequency_mhz': 95.5,
            'latitude': -33.9, 'longitude': 151.2, 'altitude_m': 30,
        })

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['success'] is True
        assert data['towers'] == [{
            'callsign': 'Manual FM', 'name': 'Manual FM', 'frequency_mhz': 95.5,
            'latitude': -33.9, 'longitude': 151.2, 'altitude_m': 30.0, 'source': 'manual',
        }]

    def test_add_appends_to_existing_cache(self, app_client):
        import app as app_module
        app_module.device_state.save_towers_cache(-33.8688, 151.2093, SAMPLE_TOWER_RESPONSE['towers'])

        resp = app_client.post('/towers/cache/add', json={
            'callsign': 'Manual FM', 'frequency_mhz': 95.5, 'latitude': -33.9, 'longitude': 151.2,
        })

        assert resp.status_code == 200
        towers = resp.get_json()['towers']
        assert len(towers) == 2
        assert towers[0]['callsign'] == 'ATN6'
        assert towers[1]['callsign'] == 'Manual FM'

    def test_add_rejects_missing_callsign(self, app_client):
        resp = app_client.post('/towers/cache/add', json={
            'callsign': '', 'frequency_mhz': 95.5, 'latitude': -33.9, 'longitude': 151.2,
        })
        assert resp.status_code == 400
        assert resp.get_json()['success'] is False

    def test_add_rejects_overlong_callsign(self, app_client):
        """32 is retina-telemetry's tx_callsign cap; a longer one would be
        accepted into the cache here and only fail later, when the tower is
        selected and the whole location block stops validating."""
        resp = app_client.post('/towers/cache/add', json={
            'callsign': 'x' * 33, 'frequency_mhz': 95.5, 'latitude': -33.9, 'longitude': 151.2,
        })
        assert resp.status_code == 400
        assert '32 characters' in resp.get_json()['error']

    def test_add_accepts_callsign_at_the_cap(self, app_client):
        resp = app_client.post('/towers/cache/add', json={
            'callsign': 'x' * 32, 'frequency_mhz': 95.5, 'latitude': -33.9, 'longitude': 151.2,
        })
        assert resp.status_code == 200

    def test_add_rejects_out_of_range_latitude(self, app_client):
        resp = app_client.post('/towers/cache/add', json={
            'callsign': 'Bad', 'frequency_mhz': 95.5, 'latitude': 999, 'longitude': 151.2,
        })
        assert resp.status_code == 400
        assert 'Latitude' in resp.get_json()['error']

    def test_add_rejects_non_numeric_frequency(self, app_client):
        resp = app_client.post('/towers/cache/add', json={
            'callsign': 'Bad', 'frequency_mhz': 'not-a-number', 'latitude': -33.9, 'longitude': 151.2,
        })
        assert resp.status_code == 400
        assert resp.get_json()['success'] is False


class TestTowerCacheRemove:
    """Tests for POST /towers/cache/remove route."""

    def test_remove_by_index(self, app_client):
        import app as app_module
        app_module.device_state.save_towers_cache(-33.8688, 151.2093, [
            {'callsign': 'A', 'frequency_mhz': 100.0},
            {'callsign': 'B', 'frequency_mhz': 200.0},
        ])

        resp = app_client.post('/towers/cache/remove', json={'index': 0})

        assert resp.status_code == 200
        towers = resp.get_json()['towers']
        assert len(towers) == 1
        assert towers[0]['callsign'] == 'B'

    def test_remove_out_of_range_index_fails(self, app_client):
        import app as app_module
        app_module.device_state.save_towers_cache(-33.8688, 151.2093, [
            {'callsign': 'A', 'frequency_mhz': 100.0},
        ])

        resp = app_client.post('/towers/cache/remove', json={'index': 5})

        assert resp.status_code == 404
        assert resp.get_json()['success'] is False

    def test_remove_with_no_cache_fails(self, app_client):
        import app as app_module
        assert app_module.device_state.get_towers_cache() is None

        resp = app_client.post('/towers/cache/remove', json={'index': 0})

        assert resp.status_code == 404


class TestTowerSelect:
    """Tests for POST /towers/select route."""

    def test_select_refuses_an_empty_location(self, app_client, config_files):
        """The model now allows an empty location, because a node legitimately
        has none. This endpoint sets one, so it must never clear one."""
        resp = app_client.post(
            '/towers/select',
            data=json.dumps({"tx_callsign": "ATN6"}),
            content_type='application/json',
        )

        assert resp.status_code == 400

    def test_select_refuses_a_partial_location(self, app_client, config_files):
        resp = app_client.post(
            '/towers/select',
            data=json.dumps({"rx_latitude": -33.8688, "tx_callsign": "ATN6"}),
            content_type='application/json',
        )

        assert resp.status_code == 400

    def test_select_saves_location(self, app_client, config_files):
        """Saves RX + TX location to user.yml with node_id and callsign."""
        user_path, _ = config_files
        payload = {
            "rx_latitude": -33.8688,
            "rx_longitude": 151.2093,
            "rx_altitude": 45.0,
            "tx_latitude": -33.820079,
            "tx_longitude": 151.185,
            "tx_altitude": 122.5,
            "tx_callsign": "ATN6",
        }

        resp = app_client.post(
            '/towers/select',
            data=json.dumps(payload),
            content_type='application/json',
        )
        # Queued, not applied inline: the config write is synchronous but the
        # merge+restart goes to the shared queue (see apply_service.py).
        assert resp.status_code == 202
        data = json.loads(resp.data)
        assert data['success'] is True

        # The write must have happened before the response, not been deferred
        # to the queue — anything reading user.yml next has to see it.
        with open(user_path) as f:
            saved = yaml.safe_load(f)
        assert saved['location']['rx']['latitude'] == -33.8688
        assert saved['location']['rx']['name'] == 'ret7a000001'  # unnamed node
        assert saved['location']['tx']['latitude'] == -33.820079
        assert saved['location']['tx']['name'] == 'ATN6'  # callsign

    def test_select_sets_the_band_s_sample_rate_and_notches(self, app_client, config_files):
        """An FM tower gets a 250 kHz capture and the FM notch off, and the
        wizard is told so its filter boxes match.
        See docs/features/towers.md#capture-settings-follow-the-band"""
        user_path, _ = config_files
        resp = app_client.post(
            '/towers/select',
            data=json.dumps({
                "rx_latitude": 40.0, "rx_longitude": -75.0, "rx_altitude": 30.0,
                "tx_latitude": 40.5, "tx_longitude": -75.5, "tx_altitude": 250.0,
                "tx_callsign": "KTST-FM", "frequency_mhz": 98.5,
            }),
            content_type='application/json',
        )
        assert resp.status_code == 202
        assert resp.get_json()["filters"] == {"dab_notch": True, "rf_notch": False}

        with open(user_path) as f:
            capture = yaml.safe_load(f)['capture']
        assert capture['fc'] == 98_500_000
        assert capture['fs'] == 250_000
        assert capture['device']['dabNotch'] is True
        assert capture['device']['rfNotch'] is False

    def test_select_without_a_frequency_leaves_capture_alone(self, app_client, config_files):
        user_path, _ = config_files
        resp = app_client.post(
            '/towers/select',
            data=json.dumps({
                "rx_latitude": 40.0, "rx_longitude": -75.0, "rx_altitude": 30.0,
                "tx_latitude": 40.5, "tx_longitude": -75.5, "tx_altitude": 250.0,
                "tx_callsign": "KTST-TV",
            }),
            content_type='application/json',
        )
        assert resp.status_code == 202
        assert resp.get_json()["filters"] is None
        with open(user_path) as f:
            assert 'capture' not in yaml.safe_load(f)

    def test_select_writes_the_node_s_name_not_its_id(self, app_client, config_files, monkeypatch):
        """The wizard used to write the id unconditionally, so running the
        tower step undid a rename that Apply changes had written.
        See docs/features/config-editor.md#receiver-name."""
        import app as app_module
        monkeypatch.setattr(app_module.node_name, 'get', lambda: 'Sample Rooftop')
        user_path, _ = config_files

        resp = app_client.post(
            '/towers/select',
            data=json.dumps({
                "rx_latitude": 40.0, "rx_longitude": -75.0, "rx_altitude": 30.0,
                "tx_latitude": 40.5, "tx_longitude": -75.5, "tx_altitude": 250.0,
                "tx_callsign": "KTST-TV",
            }),
            content_type='application/json',
        )
        assert resp.status_code == 202

        with open(user_path) as f:
            saved = yaml.safe_load(f)
        assert saved['location']['rx']['name'] == 'Sample Rooftop'

    def test_select_keeps_a_numeric_node_name_a_string(self, app_client, config_files, monkeypatch):
        """A node named "1234" must not reach the config as an int."""
        import app as app_module
        monkeypatch.setattr(app_module.node_name, 'get', lambda: '1234')
        user_path, _ = config_files

        app_client.post(
            '/towers/select',
            data=json.dumps({
                "rx_latitude": 40.0, "rx_longitude": -75.0, "rx_altitude": 30.0,
                "tx_latitude": 40.5, "tx_longitude": -75.5, "tx_altitude": 250.0,
                "tx_callsign": "KTST-TV",
            }),
            content_type='application/json',
        )

        with open(user_path) as f:
            saved = yaml.safe_load(f)
        assert saved['location']['rx']['name'] == '1234'

    def test_select_missing_body(self, app_client):
        """Returns 400 when body is missing."""
        resp = app_client.post('/towers/select', content_type='application/json')
        assert resp.status_code == 400

    def test_select_invalid_latitude(self, app_client):
        """Returns 400 for out-of-range latitude."""
        payload = {
            "rx_latitude": 999,
            "rx_longitude": 151.2093,
            "rx_altitude": 0,
            "tx_latitude": -33.82,
            "tx_longitude": 151.185,
            "tx_altitude": 0,
            "tx_callsign": "TEST",
        }

        resp = app_client.post(
            '/towers/select',
            data=json.dumps(payload),
            content_type='application/json',
        )
        assert resp.status_code == 400
        data = json.loads(resp.data)
        assert data['success'] is False

    def test_select_preserves_other_config(self, app_client, config_files):
        """Preserves non-location fields in user.yml."""
        user_path, _ = config_files
        payload = {
            "rx_latitude": -33.8688,
            "rx_longitude": 151.2093,
            "rx_altitude": 45.0,
            "tx_latitude": -33.82,
            "tx_longitude": 151.185,
            "tx_altitude": 100.0,
            "tx_callsign": "NEW1",
        }

        resp = app_client.post(
            '/towers/select',
            data=json.dumps(payload),
            content_type='application/json',
        )
        assert resp.status_code == 202

        with open(user_path) as f:
            saved = yaml.safe_load(f)
        # network.node_id should be preserved
        assert saved.get('network', {}).get('node_id') == 'ret7a000001'


class TestSetupWizardLocationStep:
    """Tests for the Location step in the setup wizard."""

    def test_setup_page_has_location_step(self, app_client):
        """Setup wizard HTML includes the Location step."""
        resp = app_client.get('/set-up')
        html = resp.data.decode()
        assert 'data-step="location"' in html
        assert 'Find towers' in html

    def test_setup_page_has_all_steps(self, app_client):
        """Setup wizard has all 7 step panels."""
        resp = app_client.get('/set-up')
        html = resp.data.decode()
        assert 'data-step="location"' in html
        assert 'data-step="towers"' in html
        assert 'data-step="calibrate"' in html
        assert 'data-step="complete"' in html

    def test_calibrate_step_sits_between_towers_and_complete(self, app_client):
        """Steps are discovered from DOM order, so the include order in
        setup.html *is* the wizard order — tuning has to come after a tower
        is chosen and before the completion restart."""
        html = app_client.get('/set-up').data.decode()
        assert (html.index('data-step="towers"')
                < html.index('data-step="calibrate"')
                < html.index('data-step="complete"'))

    def test_calibrate_step_does_not_promise_aircraft_before_the_run(self, app_client):
        """The wizard run never waits for a track, so copy shown *before* and
        *during* it must not lead the owner to expect aircraft — a normal
        result would then read as a failure. Scoped to the pre-result half on
        purpose: the post-run explainer does discuss aircraft, to say why none
        were waited for, which is the opposite problem."""
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="calibrate"')
        panel = html[start:html.index('data-step="complete"')]
        before_result = panel[:panel.index('id="calWizResult"')]
        assert 'aircraft' not in before_result.lower()
        assert 'gain settings' in before_result.lower()

    def test_calibrate_step_has_a_slot_for_the_post_run_explanation(self, app_client):
        """The copy itself is the author's to write; this only guards the
        wiring. setup.js reveals #calWizNext on a terminal run and hides it
        again on re-entry, so losing the id would silently drop whatever is
        written there."""
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="calibrate"')
        panel = html[start:html.index('data-step="complete"')]
        assert 'id="calWizNext"' in panel

        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            setup_js = f.read()
        assert "el('calWizNext').style.display = ''" in setup_js
        # Both reset paths must hide it again: re-entering the step, and
        # starting a fresh run. Not an exact count, so adding a legitimate
        # third reset later does not fail this.
        assert setup_js.count("el('calWizNext').style.display = 'none'") >= 2

    def test_setup_page_loads_shared_calibrate_driver(self, app_client):
        """The wizard step and the Configuration modal must not drift — both
        consume static/calibrate.js."""
        html = app_client.get('/set-up').data.decode()
        assert '/static/calibrate.js' in html

    def test_setup_page_includes_leaflet(self, app_client):
        """Setup wizard loads Leaflet JS and CSS."""
        resp = app_client.get('/set-up')
        html = resp.data.decode()
        assert 'leaflet.css' in html
        assert 'leaflet.js' in html


SAMPLE_GEOCODE_RESPONSE = {
    "query": "1600 Pennsylvania Ave NW, Washington, DC",
    "latitude": 38.898699,
    "longitude": -77.035188,
    "matched_address": "1600 PENNSYLVANIA AVE NW, WASHINGTON, DC, 20500",
    "provider": "census",
    "precision": "street",
}


def _upstream(status, payload):
    """A stand-in for the tower-finder response, honest about raise_for_status."""
    import requests

    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload
    if status >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


class TestGeocode:
    """Tests for POST /towers/geocode, the address lookup proxy."""

    @patch('routes.towers.http_requests.post')
    def test_geocode_passes_through_match(self, mock_post, app_client):
        """A match is handed to the page as the service spelled it."""
        mock_post.return_value = _upstream(200, SAMPLE_GEOCODE_RESPONSE)

        resp = app_client.post('/towers/geocode',
                               json={'query': '1600 Pennsylvania Ave NW'})
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['latitude'] == 38.898699
        assert data['longitude'] == -77.035188
        assert data['precision'] == 'street'
        assert data['matched_address'].startswith('1600 PENNSYLVANIA AVE NW')

    @patch('routes.towers.http_requests.post')
    def test_geocode_strips_before_forwarding(self, mock_post, app_client):
        """Padding is the caller's, not the geocoder's problem."""
        mock_post.return_value = _upstream(200, SAMPLE_GEOCODE_RESPONSE)

        app_client.post('/towers/geocode', json={'query': '  Seattle, WA  '})
        assert mock_post.call_args.kwargs['json'] == {'query': 'Seattle, WA'}

    @patch('routes.towers.http_requests.post')
    def test_geocode_rejects_empty_query_without_asking_upstream(self, mock_post, app_client):
        """Whitespace is empty, and empty never leaves the node."""
        resp = app_client.post('/towers/geocode', json={'query': '   '})
        assert resp.status_code == 400
        mock_post.assert_not_called()

    @patch('routes.towers.http_requests.post')
    def test_geocode_rejects_over_long_query_without_asking_upstream(self, mock_post, app_client):
        """Refused here with a sentence rather than upstream with a 422."""
        resp = app_client.post('/towers/geocode', json={'query': 'x' * 201})
        assert resp.status_code == 400
        assert 'too long' in json.loads(resp.data)['error'].lower()
        mock_post.assert_not_called()

    @patch('routes.towers.http_requests.post')
    def test_geocode_no_match_stays_404(self, mock_post, app_client):
        """"Nobody knows that address" must not arrive as "try again"."""
        mock_post.return_value = _upstream(404, {'detail': 'No match for that address'})

        resp = app_client.post('/towers/geocode', json={'query': 'qqqzzz'})
        assert resp.status_code == 404
        assert json.loads(resp.data)['error'] == 'No match for that address'

    @patch('routes.towers.http_requests.post')
    def test_geocode_unavailable_stays_503(self, mock_post, app_client):
        """A provider outage is retryable, and says so with its own status."""
        mock_post.return_value = _upstream(
            503, {'detail': 'Address lookup is unavailable right now'})

        resp = app_client.post('/towers/geocode', json={'query': 'Seattle, WA'})
        assert resp.status_code == 503
        assert 'unavailable' in json.loads(resp.data)['error'].lower()

    @patch('routes.towers.http_requests.post')
    def test_geocode_ignores_non_string_detail(self, mock_post, app_client):
        """FastAPI puts a list of field errors in `detail` for a 422-shaped
        failure. That is not a sentence to show an owner."""
        mock_post.return_value = _upstream(
            404, {'detail': [{'loc': ['body', 'query'], 'msg': 'too short'}]})

        resp = app_client.post('/towers/geocode', json={'query': 'x'})
        assert resp.status_code == 404
        assert json.loads(resp.data)['error'] == 'No match for that address'

    @patch('routes.towers.http_requests.post')
    def test_geocode_timeout(self, mock_post, app_client):
        """Returns 504 on timeout."""
        import requests
        mock_post.side_effect = requests.Timeout()

        resp = app_client.post('/towers/geocode', json={'query': 'Seattle, WA'})
        assert resp.status_code == 504
        assert 'timed out' in json.loads(resp.data)['error'].lower()

    @patch('routes.towers.http_requests.post')
    def test_geocode_unreachable(self, mock_post, app_client):
        """Returns 502 when the service cannot be reached at all."""
        import requests
        mock_post.side_effect = requests.ConnectionError()

        resp = app_client.post('/towers/geocode', json={'query': 'Seattle, WA'})
        assert resp.status_code == 502

    @patch('routes.towers.http_requests.post')
    def test_geocode_never_logs_the_address(self, mock_post, app_client, caplog):
        """An address typed into this box is the most personal thing the route
        handles. The upstream keeps it out of its logs; so must we."""
        import logging

        import requests
        mock_post.side_effect = requests.ConnectionError()

        secret = '221B Baker Street, Marylebone'
        with caplog.at_level(logging.DEBUG):
            app_client.post('/towers/geocode', json={'query': secret})
        assert secret not in caplog.text
        assert 'Baker Street' not in caplog.text


class TestElevation:
    """Tests for GET /towers/elevation, the altitude prefill proxy."""

    @patch('routes.towers.http_requests.get')
    def test_elevation_passes_through(self, mock_get, app_client):
        """The page reads elevation_m straight off this."""
        mock_get.return_value = _upstream(
            200, {'latitude': 38.8977, 'longitude': -77.0365, 'elevation_m': 20.0})

        resp = app_client.get('/towers/elevation?lat=38.8977&lon=-77.0365')
        assert resp.status_code == 200
        assert json.loads(resp.data)['elevation_m'] == 20.0

    @patch('routes.towers.http_requests.get')
    def test_elevation_requires_coordinates(self, mock_get, app_client):
        """Nothing to look up without both."""
        assert app_client.get('/towers/elevation?lat=38.8977').status_code == 400
        assert app_client.get('/towers/elevation').status_code == 400
        mock_get.assert_not_called()

    @patch('routes.towers.http_requests.get')
    def test_elevation_rejects_out_of_range(self, mock_get, app_client):
        """Refused here rather than spent on a 422 upstream."""
        assert app_client.get('/towers/elevation?lat=999&lon=0').status_code == 400
        assert app_client.get('/towers/elevation?lat=0&lon=999').status_code == 400
        mock_get.assert_not_called()

    @patch('routes.towers.http_requests.get')
    def test_elevation_rejects_non_numeric(self, mock_get, app_client):
        """Returns 400, not a 500, for a coordinate that is not a number."""
        assert app_client.get('/towers/elevation?lat=abc&lon=0').status_code == 400
        mock_get.assert_not_called()

    @patch('routes.towers.http_requests.get')
    def test_elevation_unreachable_is_502(self, mock_get, app_client):
        """The page swallows this; it must still be a clean answer."""
        import requests
        mock_get.side_effect = requests.ConnectionError()

        resp = app_client.get('/towers/elevation?lat=38.8977&lon=-77.0365')
        assert resp.status_code == 502


class TestSetupWizardAddressLookup:
    """The address row on the Location step, and the promises it must keep."""

    @staticmethod
    def _setup_js():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            return f.read()

    @staticmethod
    def _location_panel(app_client):
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="location"')
        return html[start:html.index('data-step="towers"')]

    def test_address_row_is_wired(self, app_client):
        """The three ids setup.js reaches for."""
        panel = self._location_panel(app_client)
        assert 'id="rxAddress"' in panel
        assert 'id="rxAddressBtn"' in panel
        assert 'id="rxAddressMsg"' in panel

    def test_address_sits_above_the_coordinates(self, app_client):
        """Reading order is the point: type an address, watch the coordinates
        appear below it. Reversed, the box looks like an afterthought to
        fields the owner has already filled."""
        panel = self._location_panel(app_client)
        assert panel.index('id="rxAddress"') < panel.index('id="rxLat"')

    def test_address_row_states_the_us_limit_and_the_way_round_it(self, app_client):
        """The geocoder is US-only, so a non-US address comes back as "no
        match" — which reads as a typo unless the box has already said
        otherwise. Naming the manual path in the same breath is what makes
        that an inconvenience rather than a dead end."""
        panel = self._location_panel(app_client)
        assert 'US addresses only' in panel
        assert 'coordinates directly' in panel

    def test_find_towers_gate_ignores_the_address(self, app_client):
        """The load-bearing promise: an owner can always type coordinates by
        hand. updateFindBtn must therefore read the coordinate boxes and
        nothing else, so that no failure of the geocoder — or of the service
        behind it — can ever hold the step shut."""
        js = self._setup_js()
        start = js.index('function updateFindBtn()')
        body = js[start:js.index('}', js.index('findBtn.disabled', start))]
        assert 'coordsValid()' in body
        assert 'rxAddress' not in body
        assert 'addressInput' not in body
        # ...and coordsValid reads the two boxes and nothing else.
        start = js.index('function coordsValid()')
        valid = js[start:js.index('function sayCoords', start)]
        assert 'coordValue(rxLat)' in valid
        assert 'coordValue(rxLon)' in valid
        assert 'rxAddress' not in valid

    def test_filling_coordinates_refreshes_the_gate(self, app_client):
        """Setting .value programmatically does not fire an input event, so
        the lookup has to poke updateFindBtn itself. Without this the owner
        gets coordinates and a Find Towers button that stays disabled."""
        js = self._setup_js()
        start = js.index('function lookupAddress()')
        body = js[start:js.index('function fetchElevation', start)]
        assert 'rxLat.value = String(d.latitude)' in body
        assert 'updateFindBtn();' in body

    def test_lookup_does_not_write_into_an_abandoned_step(self, app_client):
        """The wizard runs forwards while a lookup is in flight. A late answer
        must not fill coordinates on a step the owner has already left."""
        js = self._setup_js()
        start = js.index('function lookupAddress()')
        body = js[start:js.index('function fetchElevation', start)]
        assert 'if (!locationActive) return;' in body

    def test_leaving_the_step_drops_in_flight_lookups(self, app_client):
        """Same reasoning as the SDR release below it: leaving means leaving."""
        js = self._setup_js()
        leave = js[js.index('leaveHooks.location = function()'):
                   js.index('enterHooks.location = function()')]
        assert 'abortAddressLookups' in leave

    def test_altitude_is_no_longer_the_owners_job(self, app_client):
        """Nothing used to fill this box, so rx_altitude reached the radar
        config as 0 for every owner who did not type a figure."""
        panel = self._location_panel(app_client)
        assert 'manually' not in panel.lower()
        js = self._setup_js()
        assert "rxAlt.value = Math.round(d.elevation_m)" in js

    def test_elevation_fills_the_manual_path_too(self, app_client):
        """Hanging elevation off a successful geocode alone would leave
        rx_altitude at 0 for anyone typing coordinates by hand, which is the
        path that always has to work."""
        js = self._setup_js()
        assert 'function scheduleElevation()' in js
        # Both boxes share one input handler, which schedules the lookup.
        assert "rxLat.addEventListener('input', onCoordInput);" in js
        assert "rxLon.addEventListener('input', onCoordInput);" in js
        start = js.index('function onCoordInput(')
        handler = js[start:js.index('if (demoMode)', start)]
        assert 'scheduleElevation();' in handler

    def test_typed_altitude_is_never_overwritten(self, app_client):
        """We may replace a figure we put there when the coordinates move. We
        must never replace one the owner typed."""
        js = self._setup_js()
        assert "rxAlt.addEventListener('input', function() { altAutoFilled = false; });" in js
        start = js.index('function fetchElevation(')
        body = js[start:js.index('function scheduleElevation', start)]
        assert "if (!force && rxAlt.value.trim() !== '' && !altAutoFilled) return;" in body

    def test_precision_below_street_is_warned_about(self, app_client):
        """A city-centre fix can sit 10 km from the real receiver, and these
        coordinates are written to the radar config, not just searched with."""
        js = self._setup_js()
        assert 'PRECISION_WARNINGS' in js
        assert 'Postcode centre only' in js
        assert 'City centre only' in js


class TestTowerStepPresentation:
    """The tower list, ported from tower-finder's own results table.

    The finder dropped `distance_class` when it moved to expected-area
    ranking. This page went on reading it, so the suitability column rendered
    the literal string "undefined", every marker fell through to grey, and the
    "Ideal Range" tile counted a value that could never occur again. Nothing
    failed, because the fixture below still carried the field.
    """

    @staticmethod
    def _setup_js():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            return f.read()

    @staticmethod
    def _common_css():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'common.css')) as f:
            return f.read()

    @staticmethod
    def _towers_panel(app_client):
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="towers"')
        return html[start:html.index('data-step="calibrate"')]

    def test_fixture_no_longer_carries_the_dropped_field(self):
        """The fixture is the reason this went unnoticed, so it is also the
        regression guard. Mocking a shape the server stopped sending turns a
        green suite into evidence of nothing."""
        assert 'distance_class' not in json.dumps(SAMPLE_TOWER_RESPONSE)

    def test_renderer_reads_no_dropped_field(self, app_client):
        """Comments may mention it; nothing may read it."""
        js = self._setup_js()
        code = '\n'.join(line for line in js.splitlines()
                         if not line.strip().startswith('//'))
        assert 'distance_class' not in code

    def test_columns_match_the_ported_table(self, app_client):
        panel = self._towers_panel(app_client)
        for header in ['Detect Area (km&sup2;)', 'Point', 'Callsign', 'Location',
                       'Altitude (m)', 'Ant. Height (m)', 'Freq (MHz)', 'Band',
                       'EIRP', 'ERP', 'Distance', 'Bearing', 'Rx Power', 'Rank Tier']:
            assert '<th' in panel and header in panel, header
        assert 'Suit.' not in panel

    # The order tower-finder's own table now uses, with Keep in front: what to
    # pick, what it is, how good and how strong, where to aim, then where the
    # tower stands.
    COLUMN_ORDER = ['Keep', '#', 'Rank Tier', 'Callsign', 'Freq (MHz)', 'Band',
                    'Detect Area (km&sup2;)', 'EIRP', 'ERP', 'Rx Power', 'Point', 'Location',
                    'Lat', 'Long', 'Altitude (m)', 'Ant. Height (m)', 'Distance', 'Bearing']

    def _headings(self, app_client):
        import re
        panel = self._towers_panel(app_client)
        head = panel[panel.index('<thead>'):panel.index('</thead>')]
        cells = re.findall(r'<th\b([^>]*)>(.*?)</th>', head, flags=re.S)
        return [(attrs, re.sub(r'<[^>]+>', '', inner).strip()) for attrs, inner in cells]

    def test_columns_are_in_the_finders_order(self, app_client):
        assert [label for _, label in self._headings(app_client)] == self.COLUMN_ORDER

    def test_cells_are_written_in_the_same_order_as_the_headings(self, app_client):
        """The headings are markup and the cells are a string in setup.js: the
        two only line up if someone keeps them lined up."""
        js = self._setup_js()
        row = js[js.index("tr.innerHTML ="):js.index("tr._tower = t;")]
        marks = ['tower-keep', 'rank-badge', 'class="tier"', 'class="callsign"', 't.frequency_mhz',
                 'BAND_CLASS', 'detect-area', 't.eirp_dbm) + \' dBm', 'erp">', 't.received_power_dbm',
                 "'<td>' + point", 't.name', 't.latitude', 't.longitude', 't.altitude_m',
                 't.antenna_height_m', 't.distance_km', 't.bearing_deg']
        positions = [row.index(mark) for mark in marks]
        assert positions == sorted(positions)
        assert row.count('<td') == len(self.COLUMN_ORDER)

    def test_the_phone_keeps_what_a_choice_is_made_on(self, app_client):
        shown = [label for attrs, label in self._headings(app_client) if 'hide-mobile' not in attrs]
        assert shown == ['Keep', '#', 'Rank Tier', 'Callsign', 'Freq (MHz)', 'Band',
                         'Detect Area (km&sup2;)', 'Point', 'Distance']

    def test_every_heading_but_keep_sorts(self, app_client):
        """Each names an entry in setup.js's TOWER_SORTS; a key the script
        does not know would be a heading that does nothing when clicked."""
        import re
        js = self._setup_js()
        table = js[js.index('var TOWER_SORTS = {'):js.index('function sortTowers(')]
        known = set(re.findall(r'^\s+(\w+):\s+\{ first:', table, flags=re.M))
        for attrs, label in self._headings(app_client):
            if label == 'Keep':
                assert 'data-sort' not in attrs
                continue
            key = re.search(r'data-sort="(\w+)"', attrs)
            assert key and key.group(1) in known, label
        panel = self._towers_panel(app_client)
        assert panel.count('class="tower-sort"') == len(self.COLUMN_ORDER) - 1

    def test_tier_is_the_detect_area_in_three_bands(self, app_client):
        """It was the rank's quintile, which called a fifth of any list Best.
        Fixed thresholds mean a site with nothing usable says so."""
        js = self._setup_js()
        body = js[js.index('function rankTier('):js.index('// The towers kept to begin with')]
        assert 'expected_area_km2' in body
        assert 'total' not in body
        assert 'rankTier(t)' in js and 'rankTier(t.rank' not in js
        for label in ['Good', 'Worth testing', 'Unlikely usable']:
            assert "label: '" + label + "'" in js
        for gone in ['Best', 'Upper', 'Middle', 'Lower', 'Worst']:
            assert "label: '" + gone + "'" not in js

    def test_tier_thresholds_match_the_route_that_caches_by_default(self, app_client):
        """The page decides what starts ticked and the route decides what an
        older page's search caches. Two copies of one rule, pinned together."""
        import re

        from routes import towers
        js = self._setup_js()
        good = int(re.search(r'var GOOD_AREA_KM2 = (\d+);', js).group(1))
        testing = int(re.search(r'var TESTING_AREA_KM2 = (\d+);', js).group(1))
        assert (good, testing) == (towers.DEFAULT_KEEP_GOOD_AREA_KM2, towers.DEFAULT_KEEP_TESTING_AREA_KM2)
        assert (good, testing) == (2000, 500)

    def test_the_ramp_the_tiers_use_exists(self, app_client):
        css = self._common_css()
        for n in (1, 3, 5):
            assert f'--rank-{n}:' in css
            assert f'--rank-{n}-bg:' in css
            assert f'.tower-badge.rank-{n} ' in css

    def test_erp_is_the_eirp_less_the_dipole_gain(self, app_client):
        js = self._setup_js()
        assert 'var DIPOLE_GAIN_DBI = 2.15;' in js
        assert 'formatPowerWatts(erpDbmFromEirp(t.eirp_dbm))' in js

    def test_the_figures_are_called_estimates_before_they_are_defined(self, app_client):
        panel = self._towers_panel(app_client)
        disclaimer = panel.index('class="tower-disclaimer"')
        notes = panel.index('class="tower-notes"')
        assert panel.index('</table>') < disclaimer < notes
        text = panel[disclaimer:notes]
        for word in ['estimate', 'terrain', 'weather', 'noise']:
            assert word in text, word
        assert panel[notes:].index('<dt>EIRP</dt>') < panel[notes:].index('<dt>ERP</dt>')
        assert '1.64' in panel[notes:]

    def test_the_wizard_asks_for_every_tower_in_range(self, app_client):
        """Without a limit the finder returns its own default slice, and "Show
        every tower near you" was not every tower."""
        js = self._setup_js()
        call = js[js.index("postJSON('/towers/search', {"):js.index("renderResults(data.towers")]
        assert 'limit: 200' in call

    def test_dead_suitability_tokens_are_gone(self):
        """They coloured a field that no longer exists. Left in place they
        would read as a palette someone could still reach for."""
        css = self._common_css()
        for dead in ['--suit-good', '--suit-far', '--suit-close']:
            assert dead not in css
        # The chosen row is about selection, not suitability, and kept a token
        # under an honest name.
        assert '--row-pick' in css

    def test_beyond_horizon_rows_are_muted_not_dropped(self, app_client):
        js = self._setup_js()
        assert "tr.className = 'beyond-horizon'" in js
        assert "tr.title = 'Beyond radio horizon'" in js
        assert '.beyond-horizon' in self._common_css()

    def test_shared_masts_and_measured_frequencies_are_shown(self, app_client):
        """Both are real in live data and neither was surfaced before. The
        frequency tick is the sweep from the previous wizard step finally
        being shown to the owner who waited for it."""
        js = self._setup_js()
        assert 'shared_callsigns' in js
        assert 'channel sharing' in js
        assert 'frequency_matched' in js
        assert 'spectrum sweep measured' in js

    def test_best_ranked_marker_stays_on_top_at_a_shared_mast(self, app_client):
        """Co-located stations share a position and so share a z-index, and
        DOM order would otherwise paint the worst-ranked one over the best."""
        assert 'zIndexOffset: 1000 - ' in self._setup_js()

    def test_search_circle_follows_the_reported_radius(self, app_client):
        """A circle that disagrees with the radius actually searched
        misrepresents what the list covers."""
        js = self._setup_js()
        assert 'query.radius_km' in js
        assert 'radius: 80000' not in js


class TestAntennaAimingGuide:
    """Aiming advice for the selected tower.

    The two antennas do different jobs and point different ways: the reference
    one at the illuminator, the surveillance one wherever the finder expects
    the largest detectable area.
    """

    @staticmethod
    def _setup_js():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            return f.read()

    def test_guide_container_is_on_the_tower_step(self, app_client):
        html = app_client.get('/set-up').data.decode()
        start = html.index('data-step="towers"')
        panel = html[start:html.index('data-step="calibrate"')]
        assert 'id="antennaGuide"' in panel
        pos = panel.index('id="antennaGuide"')
        assert 'display:none' in panel[pos:pos + 120]

    def test_guide_is_filled_from_the_selected_tower(self, app_client):
        js = self._setup_js()
        sel = js[js.index('function selectTower('):]
        assert 'renderAntennaGuide(t);' in sel[:sel.index('\n        }')]

    def test_surveillance_azimuth_is_taken_as_given(self, app_client):
        """The single most important rule here. Measured on live data the
        separation between the tower bearing and the recommended azimuth runs
        from 58 to 180 degrees, so deriving one from the other would be wrong
        about a third of the time."""
        js = self._setup_js()
        body = js[js.index('function renderAntennaGuide('):
                  js.index('function selectTower(')]
        assert 'var surDeg = isNum(t.best_azimuth_deg) ? t.best_azimuth_deg : null;' in body
        assert 'bearing_deg + 180' not in js
        assert 'bearing_deg - 180' not in js

    def test_both_antennas_are_named_by_their_input(self, app_client):
        """The wizard's own pre-flight checklist names input 1 and input 2, and
        advice that does not use the same names makes the owner guess."""
        js = self._setup_js()
        assert 'Reference antenna (input 1)' in js
        assert 'Surveillance antenna (input 2)' in js

    def test_missing_azimuth_says_so_rather_than_inventing_one(self, app_client):
        """`best_azimuth_deg` is additive and an older finder omits it."""
        js = self._setup_js()
        assert 'No recommended azimuth was returned for this tower.' in js

    def test_no_guide_without_a_bearing(self, app_client):
        """A panel of dashes would read as a finding about the tower."""
        js = self._setup_js()
        body = js[js.index('function renderAntennaGuide('):
                  js.index('function selectTower(')]
        assert 'if (refDeg === null) {' in body
        assert "guide.style.display = 'none';" in body

    def test_guide_is_cleared_when_the_step_is_re_entered(self, app_client):
        """A fresh search must not leave the previous tower's aiming advice on
        screen beside a list it no longer belongs to."""
        js = self._setup_js()
        assert "guideEl.style.display = 'none'; guideEl.innerHTML = '';" in js


class TestCartoBasemapKey:
    """The wizard's tower map needs a CARTO key to render undefaced.

    CARTO does not reject an unkeyed request. It answers HTTP 200 with a tile
    stamped "API KEY REQUIRED" across every basemaps.cartocdn.com layer and
    subdomain, so the failure is cosmetic and total: the map draws, and every
    tile of it is a watermark.
    """

    @staticmethod
    def _setup_js():
        with open(os.path.join(os.path.dirname(__file__), '..',
                               'static', 'setup.js')) as f:
            return f.read()

    def test_key_defaults_to_empty(self):
        """A node without one must still get a working page. Empty means a
        watermarked map, never a broken or missing one."""
        import services
        assert services.CARTO_API_KEY == ''

    def test_key_is_never_committed(self):
        """This repository is public, and a key in its history outlives every
        rotation. retina-server keeps its copy outside its repository for the
        same reason; the node's equivalent is /data/retina-gui."""
        root = os.path.join(os.path.dirname(__file__), '..')
        for rel in ['src/services.py', 'templates/setup.html',
                    'static/setup.js', 'systemd/retina-gui.service']:
            with open(os.path.join(root, rel)) as f:
                body = f.read()
            # A CARTO key is a long opaque token. Two shapes to refuse: a
            # bare assignment, and the tempting one -- smuggling it in as the
            # fallback of the environ.get that is supposed to keep it out.
            assert not re.search(r'CARTO_API_KEY\s*=\s*[\'"]?[A-Za-z0-9_-]{16,}', body), rel
            assert not re.search(
                r'environ\.get\(\s*[\'"]CARTO_API_KEY[\'"]\s*,\s*[\'"][A-Za-z0-9_-]{16,}',
                body), rel

    @staticmethod
    def _unit():
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(os.path.join(root, 'systemd', 'retina-gui.service')) as f:
            return f.read()

    def test_unit_reads_both_the_image_copy_and_the_node_copy(self):
        """/etc is the fleet's, written into the image by owl-os from a CI
        secret and replaced by every A/B update. /data is one node's own and
        survives an update untouched. A node needs either to get a map."""
        unit = self._unit()
        assert 'EnvironmentFile=-/etc/retina-gui/carto.env' in unit
        assert 'EnvironmentFile=-/data/retina-gui/carto.env' in unit

    def test_a_node_specific_key_beats_the_one_in_the_image(self):
        """systemd applies these in order and a later assignment wins, so
        /data has to come second. Reversed, an OS update carrying the fleet
        key would silently override a key set on that node by hand."""
        unit = self._unit()
        assert unit.index('EnvironmentFile=-/etc/') < unit.index('EnvironmentFile=-/data/')

    def test_missing_key_file_does_not_stop_the_service(self):
        """The leading dash is the whole of it. Without it systemd refuses to
        start a node that has no key file, turning a watermarked map into a
        GUI that will not boot."""
        unit = self._unit()
        assert 'EnvironmentFile=/data' not in unit
        assert 'EnvironmentFile=/etc' not in unit

    def test_page_publishes_the_key(self, app_client):
        html = app_client.get('/set-up').data.decode()
        assert 'window._cartoApiKey =' in html

    def test_tile_url_goes_through_the_wrapper(self, app_client):
        js = self._setup_js()
        assert "L.tileLayer(withCartoKey(" in js

    def test_parameter_is_key_not_api_key(self, app_client):
        """Measured 2026-09-25: CARTO accepts any other parameter name and
        ignores it, so an unkeyed tile, one with a bogus `key=` and one with
        `api_key=` all come back byte-identical. Getting this wrong looks
        exactly like not having a key at all."""
        js = self._setup_js()
        body = js[js.index('function withCartoKey('):
                  js.index('// Number.isFinite semantics')]
        assert "'key=' +" in body
        assert 'api_key' not in body

    def test_key_is_confined_to_cartos_host(self, app_client):
        """Safe to wrap around any tile URL. Swapping a layer to another
        provider later must not start handing them our key."""
        js = self._setup_js()
        body = js[js.index('function withCartoKey('):
                  js.index('// Number.isFinite semantics')]
        assert 'url.indexOf(CARTO_HOST) === -1' in body
        assert "var CARTO_HOST = 'basemaps.cartocdn.com';" in js
