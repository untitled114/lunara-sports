"""Game start times follow ESPN on a real Postgres.

ESPN moves games (MIA @ CLE on 2026-11-29 went from 6:00 PM to 3:30 PM ET); every writer of
`games` must take the new time, and upcoming days are re-read from ESPN so a stored future
game is corrected before its day. Captures (api/tests/fixtures/README.md): ESPN's scoreboards
for 2026-11-29 and 2026-12-04 (NBA Cup quarterfinal placeholders with no teams yet) and the
production API's stored MIA @ CLE row, all recorded 2026-11-27.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from api_src.db.models import Game
from api_src.services import game_service, scoreboard_poller
from ingestion_src.sinks.postgres import TOPIC_SCOREBOARD, PostgresSink
from sqlalchemy import select

from tests.integration.conftest import DSN, requires_db

pytestmark = [requires_db, pytest.mark.asyncio]

FIX = Path(__file__).parents[2] / "api/tests/fixtures"
SUNDAY = json.loads((FIX / "espn_scoreboard_20261129_20261127.json").read_text())
CUP_PLACEHOLDERS = json.loads(
    (FIX / "espn_scoreboard_20261204_20261127.json").read_text()
)
STORED = json.loads((FIX / "lunara_game_401910054_20261127.json").read_text())
ESPN_MIA_CLE = next(e for e in SUNDAY["events"] if e["id"] == STORED["id"])


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


ESPN_TIME = _utc(ESPN_MIA_CLE["competitions"][0]["date"])
STORED_TIME = _utc(STORED["start_time"])


async def _store_the_old_row(session_factory):
    async with session_factory() as s:
        s.add(
            Game(
                id=STORED["id"],
                home_team=STORED["home_team"],
                away_team=STORED["away_team"],
                status=STORED["status"],
                home_score=0,
                away_score=0,
                start_time=STORED_TIME,
                venue=STORED["venue"],
            )
        )
        await s.commit()


async def _stored_time(session_factory, game_id: str) -> datetime | None:
    async with session_factory() as s:
        return await s.scalar(select(Game.start_time).where(Game.id == game_id))


def test_the_captures_show_the_move():
    assert STORED_TIME != ESPN_TIME


@pytest_asyncio.fixture
async def sink(db):
    s = PostgresSink(DSN)
    await s.connect()
    yield s
    await s.close()


async def test_the_ingestion_sink_takes_espns_new_time(db, sink, session_factory):
    await _store_the_old_row(session_factory)
    sink.produce(
        TOPIC_SCOREBOARD,
        STORED["id"],
        {
            "game_id": STORED["id"],
            "home_team": STORED["home_team"],
            "away_team": STORED["away_team"],
            "status": STORED["status"],
            "home_score": 0,
            "away_score": 0,
            "quarter": None,
            "clock": None,
            "start_time": ESPN_MIA_CLE["competitions"][0]["date"],
            "venue": STORED["venue"],
        },
    )
    await sink.flush()
    assert await _stored_time(session_factory, STORED["id"]) == ESPN_TIME


async def test_the_api_day_fetch_takes_espns_new_time(session_factory):
    await _store_the_old_row(session_factory)
    with patch.object(
        game_service.espn_client, "get_scoreboard", AsyncMock(return_value=SUNDAY)
    ):
        async with session_factory() as s:
            await game_service._fetch_and_upsert_espn(s, date(2026, 11, 29))
            await s.commit()
    assert await _stored_time(session_factory, STORED["id"]) == ESPN_TIME


async def test_the_scoreboard_poller_takes_espns_new_time(session_factory):
    await _store_the_old_row(session_factory)
    with (
        patch.object(
            scoreboard_poller.espn_client,
            "get_scoreboard",
            AsyncMock(return_value=SUNDAY),
        ),
        patch.object(
            scoreboard_poller, "_eastern_today", return_value=date(2026, 11, 29)
        ),
        patch.object(
            scoreboard_poller, "get_session_factory", return_value=session_factory
        ),
        patch.object(scoreboard_poller, "cache_game_list", AsyncMock()),
        patch.object(scoreboard_poller, "cache_game_state", AsyncMock()),
        patch.object(scoreboard_poller.manager, "broadcast", AsyncMock()),
    ):
        await scoreboard_poller._poll_scoreboard()
    assert await _stored_time(session_factory, STORED["id"]) == ESPN_TIME


async def test_the_schedule_refresh_fixes_upcoming_days_and_skips_games_without_teams(
    session_factory,
):
    await _store_the_old_row(session_factory)
    pages = {"20261129": SUNDAY, "20261204": CUP_PLACEHOLDERS}

    async def scoreboard(date_param):
        return pages.get(date_param, {})

    with patch.object(
        game_service.espn_client, "get_scoreboard", AsyncMock(side_effect=scoreboard)
    ):
        stored = await game_service.refresh_schedule(
            session_factory, date(2026, 11, 27), days=8
        )

    assert await _stored_time(session_factory, STORED["id"]) == ESPN_TIME
    async with session_factory() as s:
        ids = set((await s.execute(select(Game.id))).scalars())
    sunday_ids = {e["id"] for e in SUNDAY["events"]}
    placeholder_ids = {e["id"] for e in CUP_PLACEHOLDERS["events"]}
    assert sunday_ids <= ids and not placeholder_ids & ids
    assert stored == len(sunday_ids)
