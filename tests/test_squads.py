"""
Saved Squads & Structural Ownership Tests
=========================================
Tests squad CRUD, structural ownership isolation, player-key boundary,
11 starters + 7 bench integrity, and unavailable-player handling.
"""


import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import requests
from google.api_core.exceptions import Aborted
from google.cloud import firestore

from app.squad_store import FirestoreSquadStore, SquadLimitReachedError, set_squad_store


def _build_valid_433_payload(loader):
    """Helper to build a valid 4-3-3 starting XI and bench from CSVDataLoader."""
    get_p = lambda pos: [p for p in loader.players if p.primary_position == pos]

    lw = get_p('LW')[0]
    st = get_p('ST')[0]
    rw = get_p('RW')[0]
    cm1 = get_p('CM')[0]
    cam = get_p('CAM')[0]
    cm2 = get_p('CM')[1]
    lb = get_p('LB')[0]
    cb1 = get_p('CB')[0]
    cb2 = get_p('CB')[1]
    rb = get_p('RB')[0]
    gk1 = get_p('GK')[0]

    gk2 = get_p('GK')[1]
    def1 = get_p('CB')[2]
    def2 = get_p('CB')[3]
    mid1 = get_p('CM')[2]
    mid2 = get_p('CM')[3]
    att1 = get_p('ST')[1]
    att2 = get_p('ST')[2]

    starters = [
        {'player_id': lw.id, 'slot_index': 0},
        {'player_id': st.id, 'slot_index': 1},
        {'player_id': rw.id, 'slot_index': 2},
        {'player_id': cm1.id, 'slot_index': 3},
        {'player_id': cam.id, 'slot_index': 4},
        {'player_id': cm2.id, 'slot_index': 5},
        {'player_id': lb.id, 'slot_index': 6},
        {'player_id': cb1.id, 'slot_index': 7},
        {'player_id': cb2.id, 'slot_index': 8},
        {'player_id': rb.id, 'slot_index': 9},
        {'player_id': gk1.id, 'slot_index': 10},
    ]

    bench = [
        {'player_id': gk2.id},
        {'player_id': def1.id},
        {'player_id': def2.id},
        {'player_id': mid1.id},
        {'player_id': mid2.id},
        {'player_id': att1.id},
        {'player_id': att2.id},
    ]

    return starters, bench


def test_squad_crud_and_player_keys(client, app, mock_firebase_auth):
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    starters_input, bench_input = _build_valid_433_payload(app.data_loader)

    # 1. Create Squad
    create_res = client.post(
        '/api/saved-squads',
        headers=client.csrf_headers(),
        json={
            'name': 'My Dream Team',
            'formation': '4-3-3',
            'starting_xi': starters_input,
            'bench': bench_input
        }
    )

    assert create_res.status_code == 201
    squad_id = create_res.get_json()['id']
    assert isinstance(squad_id, str)

    # 2. List Squads
    list_res = client.get('/api/saved-squads')
    assert list_res.status_code == 200
    squads = list_res.get_json()['squads']
    assert len(squads) == 1
    assert squads[0]['id'] == squad_id
    assert squads[0]['starter_count'] == 11
    assert squads[0]['bench_count'] == 7
    assert squads[0]['total_count'] == 18

    # 3. Retrieve Squad with player resolution
    get_res = client.get(f'/api/saved-squads/{squad_id}')
    assert get_res.status_code == 200
    squad_data = get_res.get_json()
    assert squad_data['name'] == 'My Dream Team'
    assert len(squad_data['starters']) == 11
    assert len(squad_data['bench']) == 7
    assert all(p['available'] is True for p in squad_data['starters'])

    # 4. Duplicate Squad
    dup_res = client.post(f'/api/saved-squads/{squad_id}/duplicate', headers=client.csrf_headers(), json={'name': 'My Dream Team Clone'})
    assert dup_res.status_code == 201
    dup_id = dup_res.get_json()['id']
    assert dup_id != squad_id

    # 5. Delete Squad
    del_res = client.delete(f'/api/saved-squads/{dup_id}', headers=client.csrf_headers())
    assert del_res.status_code == 200

    # Ensure deleted squad returns 404
    get_del = client.get(f'/api/saved-squads/{dup_id}')
    assert get_del.status_code == 404


def test_existing_squad_opens_edits_and_simulates_after_world_cup_load(client, app, monkeypatch):
    client.set_cookie('kxi_session', 'mock_session_cookie_default')
    headers = client.csrf_headers()
    starters, bench = _build_valid_433_payload(app.data_loader)
    create = client.post('/api/saved-squads', headers=headers, json={
        'name': 'Existing squad', 'formation': '4-3-3', 'starting_xi': starters, 'bench': bench,
    })
    assert create.status_code == 201
    path = f"/api/saved-squads/{create.get_json()['id']}"
    existing = client.get(path).get_json()

    monkeypatch.setattr('app.world_cup.requests.get', MagicMock(side_effect=requests.Timeout()))
    assert b'Offline CSV snapshot' in client.get('/world-cup').data
    opened = client.get(path)
    assert opened.status_code == 200
    assert opened.get_json() == existing
    assert len(app.data_loader.players) == 338

    lineup = {
        'formation': opened.json['formation'],
        'starting_xi': [
            {'player_id': player['id'], 'slot_index': int(player['slot'])}
            for player in opened.json['starters']
        ],
        'bench': [{'player_id': player['id']} for player in opened.json['bench']],
    }
    edit = client.put(path, headers=headers, json={**lineup, 'name': 'Edited existing squad'})
    assert edit.status_code == 200
    edited = client.get(path).get_json()
    assert edited['name'] == 'Edited existing squad'
    assert edited['starters'] == existing['starters']
    assert edited['bench'] == existing['bench']

    simulation = client.post('/api/match-simulator/simulate', headers=headers, json=lineup)
    assert simulation.status_code == 200
    assert simulation.get_json()['result'] in ('win', 'draw', 'loss')


def test_cross_user_structural_isolation(client, in_memory_squad_store, mock_firebase_auth):
    """
    Ensure User B cannot read, update, delete, or duplicate User A's squad,
    even if User B guesses the squad ID.
    """
    # User A creates a squad directly in store
    squad_id_a = in_memory_squad_store.create_squad(
        uid="user_A",
        name="User A Squad",
        formation="4-3-3",
        players=[{'player_key': 'germany:manuel-neuer', 'role': 'starter', 'slot': '10'}]
    )

    # Now request as User B
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_B',
        'sub': 'user_B',
        'name': 'Bob',
        'email': 'bob@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_B')

    # 1. User B tries to GET User A's squad -> 404
    res_get = client.get(f'/api/saved-squads/{squad_id_a}')
    assert res_get.status_code == 404

    # 2. User B tries to PUT User A's squad -> 404
    res_put = client.put(f'/api/saved-squads/{squad_id_a}', headers=client.csrf_headers(), json={'name': 'Hacked'})
    assert res_put.status_code == 404

    # 3. User B tries to DELETE User A's squad -> 404
    res_del = client.delete(f'/api/saved-squads/{squad_id_a}', headers=client.csrf_headers())
    assert res_del.status_code == 404

    # 4. User B tries to DUPLICATE User A's squad -> 404
    res_dup = client.post(f'/api/saved-squads/{squad_id_a}/duplicate', headers=client.csrf_headers(), json={})
    assert res_dup.status_code == 404

    # Confirm User A's squad is still completely intact
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')
    res_verify_a = client.get(f'/api/saved-squads/{squad_id_a}')
    assert res_verify_a.status_code == 200
    assert res_verify_a.get_json()['name'] == "User A Squad"


def test_unavailable_player_handling(client, in_memory_squad_store, mock_firebase_auth):
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    # Squad containing a player key that does not exist in CSV
    squad_id = in_memory_squad_store.create_squad(
        uid="user_A",
        name="Vintage Squad",
        formation="4-3-3",
        players=[
            {'player_key': 'nonexistent-country:retired-legend', 'role': 'starter', 'slot': '9'}
        ]
    )

    res = client.get(f'/api/saved-squads/{squad_id}')
    assert res.status_code == 200
    data = res.get_json()
    assert len(data['starters']) == 1
    unavail = data['starters'][0]
    assert unavail['available'] is False
    assert unavail['id'] is None
    assert 'Unknown Player' in unavail['name']


def test_update_squad_disappears_concurrently(client, app, in_memory_squad_store, mock_firebase_auth):
    """
    Audit S4: Updating a squad that disappears concurrently (deleted by another request)
    must return a 404 response and not report success.
    """
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    starters, bench = _build_valid_433_payload(app.data_loader)
    squad_id = in_memory_squad_store.create_squad(
        uid="user_A",
        name="Original Squad",
        formation="4-3-3",
        players=[{'player_key': 'germany:manuel-neuer', 'role': 'starter', 'slot': '10'}]
    )

    # Simulate race condition: squad deleted right before update completes
    with patch.object(in_memory_squad_store, 'update_squad', return_value=False):
        res = client.put(
            f'/api/saved-squads/{squad_id}',
            headers=client.csrf_headers(),
            json={
                'name': 'Updated Squad',
                'formation': '4-3-3',
                'starting_xi': starters,
                'bench': bench
            }
        )
        assert res.status_code == 404
        assert f"Saved squad with ID {squad_id} not found." in res.get_json()['error']


def test_firestore_update_squad_handles_not_found():
    """
    Audit S4: Verify FirestoreSquadStore.update_squad handles GoogleAPINotFound
    and returns False without raising an unhandled exception or pre-reading.
    """
    from google.api_core.exceptions import NotFound as GoogleAPINotFound

    mock_db = MagicMock()
    mock_doc = MagicMock()
    mock_doc.update.side_effect = GoogleAPINotFound("Document not found")
    mock_db.collection.return_value.document.return_value.collection.return_value.document.return_value = mock_doc

    store = FirestoreSquadStore(db=mock_db)
    result = store.update_squad(
        uid="user_A",
        squad_id="squad123",
        name="Name",
        formation="4-3-3",
        players=[]
    )

    assert result is False
    # Ensure doc_ref.get() was NOT called (no redundant read)
    mock_doc.get.assert_not_called()
    mock_doc.update.assert_called_once()


def test_duplicate_squad_at_limit_returns_400(client, in_memory_squad_store, mock_firebase_auth):
    """
    Audit S7: Duplicating a squad when at the 50-squad limit must return
    HTTP 400 with a user-friendly error message, not HTTP 500.
    """
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    squad_id = in_memory_squad_store.create_squad(
        uid="user_A",
        name="Original Squad",
        formation="4-3-3",
        players=[{'player_key': 'germany:manuel-neuer', 'role': 'starter', 'slot': '10'}]
    )

    # Simulate 50 squads limit reached on duplicate
    with patch.object(
        in_memory_squad_store,
        'duplicate_squad',
        side_effect=SquadLimitReachedError("Squad limit of 50 reached. Please delete an older squad.")
    ):
        res = client.post(f'/api/saved-squads/{squad_id}/duplicate', headers=client.csrf_headers(), json={'name': 'Duplicate Squad'})
        assert res.status_code == 400
        assert "Squad limit of 50 reached" in res.get_json()['error']


def test_create_and_update_saved_squad_rejects_invalid_squad(client, app, in_memory_squad_store, mock_firebase_auth):
    """
    Verify that POST /api/saved-squads and PUT /api/saved-squads/<id>
    reject malformed or invalid squad payloads before persisting.
    """
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    starters, bench = _build_valid_433_payload(app.data_loader)

    # 1. Missing squad name
    res_no_name = client.post('/api/saved-squads', headers=client.csrf_headers(), json={
        'name': '   ',
        'formation': '4-3-3',
        'starting_xi': starters,
        'bench': bench
    })
    assert res_no_name.status_code == 400
    assert 'Squad name is required' in res_no_name.get_json()['error']

    # 2. Invalid squad (only 10 starters)
    res_bad_squad = client.post('/api/saved-squads', headers=client.csrf_headers(), json={
        'name': 'Incomplete XI',
        'formation': '4-3-3',
        'starting_xi': starters[:10],
        'bench': bench
    })
    assert res_bad_squad.status_code == 400
    assert 'Squad validation failed' in res_bad_squad.get_json()['error']

    # Create a valid squad to test PUT rejection
    create_res = client.post('/api/saved-squads', headers=client.csrf_headers(), json={
        'name': 'Valid Squad',
        'formation': '4-3-3',
        'starting_xi': starters,
        'bench': bench
    })
    assert create_res.status_code == 201
    squad_id = create_res.get_json()['id']

    # 3. PUT with invalid formation
    res_bad_put = client.put(f'/api/saved-squads/{squad_id}', headers=client.csrf_headers(), json={
        'name': 'Updated Squad',
        'formation': 'invalid-formation',
        'starting_xi': starters,
        'bench': bench
    })
    assert res_bad_put.status_code == 400
    assert 'Squad validation failed' in res_bad_put.get_json()['error']


def test_delete_squad_nonexistent_returns_404(client, mock_firebase_auth):
    """Deleting a non-existent or already-deleted squad returns 404."""
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    res = client.delete('/api/saved-squads/nonexistent_123', headers=client.csrf_headers())
    assert res.status_code == 404


def test_saved_squad_api_handles_store_exceptions(client, app, in_memory_squad_store, mock_firebase_auth):
    """Verify that unexpected store exceptions return clean HTTP 500 JSON responses."""
    mock_firebase_auth.verify_session_cookie.return_value = {
        'uid': 'user_A',
        'sub': 'user_A',
        'name': 'Alice',
        'email': 'alice@example.com'
    }
    client.set_cookie('kxi_session', 'mock_cookie_user_A')

    starters, bench = _build_valid_433_payload(app.data_loader)

    with patch.object(in_memory_squad_store, 'create_squad', side_effect=RuntimeError("Firestore connection dropped")):
        res = client.post('/api/saved-squads', headers=client.csrf_headers(), json={
            'name': 'Error Squad',
            'formation': '4-3-3',
            'starting_xi': starters,
            'bench': bench
        })
        assert res.status_code == 500
        assert res.get_json()['error'] == 'Failed to save squad.'


def test_firestore_create_rechecks_quota_after_commit_conflict():
    db = MagicMock()
    user = db.collection.return_value.document.return_value
    squads = user.collection.return_value
    squads.parent = user
    query = squads.select.return_value.limit.return_value
    query.stream.side_effect = [range(49), range(50)]
    transaction = db.transaction.return_value
    transaction._max_attempts = 2
    transaction._read_only = False
    transaction._commit.side_effect = Aborted('Concurrent squad write')

    with pytest.raises(SquadLimitReachedError):
        FirestoreSquadStore(db).create_squad('owner', 'New', '4-3-3', [], squad_id='new-squad')

    assert query.stream.call_count == 2
    for call in query.stream.call_args_list:
        assert call.kwargs == {'transaction': transaction}
    transaction._commit.assert_called_once()
    squads.document.return_value.set.assert_not_called()


def test_firestore_delete_reports_failed_commit():
    db = MagicMock()
    doc = db.collection.return_value.document.return_value.collection.return_value.document.return_value
    doc.get.return_value.exists = True
    transaction = db.transaction.return_value
    transaction._max_attempts = 1
    transaction._commit.side_effect = RuntimeError('Commit failed')

    assert FirestoreSquadStore(db).delete_squad('owner', 'legacy-0') is False
    doc.get.assert_called_once_with(transaction=transaction)
    transaction.delete.assert_called_once_with(doc)
    transaction._rollback.assert_called_once()
    doc.delete.assert_not_called()


@pytest.fixture
def firestore_emulator_user():
    if not os.getenv('FIRESTORE_EMULATOR_HOST'):
        pytest.skip('Requires FIRESTORE_EMULATOR_HOST')

    db = firestore.Client(project='demo-kickoffxi-task4')
    user = db.collection('users').document(f'task4-{uuid4().hex}')
    try:
        yield db, user
    finally:
        batch = db.batch()
        for subcollection in user.collections():
            for doc in subcollection.list_documents():
                batch.delete(doc)
        batch.commit()
        db.close()


def _seed_legacy_squads(db, user, count):
    batch = db.batch()
    for i in range(count):
        batch.set(user.collection('saved_squads').document(f'legacy-{i}'), {
            'name': f'Legacy {i}',
            'formation': '4-3-3',
            'players': [],
        })
    batch.commit()


@pytest.mark.parametrize('prior_write', [False, True])
def test_firestore_emulator_concurrent_create_and_duplicate(app, mock_firebase_auth, firestore_emulator_user, prior_write):
    db, user = firestore_emulator_user
    store = FirestoreSquadStore(db)
    set_squad_store(store)
    _seed_legacy_squads(db, user, 48 if prior_write else 49)
    if prior_write:
        store.create_squad(user.id, 'Existing', '4-3-3', [], squad_id='existing')

    mock_firebase_auth.verify_session_cookie.return_value = {'uid': user.id, 'sub': user.id}
    starters, bench = _build_valid_433_payload(app.data_loader)
    payload = {'name': 'New', 'formation': '4-3-3', 'starting_xi': starters, 'bench': bench}
    base = '/api/saved-squads'
    barrier = Barrier(2)

    def post_together(path, data):
        with app.test_client() as client:
            client.set_cookie('kxi_session', 'mock_cookie')
            barrier.wait(timeout=10)
            return client.post(path, headers=client.csrf_headers(), json=data)

    assert len(store.list_squads(user.id)) == 49
    with ThreadPoolExecutor(max_workers=2) as pool:
        create = pool.submit(post_together, base, payload)
        duplicate = pool.submit(post_together, f'{base}/legacy-0/duplicate', {})
        responses = [create.result(timeout=60), duplicate.result(timeout=60)]

    assert sorted(response.status_code for response in responses) == [201, 400]
    denied = next(response for response in responses if response.status_code == 400)
    assert denied.get_json()['error'].startswith('Squad limit of 50 reached')
    assert len(store.list_squads(user.id)) == 50
    print(f'prior_write={prior_write}: create={responses[0].status_code}, '
          f'duplicate={responses[1].status_code}, saved=50')

    with app.test_client() as client:
        client.set_cookie('kxi_session', 'mock_cookie')
        assert client.delete(f'{base}/legacy-1', headers=client.csrf_headers()).status_code == 200
        assert client.delete(f'{base}/legacy-1', headers=client.csrf_headers()).status_code == 404
        assert len(store.list_squads(user.id)) == 49
        refill = client.post(f'{base}/legacy-0/duplicate', headers=client.csrf_headers(), json={})
        assert refill.status_code == 201
        assert store.get_squad_raw(user.id, refill.get_json()['id'])['name'] == 'Legacy 0 (Copy)'
        assert client.post(base, headers=client.csrf_headers(), json=payload).status_code == 400
        assert client.get(f'{base}/legacy-0').get_json()['name'] == 'Legacy 0'
        updated = client.put(f'{base}/legacy-0', headers=client.csrf_headers(), json={**payload, 'name': 'Edited legacy squad'})
        assert updated.status_code == 200
        opened = client.get(f'{base}/legacy-0')
        assert opened.status_code == 200
        assert opened.get_json()['id'] == 'legacy-0'
        assert opened.get_json()['name'] == 'Edited legacy squad'
        assert len(opened.get_json()['starters']) == 11
        assert len(opened.get_json()['bench']) == 7
        assert len(store.list_squads(user.id)) == 50


def test_firestore_emulator_preserves_legacy_squads_over_quota(firestore_emulator_user):
    db, user = firestore_emulator_user
    store = FirestoreSquadStore(db)
    _seed_legacy_squads(db, user, 51)

    with pytest.raises(SquadLimitReachedError):
        store.duplicate_squad(user.id, 'legacy-0')
    assert {squad['id'] for squad in store.list_squads(user.id)} == {f'legacy-{i}' for i in range(51)}

    assert store.delete_squad(user.id, 'legacy-50') is True
    with pytest.raises(SquadLimitReachedError):
        store.create_squad(user.id, 'New', '4-3-3', [])
    assert store.delete_squad(user.id, 'legacy-49') is True
    assert store.create_squad(user.id, 'New', '4-3-3', [], squad_id='new-squad') == 'new-squad'
    assert {squad['id'] for squad in store.list_squads(user.id)} == {
        'new-squad', *(f'legacy-{i}' for i in range(49))
    }
