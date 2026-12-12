"""Game service - fetch games from PostgreSQL with ESPN fallback for missing dates."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone

import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..db.models import Game, Team
from ..db.redis import (
    cache_game_list,
    cache_game_state,
    get_cached_game_list,
    get_cached_game_state,
)
from ..db.session import get_session_factory
from ..eastern import ET, eastern_day_window, eastern_today
from . import espn_client
from .team_mapping import from_espn_abbrev

logger = structlog.get_logger(__name__)


async def get_games(session: AsyncSession, game_date: date | None = None) -> list[dict]:
    """Return games for the given date (defaults to today).

    Checks Redis cache first; on miss, queries PostgreSQL.
    If PG returns nothing, fetches from ESPN scoreboard and upserts into PG.
    """
    # Default to Eastern date since NBA schedules are in ET
    target = game_date or eastern_today()
    date_str = target.isoformat()

    # Check cache
    cached = await get_cached_game_list(date_str)
    if cached is not None:
        logger.debug("games.cache_hit", date=date_str, count=len(cached))
        return cached

    # For today's date, always fetch fresh from ESPN to capture live scores.
    # For other dates, query PG first.
    if target == eastern_today():
        rows = await _fetch_and_upsert_espn(session, target)
        if not rows:
            rows = await _query_pg(session, target)
    else:
        rows = await _query_pg(session, target)
        if not rows:
            rows = await _fetch_and_upsert_espn(session, target)

    # Populate cache
    if rows:
        await cache_game_list(date_str, rows)
    logger.info("games.fetched", date=date_str, count=len(rows))
    return rows


async def get_game(session: AsyncSession, game_id: str) -> dict | None:
    """Return a single game by ID.

    Checks Redis for live state first, falls back to PostgreSQL.
    """
    # Check Redis for live state
    cached = await get_cached_game_state(game_id)
    if cached is not None:
        logger.debug("game.cache_hit", game_id=game_id)
        return cached

    # Query PG
    stmt = (
        select(Game)
        .options(selectinload(Game.home_team_ref), selectinload(Game.away_team_ref))
        .where(Game.id == game_id)
    )
    result = await session.execute(stmt)
    game = result.scalar_one_or_none()

    if game is None:
        return None

    row = _game_to_dict(game)

    # Cache live games
    if game.status in ("live", "halftime"):
        await cache_game_state(game_id, row)

    return row


async def next_game_date(session: AsyncSession, after: date) -> date | None:
    """First date strictly after `after` (ET) with games: local games table, else ESPN calendar."""
    start = datetime.combine(after + timedelta(days=1), time.min, tzinfo=ET)
    row = await session.execute(select(func.min(Game.start_time)).where(Game.start_time >= start))
    first = row.scalar()
    if first is not None:
        # SQLite drops the UTC offset on read (Postgres, our real DB, does not),
        # so a naive value here is UTC, not host-local - pin it before converting.
        if first.tzinfo is None:
            first = first.replace(tzinfo=timezone.utc)
        return first.astimezone(ET).date()
    for d in await espn_client.get_scoreboard_calendar():
        if d > after:
            return d
    return None


async def _query_pg(session: AsyncSession, target: date) -> list[dict]:
    """Query PostgreSQL for games on a given date (ET-aware window)."""
    # NBA games are scheduled in ET. A 7pm ET game on Feb 19 = midnight UTC Feb 20.
    day_start, day_end = eastern_day_window(target)

    stmt = (
        select(Game)
        .options(selectinload(Game.home_team_ref), selectinload(Game.away_team_ref))
        .where(Game.start_time >= day_start, Game.start_time <= day_end)
        .order_by(Game.start_time)
    )
    result = await session.execute(stmt)
    games = result.scalars().all()
    return [_game_to_dict(g) for g in games]


async def _fetch_and_upsert_espn(session: AsyncSession, target: date) -> list[dict]:
    """Fetch games from ESPN scoreboard for a date, upsert into PG, return dicts."""
    date_param = target.strftime("%Y%m%d")
    data = await espn_client.get_scoreboard(date_param)
    if not data:
        return []

    events = data.get("events", [])
    if not events:
        return []

    # Only games between two known teams are stored: ESPN lists placeholders ("TBD @ TBD")
    # before a tournament round is set, and one failed insert would void the whole day.
    known = set((await session.execute(select(Team.abbrev))).scalars())

    rows = []
    for event in events:
        try:
            game_id = event["id"]
            comp = event.get("competitions", [{}])[0]
            competitors = comp.get("competitors", [])
            if len(competitors) != 2:
                continue

            home_team = away_team = None
            home_score = away_score = 0
            for team in competitors:
                abbrev = from_espn_abbrev(team.get("team", {}).get("abbreviation", ""))
                ha = team.get("homeAway", "")
                score = int(team.get("score", 0) or 0)
                if ha == "home":
                    home_team = abbrev
                    home_score = score
                else:
                    away_team = abbrev
                    away_score = score

            if home_team not in known or away_team not in known:
                continue

            # Parse status
            status_data = event.get("status", {}).get("type", {})
            espn_state = status_data.get("state", "pre")
            if espn_state == "post":
                status = "final"
            elif espn_state == "in":
                desc = status_data.get("description", "").lower()
                status = "halftime" if "halftime" in desc else "live"
            else:
                status = "scheduled"

            # Parse start time
            start_str = comp.get("date", event.get("date", ""))
            start_time = (
                datetime.fromisoformat(start_str.replace("Z", "+00:00"))
                if start_str
                else datetime.now(timezone.utc)
            )

            # Venue
            venue = comp.get("venue", {}).get("fullName", "")

            # Quarter/clock for live games
            quarter = None
            clock = None
            if status in ("live", "halftime"):
                status_detail = event.get("status", {})
                quarter = status_detail.get("period", None)
                clock = status_detail.get("displayClock", None)

            # Upsert into PG
            stmt = (
                pg_insert(Game)
                .values(
                    id=game_id,
                    home_team=home_team,
                    away_team=away_team,
                    status=status,
                    home_score=home_score,
                    away_score=away_score,
                    quarter=quarter,
                    clock=clock,
                    start_time=start_time,
                    venue=venue,
                )
                .on_conflict_do_update(
                    index_elements=[Game.id],
                    set_={
                        "status": status,
                        "home_score": home_score,
                        "away_score": away_score,
                        "quarter": quarter,
                        "clock": clock,
                        "venue": venue,
                        # ESPN moves games; the stored time follows.
                        "start_time": start_time,
                    },
                )
            )
            await session.execute(stmt)

            rows.append(
                {
                    "id": game_id,
                    "home_team": home_team,
                    "away_team": away_team,
                    "home_score": home_score,
                    "away_score": away_score,
                    "status": status,
                    "quarter": quarter,
                    "clock": clock,
                    "start_time": start_time.isoformat(),
                    "venue": venue,
                    "updated_at": None,
                }
            )
        except Exception as e:
            logger.warning("games.espn_parse_error", event_id=event.get("id"), error=str(e))
            continue

    if rows:
        await session.commit()
        logger.info("games.espn_upserted", date=target.isoformat(), count=len(rows))

    return rows


def _game_to_dict(game: Game) -> dict:
    d = {
        "id": game.id,
        "home_team": game.home_team,
        "away_team": game.away_team,
        "home_score": game.home_score,
        "away_score": game.away_score,
        "status": game.status,
        "quarter": game.quarter,
        "clock": game.clock,
        "start_time": game.start_time.isoformat() if game.start_time else None,
        "venue": game.venue,
        "updated_at": game.updated_at.isoformat() if game.updated_at else None,
    }
    # Add full team names if relationships are loaded
    if hasattr(game, "home_team_ref") and game.home_team_ref:
        d["home_team_full"] = game.home_team_ref.name
    if hasattr(game, "away_team_ref") and game.away_team_ref:
        d["away_team_full"] = game.away_team_ref.name
    return d


SCHEDULE_DAYS = 8  # today and the next seven
SCHEDULE_REFRESH_SECONDS = 3600


async def refresh_schedule(session_factory, today: date, days: int = SCHEDULE_DAYS) -> int:
    """Re-read today and the coming days from ESPN, so a game ESPN moved or added is right
    before its day (a stored future day is otherwise never re-read). The games stored."""
    stored = 0
    for offset in range(days):
        async with session_factory() as session:
            stored += len(await _fetch_and_upsert_espn(session, today + timedelta(days=offset)))
    return stored


async def run_schedule_refresh() -> None:
    """At startup and then every hour, refresh the coming week's games. A failure is logged and
    the next hour tries again."""
    while True:
        try:
            stored = await refresh_schedule(get_session_factory(), eastern_today())
            logger.info("games.schedule_refreshed", games=stored)
        except Exception as e:
            logger.warning("games.schedule_refresh_failed", error=str(e))
        await asyncio.sleep(SCHEDULE_REFRESH_SECONDS)
