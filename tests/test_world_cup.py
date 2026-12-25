from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
import requests

from app.world_cup import (
    FEED_URL,
    HTTP_TIMEOUT,
    WorldCupService,
    normalize_tournament,
    read_snapshot_feeds,
)


@pytest.fixture
def feed(monkeypatch):
    matches, squads = read_snapshot_feeds()
    responses = {
        f'{FEED_URL}/worldcup.json': Mock(**{'json.return_value': matches}),
        f'{FEED_URL}/worldcup.squads.json': Mock(**{'json.return_value': squads}),
    }
    http = Mock(side_effect=lambda url, **kwargs: responses[url])
    monkeypatch.setattr('app.world_cup.requests.get', http)
    return http, matches, squads, responses


def test_normalization_preserves_codes_kickoff_and_score_periods(feed):
    _, matches, squads, _ = feed
    tournament = normalize_tournament(matches, squads)
    assert len(tournament.matches) == 104
    assert len(tournament.teams) == 48
    assert sum(len(team.players) for team in tournament.teams.values()) == 1248
    assert {m.key for m in tournament.matches if m.key.startswith('match-')} == {
        f'match-{number}' for number in range(73, 105)
    }

    indexed = {m.key: m for m in tournament.matches}
    mexico = indexed['group-a-mex-rsa']
    assert mexico.kickoff_utc == datetime(2026, 6, 11, 19, tzinfo=timezone.utc)
    assert mexico.regular_time == (2, 0)
    assert mexico.extra_time is None
    korea = indexed['group-a-cze-kor']
    assert korea.kickoff_utc == datetime(2026, 6, 12, 2, tzinfo=timezone.utc)
    assert any(m.home.code == 'USA' for m in tournament.matches)
    assert any(m.home.code == 'BIH' or m.away.code == 'BIH' for m in tournament.matches)

    shootout = indexed['match-74']
    assert shootout.regular_time == (1, 1)
    assert shootout.extra_time == (1, 1)
    assert shootout.penalties == (3, 4)
    final = indexed['match-104']
    assert final.regular_time == (0, 0)
    assert final.extra_time == (1, 0)
    assert final.penalties is None

    reordered = {'name': matches['name'], 'matches': list(reversed(matches['matches']))}
    assert normalize_tournament(reordered, list(reversed(squads))) == tournament


@pytest.mark.parametrize('damage', ['missing-match', 'missing-player', 'bad-offset', 'bad-score'])
def test_rejects_incomplete_or_invalid_feeds(feed, damage):
    _, matches, squads, _ = feed
    if damage == 'missing-match':
        matches['matches'].pop()
    elif damage == 'missing-player':
        squads[0]['players'].pop()
    elif damage == 'bad-offset':
        matches['matches'][0]['time'] = '13:00'
    else:
        matches['matches'][0]['score']['ft'] = [2, '0']
    with pytest.raises(ValueError):
        normalize_tournament(matches, squads)


def test_cache_reuses_fresh_data_and_refreshes_after_ttl(feed, monkeypatch):
    http, matches, _, _ = feed
    clock = Mock(return_value=100)
    monkeypatch.setattr('app.world_cup.monotonic', clock)
    service = WorldCupService(ttl_seconds=20)

    data, source = service.get()
    assert source == 'fetched'
    assert http.call_count == 2
    assert all(call.kwargs == {'timeout': HTTP_TIMEOUT} for call in http.call_args_list)

    clock.return_value = 119
    assert service.get() == (data, 'cached')
    assert http.call_count == 2

    matches['matches'][0]['score']['ft'] = [3, 0]
    clock.return_value = 120
    updated, source = service.get()
    assert source == 'fetched'
    assert updated != data
    assert http.call_count == 4
    assert service.get() == (updated, 'cached')


@pytest.mark.parametrize('failure', ['timeout', 'rate-limit', 'invalid-squad-feed'])
@pytest.mark.parametrize('warm', [True, False])
def test_failed_refresh_uses_last_success_or_snapshot(feed, monkeypatch, failure, warm):
    http, matches, squads, responses = feed
    clock = Mock(return_value=100)
    monkeypatch.setattr('app.world_cup.monotonic', clock)
    service = WorldCupService(ttl_seconds=20)
    if warm:
        expected, source = service.get()
        assert source == 'fetched'
    else:
        expected = normalize_tournament(matches, squads)

    clock.return_value = 120
    if failure == 'timeout':
        http.side_effect = requests.Timeout()
    else:
        changed_matches = deepcopy(matches)
        changed_matches['matches'][0]['score']['ft'] = [3, 0]
        responses[f'{FEED_URL}/worldcup.json'].json.return_value = changed_matches
        squad_response = responses[f'{FEED_URL}/worldcup.squads.json']
        if failure == 'rate-limit':
            response = requests.Response()
            response.status_code = 429
            squad_response.raise_for_status.side_effect = requests.HTTPError(response=response)
        else:
            squad_response.json.return_value = []

    source = 'cached' if warm else 'offline'
    assert service.get() == (expected, source)
    request_count = http.call_count
    assert service.get() == (expected, source)
    assert http.call_count == request_count


def test_world_cup_pages_render_scores_and_all_squads(client, feed):
    http, _, _, _ = feed
    page = client.get('/world-cup')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'Fetched from OpenFootball' in html
    assert '104 matches · 48 national squads' in html
    assert 'id="group-a-mex-rsa"' in html and '2–0' in html
    assert 'id="match-74"' in html and '3–4 on penalties' in html
    assert '1–0 after extra time (0–0 at 90 min)' in html
    squad_list = html[html.index('id="squads"'):]
    assert squad_list.count('href="/world-cup/squads/') == 48

    filtered = client.get('/world-cup', query_string={'stage': 'Final'})
    html = filtered.get_data(as_text=True)
    assert 'Cached OpenFootball data' in html
    assert 'id="match-104"' in html and 'id="match-74"' not in html
    roster = client.get('/world-cup/squads/jor')
    assert roster.status_code == 200
    html = roster.get_data(as_text=True)
    assert 'Jordan squad' in html and 'Goalkeeper' in html
    assert html.count('<tr>') == 27  # Header plus the 26 provider roster rows.
    assert client.get('/world-cup/squads/ZZZ').status_code == 404
    assert http.call_count == 2
