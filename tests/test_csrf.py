from functools import wraps
from unittest.mock import Mock, patch

import pytest


@pytest.mark.parametrize('token', [None, 'invalid-token'], ids=['missing', 'invalid'])
@pytest.mark.parametrize(('method', 'url', 'endpoint'), [
    ('POST', '/signup', 'auth.signup'),
    ('POST', '/signin', 'auth.signin'),
    ('POST', '/logout', 'auth.logout'),
    ('POST', '/forgot-password', 'auth.forgot_password'),
    ('POST', '/reset-password', 'auth.reset_password'),
    ('POST', '/api/saved-squads', 'main.api_create_saved_squad'),
    ('PUT', '/api/saved-squads/test', 'main.api_update_saved_squad'),
    ('POST', '/api/saved-squads/test/duplicate', 'main.api_duplicate_saved_squad'),
    ('DELETE', '/api/saved-squads/test', 'main.api_delete_saved_squad'),
    ('POST', '/api/match-simulator/validate-squad', 'main.api_validate_squad'),
    ('POST', '/api/match-simulator/simulate', 'main.api_simulate_match'),
])
def test_csrf_rejects_request_before_view_runs(client, app, method, url, endpoint, token):
    headers = client.csrf_headers()
    if token is None:
        headers.clear()
    else:
        headers['X-CSRFToken'] = token
    view_called = Mock()

    @wraps(app.view_functions[endpoint])
    def view(**_kwargs):
        view_called()
        return '', 204

    with patch.dict(app.view_functions, {endpoint: view}):
        response = client.open(url, method=method, headers=headers)

    assert response.status_code == 400
    view_called.assert_not_called()
    if endpoint == 'main.api_validate_squad':
        assert response.json['valid'] is False
        assert response.json['errors']
    elif url.startswith('/api/'):
        assert response.json['error']
    else:
        assert b'Request expired or invalid' in response.data
        assert b'Reload the page and try again' in response.data
