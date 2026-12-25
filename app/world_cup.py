"""OpenFootball data for the 2026 tournament pages."""

import csv
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from time import monotonic

import requests

logger = logging.getLogger(__name__)
FEED_URL = 'https://raw.githubusercontent.com/openfootball/worldcup.json/master/2026'
SNAPSHOT_DIR = Path(__file__).resolve().parents[1] / 'data' / 'world_cup_2026'
HTTP_TIMEOUT = (3, 8)  # Connect and read timeouts in seconds.
GROUPS = 'ABCDEFGHIJKL'
TEAM_ALIASES = {'USA': 'USA', 'Bosnia & Herzegovina': 'BIH'}
POSITIONS = {'GK': 'Goalkeeper', 'DF': 'Defender', 'MF': 'Midfielder', 'FW': 'Forward'}


@dataclass(frozen=True)
class RosterPlayer:
    number: int
    name: str
    position: str
    club: str


@dataclass(frozen=True)
class Team:
    code: str
    name: str
    group: str
    players: tuple[RosterPlayer, ...]


@dataclass(frozen=True)
class Match:
    key: str
    round_name: str
    group: str
    kickoff_utc: datetime
    home: Team
    away: Team
    venue: str
    regular_time: tuple[int, int]
    extra_time: tuple[int, int] | None
    penalties: tuple[int, int] | None

    @property
    def stage(self):
        return self.group or self.round_name


@dataclass(frozen=True)
class Tournament:
    matches: tuple[Match, ...]
    teams: dict[str, Team]


def _text(record, key):
    value = record.get(key) if isinstance(record, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Missing or invalid {key}')
    return value.strip()


def _team(raw):
    code = _text(raw, 'fifa_code')
    name = _text(raw, 'name')
    group = _text(raw, 'group')
    players = raw.get('players')
    if not re.fullmatch('[A-Z]{3}', code) or len(group) != 1 or group not in GROUPS:
        raise ValueError('Invalid FIFA code or group')
    if not isinstance(players, list) or len(players) != 26:
        raise ValueError('Expected 26 players per squad')
    roster = []
    numbers = set()
    for player in players:
        player_name = _text(player, 'name')
        number = player.get('number')
        position = _text(player, 'pos')
        if type(number) is not int or number < 1 or number in numbers or position not in POSITIONS:
            raise ValueError('Invalid squad number or position')
        club = _text(player['club'], 'name') if player.get('club') else ''
        roster.append(RosterPlayer(number, player_name, position, club))
        numbers.add(number)
    return Team(code, name, group, tuple(sorted(roster, key=lambda p: p.number)))


def _kickoff_utc(date_text, time_text):
    parts = re.fullmatch(r'(\d{2}:\d{2}) UTC([+-])(\d{1,2})(?::([0-5]\d))?', time_text)
    if not parts:
        raise ValueError('Missing or invalid kickoff offset')
    time, sign, hours, minutes = parts.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes or 0))
    local = datetime.fromisoformat(f'{date_text}T{time}')
    return local.replace(tzinfo=timezone(offset if sign == '+' else -offset)).astimezone(timezone.utc)


def _score(scores, period):
    pair = scores.get(period)
    if not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int or n < 0 for n in pair):
        raise ValueError(f'Invalid {period} score')
    return pair[0], pair[1]


def _match(raw, teams_by_name):
    round_name = _text(raw, 'round')
    kickoff = _kickoff_utc(_text(raw, 'date'), _text(raw, 'time'))
    group = _text(raw, 'group') if 'group' in raw else ''
    home = teams_by_name.get(_text(raw, 'team1'))
    away = teams_by_name.get(_text(raw, 'team2'))
    if home is None or away is None or home == away:
        raise ValueError('Match references an invalid team')
    if group and (group != f'Group {home.group}' or home.group != away.group):
        raise ValueError('Match references an invalid group')

    number = raw.get('num')
    if number is None:
        stage = re.sub(r'[^a-z0-9]+', '-', (group or round_name).lower()).strip('-')
        participants = '-'.join(sorted((home.code.lower(), away.code.lower())))
        key = f'{stage}-{participants}'
    elif type(number) is int and number > 0:
        key = f'match-{number}'
    else:
        raise ValueError('Invalid match number')

    scores = raw.get('score')
    if not isinstance(scores, dict):
        raise ValueError('Missing match scores')
    regular = _score(scores, 'ft')
    extra = _score(scores, 'et') if 'et' in scores else None
    penalties = _score(scores, 'p') if 'p' in scores else None
    return Match(
        key, round_name, group, kickoff, home, away, _text(raw, 'ground'),
        regular, extra, penalties,
    )


def normalize_tournament(match_feed, squad_feed):
    """Validate the complete tournament before publishing either feed."""
    if not isinstance(squad_feed, list) or len(squad_feed) != 48:
        raise ValueError('Expected 48 tournament squads')
    if _text(match_feed, 'name') != 'World Cup 2026':
        raise ValueError('Unexpected tournament')
    raw_matches = match_feed.get('matches')
    if not isinstance(raw_matches, list) or len(raw_matches) != 104:
        raise ValueError('Expected 104 tournament matches')

    teams = [_team(raw) for raw in squad_feed]
    by_code = {team.code: team for team in sorted(teams, key=lambda t: t.name)}
    by_name = {team.name: team for team in teams}
    if len(by_code) != 48 or len(by_name) != 48:
        raise ValueError('Duplicate tournament team')
    for name, code in TEAM_ALIASES.items():
        if code in by_code:
            by_name.setdefault(name, by_code[code])

    matches = sorted((_match(raw, by_name) for raw in raw_matches), key=lambda m: (m.kickoff_utc, m.key))
    if len({match.key for match in matches}) != 104:
        raise ValueError('Duplicate tournament match')
    return Tournament(tuple(matches), by_code)


def read_snapshot_feeds():
    """Read the bundled CSVs into the same shape used by normalization."""
    matches = []
    with (SNAPSHOT_DIR / 'matches.csv').open(encoding='utf-8', newline='') as source:
        for row in csv.DictReader(source):
            match = {key: row[key] for key in ('round', 'date', 'time', 'team1', 'team2', 'ground')}
            if row['group']:
                match['group'] = row['group']
            if row['num']:
                match['num'] = int(row['num'])
            match['score'] = {
                period: [int(row[f'{period}_home']), int(row[f'{period}_away'])]
                for period in ('ft', 'et', 'p') if row[f'{period}_home']
            }
            matches.append(match)

    teams = {}
    with (SNAPSHOT_DIR / 'squads.csv').open(encoding='utf-8', newline='') as source:
        for row in csv.DictReader(source):
            code = row['fifa_code']
            team = teams.setdefault(code, {
                'fifa_code': code, 'name': row['team'], 'group': row['group'], 'players': [],
            })
            team['players'].append({
                'number': int(row['number']), 'pos': row['pos'], 'name': row['name'],
                'club': {'name': row['club']} if row['club'] else None,
            })
    return {'name': 'World Cup 2026', 'matches': matches}, list(teams.values())


def _fetch_json(filename):
    response = requests.get(f'{FEED_URL}/{filename}', timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


class WorldCupService:
    """Cache a complete upstream tournament per web process."""

    def __init__(self, ttl_seconds):
        self.ttl_seconds = ttl_seconds
        self._lock = Lock()
        self._latest = None
        self._offline = None
        self._refresh_after = 0

    def get(self):
        with self._lock:
            if monotonic() >= self._refresh_after:
                try:
                    matches = _fetch_json('worldcup.json')
                    squads = _fetch_json('worldcup.squads.json')
                    self._latest = normalize_tournament(matches, squads)
                except (requests.RequestException, ValueError) as error:
                    logger.warning('OpenFootball refresh failed (%s)', type(error).__name__)
                    self._refresh_after = monotonic() + min(self.ttl_seconds, 60)
                else:
                    self._refresh_after = monotonic() + self.ttl_seconds
                    return self._latest, 'fetched'

            if self._latest is not None:
                return self._latest, 'cached'
            if self._offline is None:
                self._offline = normalize_tournament(*read_snapshot_feeds())
            return self._offline, 'offline'
