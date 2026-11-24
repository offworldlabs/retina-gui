"""Tests for Pydantic config schema validation.

Tests the flat form schemas used for validation:
- CaptureFormConfig (flat capture settings)
- LocationFormConfig (flat location settings)
- AdsbTruthConfig (ADS-B truth matching)
- Tar1090Config (tar1090 viewer settings)

Also tests the layered config utility functions.
"""
import os
import tempfile

import pytest
from pydantic import ValidationError

from config_schema import (
    AdsbTruthConfig,
    CaptureFormConfig,
    LocationFormConfig,
    Tar1090Config,
    band_capture_settings,
    load_yaml_file,
    save_yaml_file,
    values_differ,
)


class TestCaptureFormConfig:
    """Test CaptureFormConfig (flat) schema validation."""

    def test_valid_capture_config(self):
        """Valid capture config should pass validation."""
        config = CaptureFormConfig(
            fs=2000000,
            fc=503000000,
            device_type='RspDuo',
            device_agcSetPoint=-50,
            device_gainReductionA=40,
            device_gainReductionB=45,
            device_lnaState=4,
            device_dabNotch=True,
            device_rfNotch=True,
            device_bandwidthNumber=0
        )
        assert config.fs == 2000000
        assert config.device_type == 'RspDuo'
        assert config.device_gainReductionA == 40
        assert config.device_gainReductionB == 45

    def test_agc_set_point_must_be_negative_or_zero(self):
        """AGC set point must be <= 0 (dBFS)."""
        # Valid: negative value
        config = CaptureFormConfig(
            fs=2000000, fc=503000000, device_type='RspDuo',
            device_agcSetPoint=-60, device_gainReductionA=40, device_gainReductionB=40,
            device_lnaState=4, device_dabNotch=True,
            device_rfNotch=True, device_bandwidthNumber=0
        )
        assert config.device_agcSetPoint == -60

        # Valid: zero
        config = CaptureFormConfig(
            fs=2000000, fc=503000000, device_type='RspDuo',
            device_agcSetPoint=0, device_gainReductionA=40, device_gainReductionB=40,
            device_lnaState=4, device_dabNotch=True,
            device_rfNotch=True, device_bandwidthNumber=0
        )
        assert config.device_agcSetPoint == 0

        # Invalid: positive value
        with pytest.raises(ValidationError) as exc_info:
            CaptureFormConfig(
                fs=2000000, fc=503000000, device_type='RspDuo',
                device_agcSetPoint=10, device_gainReductionA=40, device_gainReductionB=40,
                device_lnaState=4, device_dabNotch=True,
                device_rfNotch=True, device_bandwidthNumber=0
            )
        assert 'less than or equal to 0' in str(exc_info.value)

    @pytest.mark.parametrize('field', ['device_gainReductionA', 'device_gainReductionB'])
    def test_gain_reduction_bounds(self, field):
        """Gain reduction must be 20-59 dB, independently for each tuner."""
        base_kwargs = dict(
            fs=2000000, fc=503000000, device_type='RspDuo',
            device_agcSetPoint=-50, device_gainReductionA=40, device_gainReductionB=40,
            device_lnaState=4, device_dabNotch=True,
            device_rfNotch=True, device_bandwidthNumber=0
        )

        # Valid: minimum
        config = CaptureFormConfig(**{**base_kwargs, field: 20})
        assert getattr(config, field) == 20

        # Valid: maximum
        config = CaptureFormConfig(**{**base_kwargs, field: 59})
        assert getattr(config, field) == 59

        # Invalid: below minimum
        with pytest.raises(ValidationError) as exc_info:
            CaptureFormConfig(**{**base_kwargs, field: 19})
        assert 'greater than or equal to 20' in str(exc_info.value)

        # Invalid: above maximum
        with pytest.raises(ValidationError) as exc_info:
            CaptureFormConfig(**{**base_kwargs, field: 60})
        assert 'less than or equal to 59' in str(exc_info.value)

    def test_lna_state_bounds(self):
        """LNA state must be 1-9."""
        # Valid: minimum (max gain)
        config = CaptureFormConfig(
            fs=2000000, fc=503000000, device_type='RspDuo',
            device_agcSetPoint=-50, device_gainReductionA=40, device_gainReductionB=40,
            device_lnaState=1, device_dabNotch=True,
            device_rfNotch=True, device_bandwidthNumber=0
        )
        assert config.device_lnaState == 1

        # Valid: maximum (min gain)
        config = CaptureFormConfig(
            fs=2000000, fc=503000000, device_type='RspDuo',
            device_agcSetPoint=-50, device_gainReductionA=40, device_gainReductionB=40,
            device_lnaState=9, device_dabNotch=True,
            device_rfNotch=True, device_bandwidthNumber=0
        )
        assert config.device_lnaState == 9

        # Invalid: below minimum
        with pytest.raises(ValidationError) as exc_info:
            CaptureFormConfig(
                fs=2000000, fc=503000000, device_type='RspDuo',
                device_agcSetPoint=-50, device_gainReductionA=40, device_gainReductionB=40,
                device_lnaState=0, device_dabNotch=True,
                device_rfNotch=True, device_bandwidthNumber=0
            )
        assert 'greater than or equal to 1' in str(exc_info.value)

        # Invalid: above maximum
        with pytest.raises(ValidationError) as exc_info:
            CaptureFormConfig(
                fs=2000000, fc=503000000, device_type='RspDuo',
                device_agcSetPoint=-50, device_gainReductionA=40, device_gainReductionB=40,
                device_lnaState=10, device_dabNotch=True,
                device_rfNotch=True, device_bandwidthNumber=0
            )
        assert 'less than or equal to 9' in str(exc_info.value)


class TestBandCaptureSettings:
    """band_capture_settings: fs and notches from fc.
    See docs/features/towers.md#capture-settings-follow-the-band"""

    @pytest.mark.parametrize("fc, expected", [
        # UHF TV: everything at 2 MHz behind both notches.
        (503_000_000, {"fs": 2_000_000, "dabNotch": True, "rfNotch": True}),
        # FM broadcast, both ends included.
        (87_500_000, {"fs": 250_000, "dabNotch": True, "rfNotch": False}),
        (108_000_000, {"fs": 250_000, "dabNotch": True, "rfNotch": False}),
        # Inside the FM notch but outside FM broadcast: a VHF-low TV channel.
        (77_000_000, {"fs": 2_000_000, "dabNotch": True, "rfNotch": False}),
        (115_000_000, {"fs": 2_000_000, "dabNotch": True, "rfNotch": False}),
        (115_000_001, {"fs": 2_000_000, "dabNotch": True, "rfNotch": True}),
        # VHF TV and DAB, both ends of the DAB notch.
        (155_000_000, {"fs": 2_000_000, "dabNotch": False, "rfNotch": True}),
        (235_000_000, {"fs": 2_000_000, "dabNotch": False, "rfNotch": True}),
        (235_000_001, {"fs": 2_000_000, "dabNotch": True, "rfNotch": True}),
    ])
    def test_band_edges(self, fc, expected):
        assert band_capture_settings(fc) == expected

    def test_settings_are_valid_capture_values(self):
        """Whatever it returns has to pass the form's own Literal for fs."""
        for fc in (98_000_000, 503_000_000):
            settings = band_capture_settings(fc)
            CaptureFormConfig(
                fs=settings["fs"], fc=fc, device_type='RspDuo',
                device_agcSetPoint=-50, device_gainReductionA=40, device_gainReductionB=40,
                device_lnaState=4, device_dabNotch=settings["dabNotch"],
                device_rfNotch=settings["rfNotch"], device_bandwidthNumber=0)


class TestLocationFormConfig:
    """Test LocationFormConfig validation."""

    def test_valid_location(self):
        """Valid location should pass validation."""
        config = LocationFormConfig(
            rx_latitude=37.7749, rx_longitude=-122.4194,
            rx_altitude=23, rx_name='Example RX',
            tx_latitude=37.49917, tx_longitude=-121.87222,
            tx_altitude=783, tx_name='KSCZ-LD'
        )
        assert config.rx_latitude == 37.7749
        assert config.tx_name == 'KSCZ-LD'

    def test_an_unsited_node_is_valid(self):
        """A node has no location until its owner picks a tower, and
        retina-node ships these null. The schema has to be able to say that."""
        config = LocationFormConfig()

        assert config.is_located is False
        assert config.rx_latitude is None

    def test_a_partial_location_is_not_located(self):
        """The model permits it; the all-or-nothing rule is enforced on save in
        routes/config.py, beside the ADS-B source trio."""
        assert LocationFormConfig(rx_latitude=37.7749, rx_longitude=-122.4194).is_located is False

    def test_names_alone_do_not_make_a_location(self):
        assert LocationFormConfig(rx_name='somewhere', tx_name='a tower').is_located is False

    def test_zero_counts_as_located(self):
        """Testing for truthiness would report a node on the equator as unsited."""
        config = LocationFormConfig(
            rx_latitude=0, rx_longitude=0, rx_altitude=0, rx_name='x',
            tx_latitude=0, tx_longitude=0, tx_altitude=0, tx_name='y'
        )

        assert config.is_located is True

    def test_bounds_still_apply_to_a_set_coordinate(self):
        """Optional must not mean unchecked."""
        with pytest.raises(ValidationError):
            LocationFormConfig(
                rx_latitude=91, rx_longitude=0, rx_altitude=0, rx_name='Test',
                tx_latitude=0, tx_longitude=0, tx_altitude=0, tx_name='Test'
            )

    def test_tx_name_length_cap(self):
        """tx_name is capped at 32 — retina-telemetry's tx_callsign limit.

        A longer name means it cannot build a NodeConfig at all, so the node
        never registers. Rejecting it here covers both writers: the config form
        and the wizard's /towers/set-location.
        """
        def location(tx_name):
            return LocationFormConfig(
                rx_latitude=0, rx_longitude=0, rx_altitude=0, rx_name='Test',
                tx_latitude=0, tx_longitude=0, tx_altitude=0, tx_name=tx_name
            )

        assert location('x' * 32).tx_name == 'x' * 32

        with pytest.raises(ValidationError):
            location('x' * 33)

    def test_latitude_bounds(self):
        """Latitude must be -90 to 90."""
        # Invalid: > 90
        with pytest.raises(ValidationError):
            LocationFormConfig(
                rx_latitude=91, rx_longitude=0,
                rx_altitude=0, rx_name='Test',
                tx_latitude=0, tx_longitude=0,
                tx_altitude=0, tx_name='Test'
            )

        # Invalid: < -90
        with pytest.raises(ValidationError):
            LocationFormConfig(
                rx_latitude=-91, rx_longitude=0,
                rx_altitude=0, rx_name='Test',
                tx_latitude=0, tx_longitude=0,
                tx_altitude=0, tx_name='Test'
            )

    def test_longitude_bounds(self):
        """Longitude must be -180 to 180."""
        # Invalid: > 180
        with pytest.raises(ValidationError):
            LocationFormConfig(
                rx_latitude=0, rx_longitude=181,
                rx_altitude=0, rx_name='Test',
                tx_latitude=0, tx_longitude=0,
                tx_altitude=0, tx_name='Test'
            )

        # Invalid: < -180
        with pytest.raises(ValidationError):
            LocationFormConfig(
                rx_latitude=0, rx_longitude=-181,
                rx_altitude=0, rx_name='Test',
                tx_latitude=0, tx_longitude=0,
                tx_altitude=0, tx_name='Test'
            )


class TestAdsbTruthConfig:
    """Test ADS-B truth config validation."""

    def test_valid_config(self):
        """Valid config should pass."""
        config = AdsbTruthConfig(
            enabled=True, tar1090='server.com',
            adsb2dd='localhost:49155',
            delay_tolerance=2.0, doppler_tolerance=5.0
        )
        assert config.enabled is True
        assert config.delay_tolerance == 2.0

    def test_tolerance_must_be_positive(self):
        """Tolerances must be > 0."""
        with pytest.raises(ValidationError):
            AdsbTruthConfig(
                enabled=True, tar1090='x', adsb2dd='x',
                delay_tolerance=0, doppler_tolerance=5.0
            )
        with pytest.raises(ValidationError):
            AdsbTruthConfig(
                enabled=True, tar1090='x', adsb2dd='x',
                delay_tolerance=-1, doppler_tolerance=5.0
            )


class TestTar1090Config:
    """Test tar1090 config validation."""

    def test_valid_config(self):
        """Valid config should pass."""
        config = Tar1090Config(
            adsb_source_host='192.168.1.1', adsb_source_port=30005,
            adsb_source_protocol='beast_in',
            adsblol_fallback=True, adsblol_radius=40
        )
        assert config.adsb_source_port == 30005

    def test_blank_adsb_source(self):
        """No local beast feed must be describable at all.

        A node fed from adsb.lol through the tar1090 proxy has nothing to
        point these at, and a blank adsb_source is how that is expressed.
        While all three were required, blanking it made the whole config
        page unsaveable - every field on it, not just this section.

        Whether a blank source is allowed on a given save depends on
        adsblol_fallback; that rule lives in routes/config.py, so the model
        on its own accepts the absence.
        """
        config = Tar1090Config(adsblol_fallback=True, adsblol_radius=120)
        assert config.adsb_source_host is None
        assert config.adsb_source_port is None
        assert config.adsb_source_protocol is None

    def test_port_bounds(self):
        """Port must be 1-65535."""
        with pytest.raises(ValidationError):
            Tar1090Config(
                adsb_source_host='x', adsb_source_port=0,
                adsb_source_protocol='x',
                adsblol_fallback=True, adsblol_radius=40
            )
        with pytest.raises(ValidationError):
            Tar1090Config(
                adsb_source_host='x', adsb_source_port=65536,
                adsb_source_protocol='x',
                adsblol_fallback=True, adsblol_radius=40
            )

    def test_radius_bounds(self):
        """Radius must be 1-500."""
        with pytest.raises(ValidationError):
            Tar1090Config(
                adsb_source_host='x', adsb_source_port=30005,
                adsb_source_protocol='x',
                adsblol_fallback=True, adsblol_radius=0
            )
        with pytest.raises(ValidationError):
            Tar1090Config(
                adsb_source_host='x', adsb_source_port=30005,
                adsb_source_protocol='x',
                adsblol_fallback=True, adsblol_radius=501
            )


class TestYamlIO:
    """Test YAML file loading and saving."""

    def test_load_missing_file(self):
        """Loading missing file should return empty dict."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'missing.yml')
            result = load_yaml_file(path)
            assert result == {}

    def test_save_and_load_roundtrip(self):
        """Saved config should load back correctly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'test.yml')
            data = {
                'capture': {'fs': 2000000},
                'location': {'rx': {'latitude': 37.7749}}
            }
            save_yaml_file(path, data)
            loaded = load_yaml_file(path)
            assert loaded['capture']['fs'] == 2000000
            assert loaded['location']['rx']['latitude'] == 37.7749


class TestValuesDiffer:
    """Test values_differ utility function."""

    def test_same_values(self):
        """Same values should not differ."""
        assert not values_differ(42, 42)
        assert not values_differ('test', 'test')
        assert not values_differ(True, True)

    def test_different_values(self):
        """Different values should differ."""
        assert values_differ(42, 43)
        assert values_differ('test', 'other')
        assert values_differ(True, False)

    def test_none_handling(self):
        """None values should be handled correctly."""
        assert not values_differ(None, None)
        assert values_differ(None, 42)
        assert values_differ(42, None)

    def test_float_comparison(self):
        """Float comparison should handle precision."""
        assert not values_differ(1.0, 1.0)
        assert not values_differ(1.0, 1.0000000001)  # Within tolerance
        assert values_differ(1.0, 2.0)
