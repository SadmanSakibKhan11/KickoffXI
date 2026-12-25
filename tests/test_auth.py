"""
Authentication and Session Tests
================================
Tests signup, login, session cookies, remember me, logout, forgot-password,
reset-password, and security headers.
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
from uuid import uuid4

import pytest
from flask import current_app, session
from firebase_admin import auth, exceptions as fb_exceptions
from google.cloud import firestore

from app import create_app
from app.user_store import FirestoreUserStore, validate_username, validate_document_id_rules, UsernameAlreadyTakenError
from app.identity_rest import DEFAULT_PASSWORD_RESET_CONTINUE_URL, IdentityClient, IdentityApiError
from app.email_sender import send_password_reset_email
from app.password_reset import PasswordResetWorker


def test_username_validation():
    # Valid usernames
    assert validate_username("valid_user")[0] is True
    assert validate_username("user.name")[0] is True
    assert validate_username("user-123")[0] is True
    assert validate_username("abc")[0] is True

    # Invalid usernames for signups
    assert validate_username("")[0] is False
    assert validate_username("ab")[0] is False  # Too short (<3)
    assert validate_username("a" * 21)[0] is False  # Too long (>20)
    assert validate_username("user with spaces")[0] is False
    assert validate_username("user@name")[0] is False
    assert validate_username("user/name")[0] is False

    # Document ID rules
    assert validate_document_id_rules("seth rollins")[0] is True
    assert validate_document_id_rules("user/name")[0] is False
    assert validate_document_id_rules(".")[0] is False
    assert validate_document_id_rules("..")[0] is False
    assert validate_document_id_rules("__init__")[0] is False


def test_signup_validation_errors(client):
    # Empty fields
    res = client.post('/signup', headers=client.csrf_headers(), data={})
    assert res.status_code == 400
    assert b"Username is required" in res.data
    assert b"Email is required" in res.data

    # Short password
    res = client.post('/signup', headers=client.csrf_headers(), data={
        'username': 'validuser',
        'email': 'valid@example.com',
        'password': '123',
        'confirm_password': '123'
    })
    assert res.status_code == 400
    assert b"at least 6 characters" in res.data

    # Mismatched passwords
    res = client.post('/signup', headers=client.csrf_headers(), data={
        'username': 'validuser',
        'email': 'valid@example.com',
        'password': 'password123',
        'confirm_password': 'mismatch123'
    })
    assert res.status_code == 400
    assert b"Passwords do not match" in res.data


@patch('app.auth_routes.IdentityClient')
def test_signup_success_and_cookie(mock_id_client_class, client, in_memory_user_store, mock_firebase_auth):
    mock_auth_user = MagicMock()
    mock_auth_user.uid = "test-uid-123"
    mock_firebase_auth.create_user.return_value = mock_auth_user
    mock_firebase_auth.create_session_cookie.return_value = "mock_session_cookie_signup"

    mock_id_client = MagicMock()
    mock_id_client_class.return_value = mock_id_client
    mock_id_client.sign_in_with_password.return_value = {
        'idToken': 'mock-id-token',
        'localId': 'test-uid-123'
    }

    res = client.post('/signup', headers=client.csrf_headers(), data={
        'username': 'newuser',
        'email': 'newuser@example.com',
        'password': 'password123',
        'confirm_password': 'password123'
    })

    assert res.status_code == 302
    assert res.headers['Location'] == '/'

    # Verify user profile in store
    profile = in_memory_user_store.get_user_by_uid("test-uid-123")
    assert profile is not None
    assert profile['username'] == 'newuser'
    assert profile['email'] == 'newuser@example.com'

    # Check cookie attributes: signup auto-login must NOT be persistent (max_age is None)
    cookie_header = res.headers.get('Set-Cookie', '')
    assert 'kxi_session=mock_session_cookie_signup' in cookie_header
    assert 'HttpOnly' in cookie_header
    assert 'SameSite=Lax' in cookie_header
    assert 'Max-Age=' not in cookie_header


def test_signup_compensating_rollback_on_firestore_failure(client, in_memory_user_store, mock_firebase_auth):
    mock_auth_user = MagicMock()
    mock_auth_user.uid = "orphan-uid-999"
    mock_firebase_auth.create_user.return_value = mock_auth_user

    # Simulate transactional failure during username reservation
    with patch.object(in_memory_user_store, 'create_user_profile', side_effect=UsernameAlreadyTakenError("Taken")):
        res = client.post('/signup', headers=client.csrf_headers(), data={
            'username': 'racename',
            'email': 'unique@example.com',
            'password': 'password123',
            'confirm_password': 'password123'
        })

        assert res.status_code == 400
        assert b"Username already exists" in res.data
        # Compensating delete was triggered
        mock_firebase_auth.delete_user.assert_called_once_with("orphan-uid-999")


@patch('app.auth_routes.IdentityClient')
def test_signin_by_email_and_remember_me(mock_id_client_class, client, in_memory_user_store, mock_firebase_auth):
    in_memory_user_store.create_user_profile("user-uid-1", "myuser", "myuser@example.com")

    mock_firebase_auth.verify_id_token.return_value = {'auth_time': 10000000000}
    mock_firebase_auth.create_session_cookie.return_value = "session_cookie_remember"

    mock_id_client = MagicMock()
    mock_id_client_class.return_value = mock_id_client
    mock_id_client.sign_in_with_password.return_value = {'idToken': 'token123'}

    with patch('time.time', return_value=10000000010):
        # 1. Login with Remember Me = True
        res = client.post('/signin', headers=client.csrf_headers(), data={
            'identifier': 'myuser@example.com',
            'password': 'password123',
            'remember': 'true'
        })

        assert res.status_code == 302
        cookie_header = res.headers.get('Set-Cookie', '')
        assert 'kxi_session=session_cookie_remember' in cookie_header
        assert 'Max-Age=1209600' in cookie_header  # 14 days in seconds
        assert 'HttpOnly' in cookie_header

        # Clear session before part 2
        client.delete_cookie('kxi_session')

        # 2. Login with Remember Me = False
        mock_firebase_auth.create_session_cookie.return_value = "session_cookie_short"
        res_no_rem = client.post('/signin', headers=client.csrf_headers(), data={
            'identifier': 'myuser@example.com',
            'password': 'password123'
        })
        cookie_header_short = res_no_rem.headers.get('Set-Cookie', '')
        assert 'kxi_session=session_cookie_short' in cookie_header_short
        assert 'Max-Age=' not in cookie_header_short  # Session cookie


@patch('app.auth_routes.IdentityClient')
def test_signin_by_username_resolution(mock_id_client_class, client, in_memory_user_store, mock_firebase_auth):
    in_memory_user_store.create_user_profile("uid-uname", "CoolPlayer", "cool@example.com")

    mock_firebase_auth.verify_id_token.return_value = {'auth_time': 10000000000}
    mock_firebase_auth.create_session_cookie.return_value = "session_cookie_cool"

    mock_id_client = MagicMock()
    mock_id_client_class.return_value = mock_id_client
    mock_id_client.sign_in_with_password.return_value = {'idToken': 'token_cool'}

    with patch('time.time', return_value=10000000010):
        res = client.post('/signin', headers=client.csrf_headers(), data={
            'identifier': 'CoolPlayer',
            'password': 'password123'
        })

        assert res.status_code == 302
        mock_id_client.sign_in_with_password.assert_called_once_with('cool@example.com', 'password123')


@patch('app.auth_routes.IdentityClient')
def test_signin_generic_failure_anti_enumeration(mock_id_client_class, client, in_memory_user_store):
    mock_id_client = MagicMock()
    mock_id_client_class.return_value = mock_id_client
    mock_id_client.sign_in_with_password.side_effect = IdentityApiError('INVALID_CREDENTIALS', 'Incorrect username/email or password.')

    # Unknown username
    res1 = client.post('/signin', headers=client.csrf_headers(), data={
        'identifier': 'nonexistent_user',
        'password': 'wrongpassword'
    })
    assert res1.status_code == 401
    assert b"Incorrect username/email or password." in res1.data

    # Unknown email
    res2 = client.post('/signin', headers=client.csrf_headers(), data={
        'identifier': 'unknown@example.com',
        'password': 'wrongpassword'
    })
    assert res2.status_code == 401
    assert b"Incorrect username/email or password." in res2.data


def test_logout_clears_cookie_and_returns_to_signin(client, mock_firebase_auth):
    client.set_cookie('kxi_session', 'signed-in-session')

    res = client.post('/logout', headers=client.csrf_headers())

    assert res.status_code == 302
    assert res.headers['Location'] == '/signin'
    assert client.get_cookie('kxi_session') is None
    mock_firebase_auth.revoke_refresh_tokens.assert_called_once_with('mock-uid-default')
    login_page = client.get(res.headers['Location'])
    assert login_page.status_code == 200
    assert b'autocomplete="username"' in login_page.data
    assert b'autocomplete="current-password"' in login_page.data


def test_login_required_page_redirect_and_api_401(client, mock_firebase_auth):
    mock_firebase_auth.verify_session_cookie.side_effect = Exception("Invalid session")
    client.set_cookie('kxi_session', 'invalid_cookie')

    # Protected page redirect
    res_page = client.get('/profile')
    assert res_page.status_code == 302
    assert '/signin' in res_page.headers['Location']

    # Protected API 401 JSON
    res_api = client.get('/api/saved-squads')
    assert res_api.status_code == 401
    json_data = res_api.get_json()
    assert json_data['error'] == 'Login required.'
    assert json_data['login_required'] is True


def _post_forgot_password(client, email):
    return client.post('/forgot-password', data={'email': email}, headers=client.csrf_headers())


def _finished_forgot_password(client, email):
    response = _post_forgot_password(client, email)
    client.application.extensions['password_reset_worker']._jobs.join()
    return response


@patch.object(IdentityClient, 'send_password_reset_email')
def test_forgot_password_generic_confirmation_and_throttle(mock_send_email, client, in_memory_user_store, mock_firebase_auth):
    client.application.config['APP_BASE_URL'] = ''
    in_memory_user_store.create_user_profile("user-reset-uid", "resetuser", "reset@example.com")

    mock_user_rec = MagicMock()
    mock_user_rec.uid = "user-reset-uid"
    mock_user_rec.display_name = "resetuser"
    mock_firebase_auth.get_user_by_email.return_value = mock_user_rec

    # 1. Registered email
    res1 = _finished_forgot_password(client, 'reset@example.com')
    assert res1.status_code == 200
    assert b"If an account exists for this email" in res1.data
    mock_send_email.assert_called_once_with('reset@example.com', continue_url=DEFAULT_PASSWORD_RESET_CONTINUE_URL)

    # 2. Second request within 60s is throttled
    mock_send_email.reset_mock()
    res2 = _finished_forgot_password(client, 'reset@example.com')
    assert res2.status_code == 200
    assert b"If an account exists for this email" in res2.data
    mock_send_email.assert_not_called()

    # 3. Unregistered email
    mock_firebase_auth.get_user_by_email.side_effect = fb_exceptions.NotFoundError("Not found")
    res3 = _finished_forgot_password(client, 'unknown@example.com')
    assert res3.status_code == 200
    assert b"If an account exists for this email" in res3.data
    mock_send_email.assert_not_called()


@patch.object(IdentityClient, 'send_password_reset_email')
def test_forgot_password_uses_configured_signin_continuation(mock_send_email, client):
    client.application.config['APP_BASE_URL'] = 'https://kickoff.example.test/'

    response = _finished_forgot_password(client, ' Player@Example.TEST ')

    assert response.status_code == 200
    mock_send_email.assert_called_once_with('player@example.test', continue_url='https://kickoff.example.test/signin')


@patch.object(IdentityClient, 'send_password_reset_email')
def test_forgot_password_cooldown_when_profile_missing(mock_send_email, client, in_memory_user_store, mock_firebase_auth):
    """
    Audit P2: Password-reset cooldown must function properly even when the user's
    Firestore profile document is missing (e.g. created directly in Auth).
    """
    client.application.config['APP_BASE_URL'] = ''
    # User exists in Firebase Auth, but NOT in user_store profiles
    uid = "user-missing-profile-uid"
    assert uid not in in_memory_user_store.users

    mock_user_rec = MagicMock()
    mock_user_rec.uid = uid
    mock_user_rec.display_name = None
    mock_firebase_auth.get_user_by_email.return_value = mock_user_rec

    # 1. First request succeeds and dispatches reset email
    res1 = _finished_forgot_password(client, 'noprofile@example.com')
    assert res1.status_code == 200
    assert b"If an account exists for this email" in res1.data
    mock_send_email.assert_called_once_with('noprofile@example.com', continue_url=DEFAULT_PASSWORD_RESET_CONTINUE_URL)

    # 2. Second request within 60s must be throttled (email NOT dispatched)
    mock_send_email.reset_mock()
    res2 = _finished_forgot_password(client, 'noprofile@example.com')
    assert res2.status_code == 200
    assert b"If an account exists for this email" in res2.data
    mock_send_email.assert_not_called()


@patch.object(IdentityClient, 'send_password_reset_email')
def test_forgot_password_returns_before_sender_and_bounds_queue(mock_send_email, app, client, mock_firebase_auth):
    worker = PasswordResetWorker(app, max_pending=1)
    app.extensions['password_reset_worker'] = worker
    mock_firebase_auth.get_user_by_email.side_effect = lambda email: SimpleNamespace(uid=email)
    sender_started = Event()
    release_sender = Event()

    def blocked_sender(email, **_kwargs):
        assert current_app._get_current_object() is app
        if email == 'first@example.test':
            sender_started.set()
            assert release_sender.wait(timeout=10)

    def first_request():
        with app.test_client() as browser:
            return _post_forgot_password(browser, 'first@example.test')

    mock_send_email.side_effect = blocked_sender
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(first_request)
        try:
            assert sender_started.wait(timeout=5)
            first = request.result(timeout=5)
            queued = _post_forgot_password(client, 'queued@example.test')
            overflow = _post_forgot_password(client, 'overflow@example.test')
            for response in (first, queued, overflow):
                assert response.status_code == 200
                assert b'If an account exists for this email' in response.data
            assert mock_send_email.call_count == 1
        finally:
            release_sender.set()
            worker._jobs.join()

    assert [call.args[0] for call in mock_send_email.call_args_list] == ['first@example.test', 'queued@example.test']
    assert [call.args[0] for call in mock_firebase_auth.get_user_by_email.call_args_list] == [
        'first@example.test', 'queued@example.test',
    ]


def test_firestore_user_store_throttle_missing_profile():
    """
    Audit P2: Verify FirestoreUserStore.check_and_update_reset_throttle creates
    the throttle record with merge=True when document does not exist.
    """
    mock_db = MagicMock()
    mock_user_ref = MagicMock()
    mock_db.collection.return_value.document.return_value = mock_user_ref

    mock_snap = MagicMock()
    mock_snap.exists = False
    mock_snap.to_dict.return_value = None

    mock_txn = MagicMock()
    mock_user_ref.get.return_value = mock_snap

    # Make transactional decorator just call the func with transaction
    with patch('google.cloud.firestore.transactional', lambda fn: fn):
        store = FirestoreUserStore(db=mock_db)
        store.db.transaction.return_value = mock_txn

        allowed, remaining = store.check_and_update_reset_throttle("uid-missing", cooldown_seconds=60)
        assert allowed is True
        assert remaining == 0
        # Verify transaction.set was called with merge=True
        mock_txn.set.assert_called_once()
        call_args = mock_txn.set.call_args
        assert call_args[1].get('merge') is True
        assert 'last_reset_request_at' in call_args[0][1]


def test_create_profile_keeps_partial_cooldown(in_memory_user_store):
    store = in_memory_user_store
    uid = 'pending-profile'
    assert store.check_and_update_reset_throttle(uid) == (True, 0)
    recorded_at = store.get_user_by_uid(uid)['last_reset_request_at']

    profile = store.create_user_profile(uid, 'NewPlayer', 'player@example.com')

    assert profile['last_reset_request_at'] == recorded_at
    assert store.check_and_update_reset_throttle(uid)[0] is False


@pytest.fixture
def firestore_emulator_profile():
    if not os.getenv('FIRESTORE_EMULATOR_HOST'):
        pytest.skip('Requires FIRESTORE_EMULATOR_HOST')

    db = firestore.Client(project='demo-kickoffxi-task4')
    uid = uuid4().hex
    user = db.collection('users').document(f'task4-auth-{uid}')
    reservation = db.collection('usernames').document(f'task4-{uid[:14]}')
    try:
        yield FirestoreUserStore(db), user, reservation
    finally:
        batch = db.batch()
        batch.delete(user)
        batch.delete(reservation)
        batch.commit()
        db.close()


@pytest.mark.parametrize('has_profile', [False, True], ids=['partial-profile', 'existing-profile'])
def test_firestore_emulator_profile_creation_preserves_cooldown(firestore_emulator_profile, has_profile):
    store, user, reservation = firestore_emulator_profile
    username = reservation.id.upper()
    if has_profile:
        store.create_user_profile(user.id, username, 'old@example.com')

    assert store.check_and_update_reset_throttle(user.id) == (True, 0)
    previous = user.get().to_dict()
    assert ('username' in previous) == has_profile

    profile = store.create_user_profile(user.id, username, 'player@example.com')

    assert profile['last_reset_request_at'] == previous['last_reset_request_at']
    assert profile['email'] == 'player@example.com'
    assert user.get().to_dict() == profile
    assert store.resolve_username_to_uid(username) == user.id
    assert store.check_and_update_reset_throttle(user.id)[0] is False


@pytest.mark.parametrize('owns_reservation', [True, False], ids=['owned-reservation', 'other-owner'])
def test_firestore_emulator_profile_cleanup_checks_reservation_owner(firestore_emulator_profile, owns_reservation):
    store, user, reservation = firestore_emulator_profile
    user.set({'uid': user.id})
    other_uid = 'other-user'
    reservation.set({'uid': user.id if owns_reservation else other_uid})

    store.delete_user_profile(user.id, reservation.id.upper())

    assert user.get().exists is False
    assert reservation.get().to_dict() == (None if owns_reservation else {'uid': other_uid})


@patch('app.auth_routes.IdentityClient')
def test_reset_password_page_states_and_headers(mock_id_client_class, client):
    mock_id_client = MagicMock()
    mock_id_client_class.return_value = mock_id_client

    # State A: Valid oobCode
    mock_id_client.verify_password_reset_code.return_value = {'email': 'user@example.com'}
    res_valid = client.get('/reset-password?oobCode=valid_code_123')
    assert res_valid.status_code == 200
    assert b"Set New Password" in res_valid.data
    assert res_valid.headers['Cache-Control'] == 'no-store, no-cache, must-revalidate, max-age=0'
    assert res_valid.headers['Referrer-Policy'] == 'strict-origin'

    # State B: Expired oobCode
    mock_id_client.verify_password_reset_code.side_effect = IdentityApiError('EXPIRED_OOB_CODE', 'This password reset link has expired.')
    res_expired = client.get('/reset-password?oobCode=expired_code')
    assert res_expired.status_code == 400
    assert b"expired" in res_expired.data
    assert res_expired.headers['Referrer-Policy'] == 'no-referrer'

    # State C: Confirm reset success
    mock_id_client.confirm_password_reset.return_value = {'email': 'user@example.com'}
    res_confirm = client.post('/reset-password', headers=client.csrf_headers(), data={
        'oobCode': 'valid_code_123',
        'new_password': 'newsecretpassword123',
        'confirm_password': 'newsecretpassword123'
    })
    assert res_confirm.status_code == 302
    assert '/signin' in res_confirm.headers['Location']


@patch('app.auth_routes.IdentityClient')
def test_reset_form_over_https_accepts_origin_only_referrer(mock_identity, monkeypatch):
    monkeypatch.delenv('FIRESTORE_EMULATOR_HOST', raising=False)
    monkeypatch.delenv('FIREBASE_AUTH_EMULATOR_HOST', raising=False)
    production = create_app('production')
    assert production.config['WTF_CSRF_SSL_STRICT'] is True
    client = production.test_client()
    origin = 'https://kickoff.example.test'

    opened = client.get('/reset-password?oobCode=fixture-code', base_url=origin)
    assert opened.status_code == 200
    assert opened.headers['Referrer-Policy'] == 'strict-origin'
    assert 'no-store' in opened.headers['Cache-Control']
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', opened.data)
    assert csrf
    form = {
        'csrf_token': csrf.group(1).decode('ascii'),
        'oobCode': 'fixture-code',
        'new_password': 'test-new-password',
        'confirm_password': 'test-new-password',
    }

    missing_referrer = client.post('/reset-password', base_url=origin, data=form)
    assert missing_referrer.status_code == 400
    assert b'Request expired or invalid' in missing_referrer.data
    mock_identity.return_value.confirm_password_reset.assert_not_called()

    submitted = client.post('/reset-password', base_url=origin, data=form, headers={'Referer': f'{origin}/'})
    assert submitted.status_code == 302
    assert submitted.headers['Location'] == '/signin?reset=success'
    mock_identity.return_value.confirm_password_reset.assert_called_once_with('fixture-code', 'test-new-password')


@pytest.mark.parametrize(('code', 'message'), [
    ('EXPIRED_OOB_CODE', b'password reset link has expired'),
    ('INVALID_OOB_CODE', b'invalid or has already been used'),
])
def test_reset_rejects_expired_and_used_codes_on_open_and_submit(client, code, message):
    provider_response = MagicMock(status_code=400)
    provider_response.json.return_value = {'error': {'message': code}}
    with patch('app.identity_rest.requests.post', return_value=provider_response):
        opened = client.get('/reset-password?oobCode=rejected-code')
        submitted = client.post('/reset-password', headers=client.csrf_headers(), data={
            'oobCode': 'rejected-code',
            'new_password': 'synthetic-password-123',
            'confirm_password': 'synthetic-password-123',
        })

    for response in (opened, submitted):
        assert response.status_code == 400
        assert message in response.data
        assert b'name="new_password"' not in response.data


@patch('smtplib.SMTP')
def test_reset_email_escaping(mock_smtp, app):
    with app.app_context():
        app.config['MAIL_USERNAME'] = 'mailer@example.com'
        app.config['MAIL_PASSWORD'] = 'password'

        malicious_username = '<script>alert("xss")</script>'
        reset_url = "http://localhost:5000/reset-password?oobCode=abc123xyz"

        mock_server = MagicMock()
        mock_smtp.return_value.__enter__.return_value = mock_server

        send_password_reset_email("user@example.com", reset_url, malicious_username)

        send_args = mock_server.sendmail.call_args[0]
        raw_msg = send_args[2]

        assert '<script>' not in raw_msg
        assert '&lt;script&gt;' in raw_msg


@patch('smtplib.SMTP')
def test_send_password_reset_email_timeout_applied(mock_smtp, app):
    """Verify that SMTP client enforces the 10-second timeout."""
    with app.app_context():
        app.config['MAIL_USERNAME'] = 'mailer@example.com'
        app.config['MAIL_PASSWORD'] = 'password'
        app.config['MAIL_TIMEOUT_SECONDS'] = 10.0

        mock_server = MagicMock()
        mock_smtp.return_value.__enter__.return_value = mock_server

        send_password_reset_email("user@example.com", "http://localhost/reset", "TestUser")

        # Verify SMTP was instantiated with 10.0s timeout
        mock_smtp.assert_called_once_with('smtp.gmail.com', 587, timeout=10.0)
        # Verify TLS socket timeout was also set
        mock_server.sock.settimeout.assert_called_with(10.0)


@patch('smtplib.SMTP')
def test_send_password_reset_email_timeout_raises_delivery_error(mock_smtp, app):
    """Verify that an SMTP socket timeout raises a clean EmailDeliveryError."""
    import socket
    from app.email_sender import EmailDeliveryError

    with app.app_context():
        app.config['MAIL_USERNAME'] = 'mailer@example.com'
        app.config['MAIL_PASSWORD'] = 'password'

        mock_smtp.side_effect = socket.timeout("Connection timed out")

        with pytest.raises(EmailDeliveryError) as exc_info:
            send_password_reset_email("user@example.com", "http://localhost/reset", "TestUser")

        assert "timed out" in str(exc_info.value).lower()


@pytest.mark.parametrize(('code', 'status'), [
    ('NETWORK_ERROR', 503),
    ('TOO_MANY_ATTEMPTS', 400),
    ('MISSING_API_KEY', 500),
    ('API_KEY_INVALID', 400),
])
@patch.object(IdentityClient, 'send_password_reset_email')
def test_forgot_password_provider_failure_stays_generic(mock_send_email, client, caplog, code, status):
    email = 'reset@example.com'
    private_message = f'Provider details for {email}'
    mock_send_email.side_effect = IdentityApiError(code, private_message, status_code=status)

    response = _finished_forgot_password(client, email)

    assert response.status_code == 200
    assert b'If an account exists for this email' in response.data
    assert private_message.encode() not in response.data
    assert f'Firebase password reset request failed (HTTP {status})' in caplog.text
    assert email not in caplog.text
    mock_send_email.assert_called_once()


@patch('smtplib.SMTP')
@patch.object(IdentityClient, 'send_password_reset_email')
def test_forgot_password_no_smtp_connection(mock_send_email, mock_smtp, client, in_memory_user_store, mock_firebase_auth):
    """Verify that password reset flow uses Firebase REST and never calls smtplib.SMTP."""
    client.application.config['APP_BASE_URL'] = ''
    in_memory_user_store.create_user_profile("user-reset-uid", "resetuser", "reset@example.com")
    mock_user_rec = MagicMock()
    mock_user_rec.uid = "user-reset-uid"
    mock_user_rec.display_name = "resetuser"
    mock_firebase_auth.get_user_by_email.return_value = mock_user_rec
    mock_send_email.return_value = {'email': 'reset@example.com'}

    res = _finished_forgot_password(client, 'reset@example.com')
    assert res.status_code == 200
    assert b"If an account exists for this email" in res.data
    mock_send_email.assert_called_once_with('reset@example.com', continue_url=DEFAULT_PASSWORD_RESET_CONTINUE_URL)
    mock_smtp.assert_not_called()


def test_identity_client_send_password_reset_email_unit():
    """Unit test for IdentityClient.send_password_reset_email covering payload, URL, timeout, and errors."""
    import requests

    client = IdentityClient(api_key="fake-api-key", timeout=10)

    # 1. Successful request
    with patch('requests.post') as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"email": "test@example.com"}
        mock_post.return_value = mock_resp

        result = client.send_password_reset_email("test@example.com")
        assert result == {"email": "test@example.com"}

        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        assert "accounts:sendOobCode" in args[0]
        assert "key=fake-api-key" in args[0]
        assert kwargs['json'] == {
            "requestType": "PASSWORD_RESET",
            "email": "test@example.com",
            "continueUrl": "https://kickoffxl.onrender.com/signin"
        }
        assert kwargs['json']['continueUrl'] == "https://kickoffxl.onrender.com/signin"
        assert kwargs['timeout'] == 10

    # 2. Network exception
    with patch('requests.post', side_effect=requests.RequestException("Timeout")):
        with pytest.raises(IdentityApiError) as exc_info:
            client.send_password_reset_email("test@example.com")
        assert exc_info.value.code == 'NETWORK_ERROR'
        assert exc_info.value.status_code == 503

    # 3. Firebase error codes mapping
    error_mappings = [
        ("EMAIL_NOT_FOUND", 'EMAIL_NOT_FOUND'),
        ("TOO_MANY_ATTEMPTS_TRY_LATER", 'TOO_MANY_ATTEMPTS'),
        ("OPERATION_NOT_ALLOWED", 'OPERATION_NOT_ALLOWED'),
        ("INVALID_EMAIL", 'INVALID_EMAIL'),
        ("API_KEY_INVALID", 'API_KEY_INVALID'),
    ]
    for raw_code, expected_code in error_mappings:
        with patch('requests.post') as mock_post:
            mock_resp = MagicMock()
            mock_resp.status_code = 400
            mock_resp.json.return_value = {"error": {"message": f"{raw_code} : Some details"}}
            mock_post.return_value = mock_resp

            with pytest.raises(IdentityApiError) as exc_info:
                client.send_password_reset_email("test@example.com")
            assert exc_info.value.code == expected_code
            assert exc_info.value.status_code == 400

    # 4. Missing API key check (when not emulated)
    with patch.dict('os.environ', {}, clear=True):
        no_key_client = IdentityClient(api_key="", timeout=10)
        with pytest.raises(IdentityApiError) as exc_info:
            no_key_client.send_password_reset_email("test@example.com")
        assert exc_info.value.code == 'MISSING_API_KEY'
        assert exc_info.value.status_code == 500


def test_session_verification_cache_check_revoked_enforcement(app, mock_firebase_auth):
    """
    Concern 1: Verify that a session verified with check_revoked=False CANNOT bypass
    a subsequent check_revoked=True verification within the same request.
    """
    from app.session_auth import get_current_user_from_request

    mock_firebase_auth.verify_session_cookie.side_effect = [
        {'uid': 'uid-123', 'name': 'User123', 'email': 'u1@example.com'},  # first call: check_revoked=False succeeds
        auth.RevokedSessionCookieError('Session cookie has been revoked.')  # second call: check_revoked=True raises
    ]

    with app.test_request_context('/', headers={'Cookie': 'kxi_session=valid_test_cookie'}):
        # 1. First verification with check_revoked=False succeeds and caches
        user_unrevoked = get_current_user_from_request(check_revoked=False)
        assert user_unrevoked is not None
        assert user_unrevoked['uid'] == 'uid-123'
        assert mock_firebase_auth.verify_session_cookie.call_count == 1
        assert mock_firebase_auth.verify_session_cookie.call_args[1]['check_revoked'] is False

        # 2. Second verification with check_revoked=True MUST NOT reuse the cached result;
        # it must re-verify with check_revoked=True and detect revocation.
        user_revoked = get_current_user_from_request(check_revoked=True)
        assert user_revoked is None
        assert mock_firebase_auth.verify_session_cookie.call_count == 2
        assert mock_firebase_auth.verify_session_cookie.call_args[1]['check_revoked'] is True


def test_test_auth_shortcut_prohibited_outside_testing(app):
    """
    Concern 7: Ensure test mock user shortcut cannot be enabled when TESTING is False.
    """
    from app.session_auth import get_current_user_from_request

    with app.test_request_context('/'):
        # Force TESTING=False
        app.config['TESTING'] = False
        session['test_uid'] = 'attacker-forged-uid'

        user = get_current_user_from_request()
        assert user is None

        # Re-enable TESTING
        app.config['TESTING'] = True
        user_in_testing = get_current_user_from_request()
        assert user_in_testing is not None
        assert user_in_testing['uid'] == 'attacker-forged-uid'


def test_is_safe_url_strictness(app):
    """
    Concern 6: Validate open redirect defenses.
    """
    from app.session_auth import is_safe_url

    with app.test_request_context('http://localhost:5000/signin'):
        # Safe relative URLs
        assert is_safe_url('/match-simulator') is True
        assert is_safe_url('/profile') is True
        assert is_safe_url('/teams?sort=name') is True

        # Safe same-host absolute URL
        assert is_safe_url('http://localhost:5000/profile') is True

        # Unsafe protocol-relative / malformed bypasses
        assert is_safe_url('//evil.com') is False
        assert is_safe_url('///evil.com') is False
        assert is_safe_url('/\\evil.com') is False
        assert is_safe_url('\\evil.com') is False
        assert is_safe_url('http://evil.com') is False
        assert is_safe_url('https://evil.com/signin') is False
        assert is_safe_url('javascript:alert(1)') is False
        assert is_safe_url('/evil\n.com') is False
        assert is_safe_url('') is False


def test_emulator_split_brain_configuration_check(monkeypatch):
    """
    Concern 3: Ensure Firebase Auth and Firestore emulator configuration
    cannot accidentally connect to different environments.
    """
    from app.firebase_client import get_firebase_app, reset_firebase_client_for_testing

    reset_firebase_client_for_testing()

    # Case A: Only FIRESTORE_EMULATOR_HOST is set
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', 'localhost:8080')
    monkeypatch.delenv('FIREBASE_AUTH_EMULATOR_HOST', raising=False)
    monkeypatch.delenv('FIREBASE_SERVICE_ACCOUNT_JSON', raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)

    import pytest
    with pytest.raises(RuntimeError) as exc_a:
        get_firebase_app()
    assert "Mismatched Firebase emulator configuration" in str(exc_a.value)

    reset_firebase_client_for_testing()

    # Case B: Only FIREBASE_AUTH_EMULATOR_HOST is set
    monkeypatch.delenv('FIRESTORE_EMULATOR_HOST', raising=False)
    monkeypatch.setenv('FIREBASE_AUTH_EMULATOR_HOST', 'localhost:9099')

    with pytest.raises(RuntimeError) as exc_b:
        get_firebase_app()
    assert "Mismatched Firebase emulator configuration" in str(exc_b.value)

    reset_firebase_client_for_testing()


def test_production_validation_requires_firebase_web_api_key(monkeypatch):
    """
    Verify that ProductionConfig.validate_production() raises RuntimeError
    when FIREBASE_WEB_API_KEY is missing, empty, or whitespace.
    """
    import pytest
    from config import ProductionConfig

    monkeypatch.setenv('SECRET_KEY', 'a-valid-production-secret-key-32-chars-long')
    monkeypatch.delenv('FIRESTORE_EMULATOR_HOST', raising=False)
    monkeypatch.delenv('FIREBASE_AUTH_EMULATOR_HOST', raising=False)

    # 1. Missing variable raises RuntimeError
    monkeypatch.delenv('FIREBASE_WEB_API_KEY', raising=False)
    with pytest.raises(RuntimeError) as exc_missing:
        ProductionConfig.validate_production()
    assert "FIREBASE_WEB_API_KEY must be configured in production" in str(exc_missing.value)

    # 2. Empty or whitespace variable raises RuntimeError
    monkeypatch.setenv('FIREBASE_WEB_API_KEY', '   ')
    with pytest.raises(RuntimeError) as exc_empty:
        ProductionConfig.validate_production()
    assert "FIREBASE_WEB_API_KEY must be configured in production" in str(exc_empty.value)

    # 3. Present and valid variable succeeds
    monkeypatch.setenv('FIREBASE_WEB_API_KEY', 'AIzaSyValidProductionApiKey123')
    ProductionConfig.validate_production()
