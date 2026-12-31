"""Linking a desktop node to an account: the page, the status it polls and the ask.
See docs/features/desktop-mode.md#linking-to-an-account."""
import json
import os
import re
from datetime import datetime, timezone

import pytest

ASK = '2026-12-29T11:59:00.123Z'
WAITING = {'state': 'waiting', 'user_code': 'WDJB-MJHT', 'verification_uri': 'https://example.com/link',
           'verification_uri_complete': 'https://example.com/link/WDJB-MJHT', 'expires_at': '2026-12-29T12:14:00Z',
           'asked_at': ASK, 'offline': False, 'reason': None}


@pytest.fixture
def desktop(app_client, monkeypatch):
    monkeypatch.setenv('RETINA_PLATFORM', 'desktop')
    return app_client


def report(temp_dir, monkeypatch, link, **fields):
    """The status document as retina-telemetry writes it on a desktop node."""
    import app as app_module
    path = os.path.join(temp_dir, 'status.json')
    with open(path, 'w') as f:
        json.dump({'written_at': datetime.now(timezone.utc).isoformat(), 'state': 'unregistered',
                   'node_id': None, 'link': link, **fields}, f)
    monkeypatch.setattr(app_module.telemetry_status, 'status_path', path)


def visible_views(html):
    return re.findall(r'data-view="(\w+)"[^>]*(?<! hidden)>', html)


def test_the_status_and_the_page_show_the_live_code(desktop, temp_dir, monkeypatch):
    report(temp_dir, monkeypatch, WAITING)
    answer = desktop.get('/link/status')
    assert answer.get_json() == {'link': WAITING, 'node_id': None, 'telemetry': 'running', 'detail': None,
                                 'account': None}
    assert answer.headers['Cache-Control'] == 'no-store'
    html = desktop.get('/link').data.decode()
    assert visible_views(html) == ['waiting']
    assert 'href="https://example.com/link/WDJB-MJHT"' in html
    assert 'id="footerNodeId"' in html


def test_a_refused_configuration_comes_with_its_reason(desktop, temp_dir, monkeypatch):
    report(temp_dir, monkeypatch, {'state': 'refused', 'reason': 'config'}, detail='the setting rx_lat was not accepted.')
    assert desktop.get('/link/status').get_json()['detail'] == 'The setting rx_lat was not accepted.'
    assert visible_views(desktop.get('/link').data.decode()) == ['config']


def test_a_linked_computer_is_told_of_a_refused_setting(desktop, temp_dir, monkeypatch):
    report(temp_dir, monkeypatch, {'state': 'linked'}, state='awaiting_config', detail='the setting rx_lat was not accepted.')
    assert desktop.get('/link/status').get_json()['detail'] == 'The setting rx_lat was not accepted.'
    html = desktop.get('/link').data.decode()
    assert '>The setting rx_lat was not accepted.</span>' in html and '>There is nothing more to do here.<' not in html


def test_only_a_linked_computer_names_its_owners_account(desktop, temp_dir, monkeypatch):
    claim = {'state': 'owned', 'email': 'someone@example.com', 'undeliverable': False}
    report(temp_dir, monkeypatch, {'state': 'linked'}, claim=claim)
    assert desktop.get('/link/status').get_json()['account'] == 'someone@example.com'
    assert '>someone@example.com</strong>' in desktop.get('/link').data.decode()
    report(temp_dir, monkeypatch, WAITING, claim=claim)
    assert desktop.get('/link/status').get_json()['account'] is None
    assert 'someone@example.com' not in desktop.get('/link').data.decode()


def test_no_connection_is_said_once(desktop, temp_dir, monkeypatch):
    report(temp_dir, monkeypatch, {'state': 'approved', 'offline': True},
           detail='There is no connection to the server. Check the internet connection.')
    assert desktop.get('/link/status').get_json()['detail'] is None


def test_every_press_writes_an_ask_of_its_own(desktop, temp_dir, monkeypatch):
    """Even when the clock stands still: telemetry handles each value once."""
    class Stopped(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 29, 11, 59, 0, 123000, tzinfo=tz)
    monkeypatch.setattr('device_state.datetime', Stopped)
    for requested_at in (ASK, '2026-12-29T11:59:00.124Z'):
        response = desktop.post('/link/request')
        assert (response.status_code, response.get_json()) == (202, {'success': True, 'requested_at': requested_at})
        with open(os.path.join(temp_dir, 'link-request.json')) as f:
            assert json.load(f) == {'requested_at': requested_at}


def test_a_linked_computer_leaves_no_ask_behind(desktop, temp_dir, monkeypatch):
    """Telemetry ignores an ask while linked, so the page says why instead."""
    ask = os.path.join(temp_dir, 'link-request.json')
    with open(ask, 'w') as f:
        json.dump({'requested_at': ASK}, f)
    report(temp_dir, monkeypatch, {'state': 'linked'}, node_id='dsk1a2b3c4d')
    response = desktop.post('/link/request')
    assert response.status_code == 409
    assert response.get_json()['error'] == 'This computer is already linked to an account.'
    with open(ask) as f:
        assert json.load(f) == {'requested_at': ASK}


def test_an_ask_without_the_csrf_token_is_refused(desktop, temp_dir):
    desktop.application.config['WTF_CSRF_ENABLED'] = True
    assert desktop.post('/link/request').status_code == 400
    assert not os.path.exists(os.path.join(temp_dir, 'link-request.json'))


def test_a_pi_has_none_of_it(app_client):
    assert [app_client.get('/link').status_code, app_client.get('/link/status').status_code,
            app_client.post('/link/request').status_code] == [404, 404, 404]


def test_an_unlinked_desktop_never_names_the_receiver_after_a_missing_id(desktop, temp_dir):
    import app as app_module
    from node_name import receiver_name
    os.remove(app_module.NODE_ID_FILE)
    assert app_module.get_node_id() == 'Not linked yet'
    assert receiver_name('', app_module.get_node_id()) == 'This computer'
