"""The poller's messages for corrections and take-backs (the same on a real PostgreSQL:
tests/integration/test_play_corrections.py).

The plays are ESPN's push of LAL @ HOU, 2026-11-30, as it told the sink message by message."""

from __future__ import annotations

import asyncio
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from src.db.models import Play
from src.ws import play_poller

GAME = "401910064"
STEPS = json.loads(
    gzip.decompress(
        (
            Path(__file__).parents[2] / "tests/integration/fixtures" / f"pushed_{GAME}.json.gz"
        ).read_bytes()
    )
)
STORED = [c.key for c in Play.__table__.columns if c.key in STEPS[0]["plays"][0]]


async def store(factory, step: dict) -> None:
    """As ingestion does: a row changes, and says so, only when a stored field does."""
    async with factory() as session:
        rows = {
            p.espn_play_id: p
            for p in await session.scalars(select(Play).where(Play.game_id == GAME))
        }
        for play in step["plays"]:
            row = rows.get(play["play_id"])
            if row is None:
                row = Play(espn_play_id=play["play_id"])
                session.add(row)
            if any(getattr(row, k) != play[k] for k in STORED):
                for k in STORED:
                    setattr(row, k, play[k])
                row.updated_at = datetime.now(timezone.utc)
        for play_id in step["gone"]:
            await session.delete(rows[play_id])
        await session.commit()


@pytest.fixture
def broadcast(session_factory, monkeypatch):
    monkeypatch.setattr(play_poller, "_rooms", {})
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", 0.0)
    with (
        patch("src.ws.play_poller.get_session_factory", return_value=session_factory),
        patch("src.ws.play_poller.manager") as manager,
    ):
        manager.active_games.return_value = [GAME]
        manager.broadcast = AsyncMock()
        yield manager.broadcast


async def test_what_a_page_holds_is_what_is_stored_after_every_message(session_factory, broadcast):
    await store(session_factory, STEPS[0])
    held = {p["id"]: p for p in await play_poller.get_recent_plays(GAME, limit=500)}
    kinds = set()
    for step in STEPS[1:]:
        await store(session_factory, step)
        broadcast.reset_mock()
        await play_poller.poll_once(session_factory)
        for call in broadcast.await_args_list:
            message = call.args[1]
            kinds.add(message["type"])
            if message["type"] == "play":
                assert message["data"]["id"] not in held
                held[message["data"]["id"]] = message["data"]
            elif message["type"] == "play_update":
                assert {p["id"] for p in message["data"]} <= held.keys()
                held.update({p["id"]: p for p in message["data"]})
            else:
                for row_id in message["data"]["ids"]:
                    del held[row_id]
        async with session_factory() as session:
            rows = (await session.scalars(select(Play).where(Play.game_id == GAME))).all()
            assert held == {p.id: play_poller._play_to_dict(p) for p in rows}
    assert kinds == {"play", "play_update", "play_removed"}
    assert len(held) == 443


async def test_with_nothing_changed_the_comparison_sends_nothing(session_factory, broadcast):
    await store(session_factory, STEPS[0])
    await play_poller.get_recent_plays(GAME, limit=500)
    await play_poller.poll_once(session_factory)
    broadcast.assert_not_called()


async def test_a_game_joined_before_its_first_play_does_not_wait_for_the_comparison(
    session_factory, broadcast, monkeypatch
):
    assert await play_poller.get_recent_plays(GAME, limit=500) == []
    await play_poller.poll_once(session_factory)
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", float("inf"))
    await store(session_factory, STEPS[0])
    await play_poller.poll_once(session_factory)
    assert [c.args[1]["type"] for c in broadcast.await_args_list] == ["play"] * 326


class _Paused:
    """A session that stops after its history query (the first or second) until told to go on."""

    def __init__(self, session, reached: asyncio.Event, go: asyncio.Event, at: int = 2) -> None:
        self._session, self._reached, self._go, self._at = session, reached, go, at

    async def __aenter__(self):
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._session.__aexit__(*exc)

    async def execute(self, query):
        result = await self._session.execute(query)
        self._at -= 1
        if self._at == 0:
            self._reached.set()
            await self._go.wait()
        return result


async def test_two_first_joiners_at_once(session_factory, broadcast):
    """One's history is read, plays come and go, another's history makes the room: what the first
    lacks is sent, and what only they hold is taken out."""
    n = next(i for i, s in enumerate(STEPS) if s["gone"])
    for step in STEPS[:n]:
        await store(session_factory, step)
    reached, go = asyncio.Event(), asyncio.Event()
    with patch(
        "src.ws.play_poller.get_session_factory",
        return_value=lambda: _Paused(session_factory(), reached, go),
    ):
        slow = asyncio.create_task(play_poller.get_recent_plays(GAME, limit=500))
        await reached.wait()
    for step in STEPS[n : n + 6]:
        await store(session_factory, step)
    quick = {p["id"] for p in await play_poller.get_recent_plays(GAME, limit=500)}
    go.set()
    page = {p["id"] for p in await slow}
    assert page - quick and quick - page
    await play_poller.poll_once(session_factory)
    for call in broadcast.await_args_list:
        data = call.args[1]["data"]
        if call.args[1]["type"] == "play":
            page.add(data["id"])
        elif call.args[1]["type"] == "play_removed":
            page -= set(data["ids"])
    assert page == quick


async def test_a_room_that_emptied_during_a_joiners_history_is_not_made_again(
    session_factory, broadcast
):
    await store(session_factory, STEPS[0])
    await play_poller.get_recent_plays(GAME, limit=500)
    reached, go = asyncio.Event(), asyncio.Event()
    with patch(
        "src.ws.play_poller.get_session_factory",
        return_value=lambda: _Paused(session_factory(), reached, go, at=1),
    ):
        joining = asyncio.create_task(play_poller.get_recent_plays(GAME, limit=500))
        await reached.wait()
    play_poller.forget_room(GAME)
    go.set()
    assert len(await joining) == 326
    assert GAME not in play_poller._rooms


async def test_a_row_without_stamps_is_still_a_play():
    play = Play(id=2, game_id=GAME, sequence_number=1, quarter=1)
    assert play_poller._play_to_dict(play)["updated_at"] is None
