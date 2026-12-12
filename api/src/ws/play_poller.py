"""Background poller that watches PostgreSQL for changed plays and broadcasts via WebSocket.

Runs as an asyncio background task during the API lifespan. For each game with active WebSocket
subscribers it keeps what it sent (row id and when the row last changed) and sends the difference
to what is stored: a new row as ``play``, changed rows as one ``play_update`` (ESPN corrects and
renumbers plays after posting them), rows that are gone as ``play_removed``. Each cycle reads the
rows that changed lately; once a second the whole game is compared, which finds what is gone and
whatever was committed too late to be seen as recent. Ingestion writes plays straight to Postgres,
so this poll is the sole play-broadcast path.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..db.models import Play
from ..db.session import get_session_factory
from ..metrics import espn_polls_total
from .live_feed import manager

logger = structlog.get_logger(__name__)

POLL_INTERVAL = 0.25  # seconds - the only path from a new DB play to WebSocket clients
CHECK_INTERVAL = 1.0  # seconds - between two comparisons of a whole game
OVERLAP = timedelta(seconds=5)  # how far back a cycle looks: a row's stamp is older than its commit
ERROR_LOG_WINDOW = 60.0  # seconds - at most one ws.poller_error per window (PG down)


@dataclass
class Room:
    """What the people watching a game hold."""

    sent: dict[int, datetime] = field(default_factory=dict)  # everyone has: row id -> updated_at
    held: set[int] = field(default_factory=set)  # rows anyone may have, from a history or sent
    newest: datetime | None = None
    checked: float = float("-inf")

    def note(self, rows: Iterable[tuple[int, datetime]]) -> None:
        for row_id, at in rows:
            self.sent[row_id] = at
            self.held.add(row_id)
            self.newest = at if self.newest is None else max(self.newest, at)

    def lower_to(self, versions: dict[int, datetime]) -> None:
        """Count as sent only what someone with these rows holds too."""
        self.sent = {i: min(at, versions[i]) for i, at in self.sent.items() if i in versions}


# The games being watched, each from its first joiner's history on
_rooms: dict[str, Room] = {}


def forget_room(game_id: str) -> None:
    """Drop a game once its room empties, so a later first joiner starts from that
    joiner's history instead of replaying everything since."""
    _rooms.pop(game_id, None)


manager.on_room_emptied(forget_room)


def _play_to_dict(play: Play) -> dict:
    return {
        "id": play.id,
        "game_id": play.game_id,
        "sequence_number": play.sequence_number,
        "quarter": play.quarter,
        "clock": play.clock,
        "event_type": play.event_type,
        "description": play.description,
        "team": play.team,
        "player_name": play.player_name,
        "home_score": play.home_score,
        "away_score": play.away_score,
        "espn_play_id": play.espn_play_id,
        "espn_order": play.espn_order,
        "scoring_play": play.scoring_play,
        "score_value": play.score_value,
        "created_at": play.created_at.isoformat() if play.created_at else None,
        "updated_at": play.updated_at.isoformat() if play.updated_at else None,
    }


async def poll_once(session_factory: async_sessionmaker[AsyncSession] | None) -> None:
    """Run one poll cycle: broadcast new plays for games that have WebSocket subscribers."""
    espn_polls_total.labels(collector="play_poller").inc()
    active_games = manager.active_games()
    if not active_games:
        return

    if session_factory is None:
        return

    async with session_factory() as session:
        for game_id in active_games:
            # No room yet: the first joiner's history query hasn't made it. Polling from nothing
            # here would replay the whole game (2026-11-10: 451 plays after a restart).
            room = _rooms.get(game_id)
            if room is not None:
                await _send_difference(session, game_id, room)


async def _send_difference(session: AsyncSession, game_id: str, room: Room) -> None:
    now = time.monotonic()
    whole = now - room.checked >= CHECK_INTERVAL
    query = _versions(game_id)
    if whole:
        room.checked = now
    elif room.newest is not None:
        query = query.where(Play.updated_at > room.newest - OVERLAP)
    stored = dict((await session.execute(query)).all())
    gone = sorted(room.held - stored.keys()) if whole else []
    ids = [row_id for row_id, at in stored.items() if room.sent.get(row_id) != at]
    if not (gone or ids):
        return
    changed = (await session.scalars(select(Play).where(Play.id.in_(ids)).order_by(Play.id))).all()
    updated = [p for p in changed if p.id in room.sent]
    new = [p for p in changed if p.id not in room.sent]

    # Updates before new plays: a new play takes its place among plays already renumbered.
    if gone:
        room.held -= set(gone)  # before sending: who joins meanwhile may hold one again
        for row_id in gone:
            room.sent.pop(row_id, None)
        await manager.broadcast(game_id, {"type": "play_removed", "data": {"ids": gone}})
    if updated:
        data = [_play_to_dict(p) for p in updated]
        await manager.broadcast(game_id, {"type": "play_update", "data": data})
    for play in new:
        await manager.broadcast(game_id, {"type": "play", "data": _play_to_dict(play)})
    room.note((p.id, p.updated_at) for p in changed)
    logger.debug(
        "ws.polled_plays",
        game_id=game_id,
        new_plays=len(new),
        updated=len(updated),
        removed=len(gone),
    )


def _versions(game_id: str):
    return select(Play.id, Play.updated_at).where(Play.game_id == game_id)


async def _poll_once() -> None:
    """One cycle against the app's session factory (resolved each cycle; set in lifespan)."""
    await poll_once(get_session_factory())


async def run_play_poller() -> None:
    """Run the play poller loop indefinitely."""
    logger.info("ws.poller_started", interval=POLL_INTERVAL)
    last_logged: float | None = None
    suppressed = 0
    while True:
        try:
            await _poll_once()
        except Exception as e:
            # 4 cycles/s against a down Postgres would flood the log.
            now = time.monotonic()
            if last_logged is None or now - last_logged >= ERROR_LOG_WINDOW:
                logger.warning("ws.poller_error", error=str(e), suppressed=suppressed)
                last_logged, suppressed = now, 0
            else:
                suppressed += 1
        await asyncio.sleep(POLL_INTERVAL)


async def get_recent_plays(game_id: str, limit: int = 50) -> list[dict]:
    """Fetch recent plays from PG for initial WebSocket payload."""
    factory = get_session_factory()
    if factory is None:
        return []

    async with factory() as session:
        # A game's FIRST joiner starts its room at the plays stored now, and the poller waits for
        # it, so the history is never re-broadcast. A later joiner must not change it: plays
        # committed since the poller's last cycle would never reach the clients already here.
        # Two first joiners at once (everyone, after a restart): the room counts only what both
        # hold. Read before the history: a play committed in between is sent again, never left out.
        versions: dict[int, datetime] | None = None
        if game_id not in _rooms:
            versions = dict((await session.execute(_versions(game_id))).all())
        stmt = (
            select(Play)
            .where(Play.game_id == game_id)
            .order_by(Play.espn_order.desc().nulls_first(), Play.sequence_number.desc())
            .limit(limit)
        )
        result = await session.execute(stmt)
        plays = list(reversed(result.scalars().all()))
        if versions is not None:
            if game_id in _rooms:
                _rooms[game_id].lower_to(versions)
            else:
                _rooms[game_id] = Room()
                _rooms[game_id].note(versions.items())
        if game_id in _rooms:
            _rooms[game_id].held.update(p.id for p in plays)

        return [_play_to_dict(p) for p in plays]
