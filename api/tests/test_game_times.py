"""The coming week's games are re-read from ESPN every hour (game_service.refresh_schedule).

Real captures (tests/fixtures/README.md), recorded 2026-11-27: ESPN's scoreboard for
2026-11-29 (ten games) and for 2026-12-04 (two NBA Cup quarterfinals with no teams yet). The
end-to-end behavior on PostgreSQL is in tests/integration/test_game_times.py.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.db.models import Game, Team
from src.services import game_service
from src.services.team_mapping import from_espn_abbrev

FIX = Path(__file__).parent / "fixtures"
SUNDAY = json.loads((FIX / "espn_scoreboard_20261129_20261127.json").read_text())
CUP_PLACEHOLDERS = json.loads((FIX / "espn_scoreboard_20261204_20261127.json").read_text())


@pytest.fixture
async def factory(engine):
    """A session factory whose teams are the ones in Sunday's capture."""
    make = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    teams = {
        from_espn_abbrev(c["team"]["abbreviation"]): c["team"]["displayName"]
        for e in SUNDAY["events"]
        for c in e["competitions"][0]["competitors"]
    }
    async with make() as s:
        s.add_all(Team(abbrev=a, name=n) for a, n in teams.items())
        await s.commit()
    return make


async def test_the_refresh_stores_each_days_games_and_skips_games_without_teams(factory):
    pages = {"20261129": SUNDAY, "20261204": CUP_PLACEHOLDERS}

    async def scoreboard(date_param):
        return pages.get(date_param, {})

    with (
        patch.object(game_service.espn_client, "get_scoreboard", AsyncMock(side_effect=scoreboard)),
        patch.object(game_service, "cache_game_list", AsyncMock()),
    ):
        stored = await game_service.refresh_schedule(factory, date(2026, 11, 27), days=8)
    async with factory() as s:
        ids = set((await s.execute(select(Game.id))).scalars())
    assert ids == {e["id"] for e in SUNDAY["events"]}
    assert stored == len(SUNDAY["events"])


async def test_the_refresh_runs_at_startup_then_hourly_and_survives_a_failure(monkeypatch):
    calls, logged, sleeps = [], [], []

    async def refresh(session_factory, today):
        calls.append(today)
        if len(calls) == 1:
            raise RuntimeError("ESPN unreachable")
        return 10

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(game_service, "refresh_schedule", refresh)
    monkeypatch.setattr(game_service, "get_session_factory", lambda: object())
    monkeypatch.setattr(game_service.asyncio, "sleep", sleep)
    monkeypatch.setattr(game_service.logger, "warning", lambda e, **kw: logged.append(e))
    monkeypatch.setattr(
        game_service.logger, "info", lambda e, **kw: logged.append((e, kw.get("games")))
    )
    with pytest.raises(asyncio.CancelledError):
        await game_service.run_schedule_refresh()
    assert len(calls) == 2
    assert logged == ["games.schedule_refresh_failed", ("games.schedule_refreshed", 10)]
    assert sleeps == [game_service.SCHEDULE_REFRESH_SECONDS] * 2
