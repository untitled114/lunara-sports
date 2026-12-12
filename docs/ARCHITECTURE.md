# Architecture

```
ESPN: scoreboard and game summaries (HTTP), push service (WebSocket, JSON patches)
        |  scoreboard every 10 s; each live game's plays every 1 s (and its pushed copy, if on)
        v
ingestion  (Python 3.12, asyncio)
  ScoreboardCollector -> games      PlayByPlayCollector (one per live game) -> plays
        \                                   /         PushFeed: a copy of each live game -> plays,
         +-------- PostgresSink -----------+          take-backs; the poll fills its gaps
                         |                  one shared buffer, ordered flushes
                         |                  health check: 503 after 5 minutes without ESPN
                         v
PostgreSQL 16:  games, teams, plays (each with when it last changed), users, predictions,
                reactions, comments
                analytics.* views
                         |
                         v
api  (FastAPI)
  REST: games, plays, box scores, standings, teams, players, stats (leaders, the Players table)
  WebSocket: /ws/scoreboard, /ws/{game_id} (play, play_update, play_removed, game_update)
  pollers: scoreboard into PostgreSQL and Redis (every 2 s, ESPN read through an 8 s cache);
           changed plays to WebSocket clients (every 0.25 s, the whole game compared every 1 s)
  Redis: cache of ESPN reads (scoreboard 8 s, a game summary 10 s live and 5 min final,
         standings 30 min, rosters 24 h)
                         |
                         v
frontend  (React 18, Vite, Tailwind v4)
  REST on page load; WebSocket for the scoreboard ticker and the open game's plays
```

## Ingestion

- `src/__main__.py` runs two loops. The scoreboard loop finds the day's games and starts a
  play-by-play collector for each live game; when a game leaves the live states its collector
  is polled once more, the game is reconciled with ESPN, and the collector is closed. Its health
  check answers 200 while ESPN's scoreboard answers, and 503 ("ESPN silent for N s") once it has
  not for 5 minutes.
- `src/collectors/playbyplay.py` remembers each ESPN play id with the fields it last produced
  and produces a play only when it is new or changed. It flushes the sink after each poll, so a
  new play is in PostgreSQL within the second.
- `src/push/` follows ESPN's push service (`PUSH_MODE`: `off`, `shadow`, `on`). `fastcast.py`
  holds the one WebSocket and a topic per live game; `document.py` keeps a copy of each game by
  applying ESPN's JSON patches, and raises only when a patch it cannot apply touches something
  that is read; `plays.py` gives the copy's plays in the shape of ESPN's summary, so the same
  collector reads them. `feed.py` decides when a copy is trusted: not when nothing arrived for 2
  minutes, when a play the poll has is missing from it for 30 seconds, or when a play both have
  differs for 4 minutes. While a copy is trusted the poll leaves its plays to it and stores only
  what the push still lacks after 20 seconds, and a play that leaves a trusted copy is taken back.
  `shadow` stores nothing and reports how far ahead each play came.
- `src/sinks/postgres.py` buffers games (latest state per game), plays and take-backs, and writes
  them in one transaction per flush: games are upserted on their id, plays on
  `(game_id, espn_play_id)` with an update (and a new `updated_at`) only when a field differs.
  `reconcile()` adopts rows written before plays had ESPN ids, upserts ESPN's final list and
  deletes rows ESPN no longer has, keeping any row a reaction or comment points at.
- `src/reconcile.py` is the CLI for stored games: `python -m src.reconcile --game ID` or
  `--since YYYY-MM-DD` (every final game from that Eastern date).
- `src/backfill.py` loads past dates or a single game through the same collectors and sink.

## API

- Plays reach WebSocket clients only through the play poller. For each game with viewers it keeps
  what it sent (each row's id and when the row last changed) and sends the difference to what is
  stored: a new row as `play`, changed rows as one `play_update`, rows that are gone as
  `play_removed`. Each cycle reads the rows that changed in the last few seconds; once a second it
  compares the whole game, which finds what is gone and any row committed too late to look
  recent. REST and history return plays in ESPN's time order.
- `GET /stats/players` builds the Players table from one ESPN request for every player's season,
  each team's roster (for jersey numbers) and the standings (for the games rule: a player
  qualifies after playing 70% of their team's games so far), all through the Redis cache. Sorting,
  search and filters run on that list, 25 rows a page.
- `GET /stats/leaders/{category}` ranks qualified players in one of nine categories, using the
  NBA's minimums for each, and `GET /stats/teams` gives every team's per-game numbers.
- Writes that belong to a user (reactions, comments, predictions) take the user from the JWT.
  The website does not use these routes.

## Website

- One page per route (`src/pages/`), each loaded the first time it is opened. Shared pieces in
  `src/components/`: the design-system parts in `ui/` and the basketball ones in `sport/`.
- The game page loads the game, its box score and its plays over REST, then subscribes to the
  game's WebSocket while it is live: new plays are added, corrected ones change in place, and
  plays taken back disappear. The list keeps the reader's place when plays arrive above it.
- In the feed, misses, fouls, turnovers, blocks, steals and rebounds carry a label, and each play
  shows the player's running total of that stat at that moment (`src/lib/playStats.js`).
- A row that represents a game, team or player is one link: a click anywhere on it opens the page.
- The look lives in design tokens (`src/styles/tokens.css`); `scripts/check-design.mjs` fails CI
  on colors, effects or type outside them.
- The API's address comes from the build (`VITE_API_URL`, see `frontend/.env.example`).

## Database

Migrations in `storage/postgres/migrations/` run in name order. Migration 015 keys plays on
ESPN's play id and adds the play's position in ESPN's list and its score value; 016 creates the
`analytics` views described in the README; 018 records when each play's row last changed; 019
rereads the player names on stored plays.
