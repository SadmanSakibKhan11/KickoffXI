# World Cup 2026 data

The `/world-cup` page serves the results of the 2026 FIFA World Cup final tournament. OpenFootball publishes both feeds without an API key under [CC0-1.0](https://github.com/openfootball/worldcup.json).

- [Matches feed](https://raw.githubusercontent.com/openfootball/worldcup.json/master/2026/worldcup.json)
- [Squads feed](https://raw.githubusercontent.com/openfootball/worldcup.json/master/2026/worldcup.squads.json)

The Flask service validates the two responses together before publishing a dataset of 104 matches, 48 teams, and 1,248 players. It converts the feed's local kickoff times to UTC. Regular-time (`ft`), after-extra-time (`et`), and shootout (`p`) scores are stored separately. A numbered match uses its feed number. A match without a number uses its group or round and the sorted pair of FIFA team codes. Rosters are looked up by FIFA code and show the feed's shirt numbers, positions, and clubs.

## Cache and fallback

The first World Cup request fetches the feeds. Later requests share that successful dataset within the web process until `WORLD_CUP_CACHE_TTL_SECONDS` elapses (3600 seconds by default). The client uses a 3-second connect timeout and an 8-second read timeout per request. A failed refresh, including HTTP 429, a timeout, or an invalid payload, serves the last successful dataset or the bundled snapshots if the process has no successful fetch. After a failure, the next eligible request can retry after the shorter of the configured TTL or 60 seconds. The page indicates which source supplied the data.

## Bundled snapshot

The snapshot is from OpenFootball commit [`80111f3af1dc58cadda66ac90f139cd440ad1dd4`](https://github.com/openfootball/worldcup.json/tree/80111f3af1dc58cadda66ac90f139cd440ad1dd4/2026), verified against the requested branch feeds on 2026-12-25 UTC. It retains the fields used by the World Cup pages, and both CSVs pass the same normalization checks as the JSON feeds.

| File | Records | Content |
|---|---:|---|
| [`matches.csv`](../data/world_cup_2026/matches.csv) | 104 | Round, group or match number, kickoff with local UTC offset, teams, venue, and score periods |
| [`squads.csv`](../data/world_cup_2026/squads.csv) | 1,248 | Team, FIFA code, group, shirt number, name, position, and club |

The World Cup pages use these datasets independently of the simulator. The simulator player IDs, keys, and ratings still come from `data/teams/`.
