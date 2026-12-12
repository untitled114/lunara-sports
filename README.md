# lunara-sports

[![ci](https://github.com/untitled114/lunara-sports/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/untitled114/lunara-sports/actions/workflows/ci.yml)

Live NBA play by play, from ESPN to the browser. A Python ingestion service polls ESPN for every
live game (with `PUSH_MODE=on` it also follows ESPN's push service) and writes every game and play
to PostgreSQL; a FastAPI service sends new and corrected plays to browsers over WebSocket and
serves scores, box scores, standings and stats; a React site shows it all.

Measured on the live site on 2026-12-11 (SA @ BOS, 339 plays over 100 minutes, from one client):
a new play reached the page's WebSocket a median 0.2 seconds after the same play arrived from
ESPN's push service (95th percentile 0.3 seconds), and none was missing on either side. ESPN
itself sends a play a median 8.2 seconds after the time stamped on it.

**Live site:** https://www.lunara-app.com

How the pieces fit, with a diagram: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

<p>
  <img src="docs/images/home-desktop.webp" alt="The home page" width="49%">
  <img src="docs/images/game-desktop.webp" alt="A game page: box scores and every play, labeled, with each player's running totals" width="49%">
</p>
<p>
  <img src="docs/images/players-phone.webp" alt="The Players table on a phone" width="24%">
</p>

The repository has two parts:

1. **Streaming data engineering:** getting live events in, keeping them correct, and getting them
   out fast.
2. **Software development:** the API, the website, the tests and CI.

## Part 1: Streaming data engineering

How a play travels (the intervals are the ones in the code):

1. `ingestion/` reads ESPN's scoreboard every 10 seconds to find live games.
2. For each live game it polls the game's play by play every second, each poll bounded to 3
   seconds. With `PUSH_MODE=on` it also keeps a copy of the game from ESPN's push service (one
   WebSocket, one topic per game, JSON patches). While the copy is trusted, plays come from it, and
   a play ESPN removes is taken back at once; the poll stores any play the push still lacks after
   20 seconds, and takes over when the copy goes quiet or disagrees with it.
3. One collector per game remembers each ESPN play id with the fields it last produced and writes
   a play only when it is new or changed. All collectors share one buffered PostgreSQL sink that
   writes in order.
4. When a game ends, its stored plays are reconciled with ESPN's final play list.
5. In `api/`, a poller compares what each game's viewers were sent with what is stored, every
   quarter second, and sends the difference over the game's WebSocket: new plays, corrected plays
   and plays taken back. Scores reach every open page every 2 seconds, from ESPN through an
   8-second cache.
6. SQL views in the `analytics` schema turn the stored plays into game flow, scoring runs and
   per-player scoring.

| Area | Path | What it does |
|---|---|---|
| Ingestion | `ingestion/` | Finds live games on ESPN's scoreboard, follows each one, and writes games and plays through one buffered PostgreSQL sink |
| Push service | `ingestion/src/push/` | ESPN's push service: one WebSocket, a copy of each live game kept from its patches, and the rules for when the copy is trusted. Off unless `PUSH_MODE` is `shadow` (measure only) or `on` |
| Reconcile | `ingestion/src/reconcile.py` | Makes a finished game's stored plays match ESPN's final play list; a CLI does the same for stored games |
| Database | `storage/postgres/migrations/` | Numbered SQL migrations: games, teams, plays, users, fans' game predictions, reactions and comments, and the analytics views |
| Analytics | `storage/postgres/migrations/016_analytics_views.sql` | Views for play flow, quarter scoring, player points, scoring runs and game flow |
| Live fan-out | `api/src/ws/` | The play poller and the WebSocket connection manager, one room per game |
| Health | `ingestion/src/__main__.py` | The health check answers 503, saying for how long, once ESPN has not answered for 5 minutes |
| Monitoring | `monitoring/`, `docker-compose.yml` | Prometheus with PostgreSQL and Redis exporters, a Grafana dashboard, the API's request metrics |
| Real-database tests | `tests/integration/`, `ingestion/tests/test_reconcile_db.py`, `ingestion/tests/test_analytics_db.py`, `ingestion/tests/test_push_db.py` | The sink, the play broadcast poller, reconcile, the push path and the views against a real PostgreSQL |

### Data notes

- **A play is identified by ESPN's play id, not its sequence number.** ESPN renumbers plays
  during a game: a play recorded late is inserted and the plays after it shift. When plays were
  keyed on the sequence number, one stored game (CLE @ CHA, 2026-11-09) ended up with 109 of 445
  shared numbers holding a different play than ESPN's final list, 6 stale rows and 8 missing
  plays, and points summed from the stored score changes disagreed with ESPN's box score for 12
  of the 22 players who played. Plays are now upserted on `(game_id, espn_play_id)`, a play is
  written again only when one of its fields changed, and each finished game is reconciled with
  ESPN's final list. `ingestion/tests/test_stored_game_drift.py` checks those figures from the two
  captures, and `ingestion/tests/test_reconcile_db.py` replays the stored game through reconcile.
- **ESPN corrects plays after posting them, and the page follows.** Each row records when it
  last changed (`updated_at`, migration 018). A corrected play is written again; a play ESPN
  removed is taken back (at once while the push copy is trusted, otherwise by the reconcile when
  the game ends). The API sends both to the people watching, so the open page changes the play in
  place. On a night of 11 games (2026-12-02) the push path took back 46 plays ESPN
  removed, and none of them was back in ESPN's play by play two minutes later.
- **The push is measured before it is trusted.** In `shadow` mode the push service stores nothing
  and records how far ahead of the poll each play arrives. Over 8 games on 2026-12-01 it was a
  median of 19.5 seconds ahead, and the poll had no play the push lacked. A copy that goes
  quiet for 2 minutes, misses a play the poll has for 30 seconds, or disagrees on a play for 4
  minutes is not trusted, and the poll carries on as before.
- **Time order comes from ESPN's list, not from sequence numbers.** In ESPN's final list for the
  CLE @ CHA game the running score never goes backwards; sorted by sequence number it goes
  backwards four times (`ingestion/tests/test_stored_game_drift.py`). Each play stores its
  position in ESPN's list (`espn_order`), and the API and the views order by it.
- **Points come from ESPN's per-play score value.** Summed over a game, they equal ESPN's box
  score for every player and ESPN's line score for every quarter
  (`ingestion/tests/test_analytics_db.py`).
- **A team's events belong to nobody.** Player names are read from each play's text: "Bucks Full
  timeout" is the team's, not a player called "Bucks Full", and a name with a small part
  ("Tristan da Silva") is read whole. Migration 019 applied the same reading to the stored plays.
- **Writes are ordered and survive a database blip.** Collectors share one sink. A flush detaches
  the buffer under a lock, so writes commit in the order they were requested; a transient failure
  puts the batch back ahead of newer events; a row that violates a constraint is retried alone
  and dropped alone (`ingestion/src/sinks/postgres.py`).
- **A slow game does not stall the others.** Each game's play-by-play poll is bounded to 3
  seconds (`ingestion/src/__main__.py`) and retried once at most; scoreboard requests retry with
  exponential backoff; each collector has a circuit breaker that stops calling an endpoint that
  keeps failing (`ingestion/src/resilience/`).
- **A silent ESPN fails the health check.** Once ESPN's scoreboard has not answered for 5 minutes,
  ingestion's health check answers 503 with "ESPN silent for N s", so a monitor can raise an
  alarm.

### The analytics views

All in the `analytics` schema, read-only, over plays that carry ESPN's time order:

- `play_flow`: every play with its side, points and margin after it.
- `quarter_scoring`: points per team per quarter.
- `player_points`: points per player per game, with how many threes, twos and free throws made
  them.
- `scoring_runs`: consecutive points by one side with no points by the other (gaps and
  islands over the scoring plays).
- `game_flow`: lead changes, ties, each side's largest lead, the longest run and the final
  margin, one row per game.

On the stored CLE @ CHA game they give ESPN's own figures: line scores 29-40-38-17 (Charlotte)
and 28-25-27-32 (Cleveland), the largest leads (33 and 9) and 3 lead changes.

## Part 2: Software development

| Area | Path | What it does |
|---|---|---|
| API | `api/` | FastAPI: REST for games, plays, box scores, standings, teams, players and stats; WebSocket feeds for the scoreboard and each game. It also has JWT sign-in, game predictions, reactions and comments, which the website does not use. ESPN reads go through a Redis cache with a lifetime per endpoint |
| Players table | `api/src/services/stats_service.py` | `GET /stats/players`: every player with stats this season, sortable by any column, 25 per page, searchable by name, team or team and number ("knicks 11"), with team, position and conference filters and the NBA's games rule |
| Leaders | `api/src/routers/stats.py` | `GET /stats/leaders/{category}`: the leaders in nine categories under the NBA's qualifying rules, and every team's per-game numbers |
| Website | `frontend/` | React 19, Vite and Tailwind v4: the scoreboard, game pages with live play by play and box scores, standings, teams, stats and the Players table. Misses, fouls, turnovers, blocks, steals and rebounds are labeled, and each play shows the player's running total of that stat at that moment. Every row is one link |
| Design check | `frontend/scripts/check-design.mjs` | Keeps the design rules in code: colors only from the tokens, no off-system effects, type weights and copy, run in CI |
| Tests | `api/tests/`, `ingestion/tests/`, `frontend/src/**/*.test.*` | Unit tests per service, with a 99.1% line and branch coverage gate on the API and ingestion; recorded real responses wherever a test needs real data; the website's tests run against recorded API responses |
| CI | `scripts/check.sh`, `.github/workflows/ci.yml`, `.pre-commit-config.yaml` | Three CI jobs: lint (ruff, shellcheck), the API and ingestion suites with their coverage gate plus the real-PostgreSQL tests, and the website (tests, design check, production build). `.pre-commit-config.yaml` runs the same checks on each commit |

The site's art and its browser test suite, with the images it uses, are not in this repository
(so `npm run e2e` has nothing to run here).
`frontend/src/addons/index.js` loads optional parts of the site when they are present; this
repository has none.

## Run it

Requirements: Linux, Docker, Python 3.12 with its `venv` module (`python3.12-venv` on Debian and
Ubuntu), the `psql` client, and Node 22 for the website.

```bash
cp .env.example .env
make infra          # PostgreSQL, Redis, Prometheus, Grafana; waits for PostgreSQL
make db-migrate     # apply storage/postgres/migrations in order, once (make db-reset starts over)
make dev-ingestion  # follow ESPN and write to PostgreSQL (runs in the foreground)
```

and in a second terminal:

```bash
make dev-api        # the API on 127.0.0.1:8000 (docs at /docs)
```

and in a third, the website against that API:

```bash
make dev-web        # the site on 127.0.0.1:3000
```

Ingestion only has something to follow while games are on. `PUSH_MODE=shadow make dev-ingestion`
also listens to ESPN's push service and logs how far ahead of the poll it is; `PUSH_MODE=on`
stores what it brings.

The two Python services each get their own environment in `.ci/` (built by `make envs`, which
the dev targets run first): both ship a top-level package named `src`, so they never share one.

## Tests

```bash
make test      # lint, the API and ingestion suites, and the website (no database needed)
make test-db   # all of that plus the real-PostgreSQL tests, on a throwaway postgres:16 container
```

`scripts/check.sh` is what both run, and what CI runs. Where the tests' recorded data comes from,
and when it was recorded, is listed in `api/tests/fixtures/README.md`,
`tests/fixtures/espn/README.md`, `ingestion/tests/fixtures/push/README.md` and
`frontend/e2e/fixtures/README.md`; every other recorded file names its source in its own `_source`
field or in the test that reads it.

## Operations and delivery

- **Every change passes the checks first.** Each commit runs the hooks in
  `.pre-commit-config.yaml`: ruff, shellcheck, both services' test suites with their 99.1%
  coverage gate, and the website's tests, design check and build. A warning fails them too, so a
  deprecation is fixed while it is still a warning. CI runs the same checks on every push and pull
  request, and Dependabot checks the pinned actions and dependencies monthly.
- **Backups are checked before they are kept.** The database is dumped every night with
  `pg_dump`. A dump is kept only once `pg_restore` has read it back, dumps are kept for two weeks
  and copied off the server, and older ones are removed only after a night in which every step
  succeeded. A failed step raises an alert.
- **Deployment is a reviewed, manual step.** CI never deploys. A release is approved and run by
  hand, outside game hours: a script installs a commit that passed the checks, applies new
  migrations, switches to it and checks the services' health, returning to the previous release
  on its own if a check fails. The deployment tooling is not in this repository.

## Licence

None. Lunara is its author's intellectual property, published here to be read. All rights
reserved.
