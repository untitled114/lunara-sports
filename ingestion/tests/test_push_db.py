"""A recorded NBA game (LAL @ HOU, 2026-11-30) through the push feed and the sink, on PostgreSQL.

The messages and ESPN's own summaries of the same game are real recordings, in
tests/fixtures/push. Needs TEST_DATABASE_URL (see test_reconcile_db.py); skipped without it.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import asyncpg
import pytest
import pytest_asyncio
import structlog

from src.collectors.playbyplay import PlayByPlayCollector
from src.push.feed import PushFeed
from src.sinks.postgres import TOPIC_PLAYS, TOPIC_SCOREBOARD, PostgresSink
from tests.push_replay import RECORDED, SUMMARIES

from .test_reconcile_db import DSN, conn  # noqa: F401

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set"),
]

GAME = "401910064"
PUSH = RECORDED[GAME]
SUMMARIES = SUMMARIES[GAME]
FIELDS = (
    "sequence_number, quarter, clock, event_type, description, team, home_score, away_score,"
    " espn_order, scoring_play, score_value"
)
KEYS = [f.strip() for f in FIELDS.split(",")]


class Quiet:
    """A connection with no messages of its own: the test plays the recording itself."""

    def silence(self) -> float:
        return 0.0

    async def resync(self, game: str) -> None:
        pass

    async def aclose(self) -> None:
        pass


@pytest_asyncio.fixture
async def sink(conn):  # noqa: F811
    s = PostgresSink(DSN)
    await s.connect()
    s.produce(
        TOPIC_SCOREBOARD,
        GAME,
        {
            "game_id": GAME,
            "home_team": "HOU",
            "away_team": "LAL",
            "status": "live",
            "home_score": 0,
            "away_score": 0,
            "quarter": 1,
            "clock": "12:00",
            "start_time": "2026-12-01T00:30:00Z",
            "venue": "Toyota Center",
        },
    )
    await s.flush()
    yield s
    await s.close()


def _feed(sink) -> PushFeed:
    feed = PushFeed(Quiet(), sink, settings=None, http=AsyncMock(), mode="on")
    feed.set_live({GAME})
    return feed


def _replay(feed: PushFeed, upto: int | None = None) -> None:
    data = json.loads(json.dumps(PUSH["checkpoint"]["data"]))
    feed.on_checkpoint(GAME, PUSH["checkpoint"]["mid"], data)
    for m in PUSH["messages"][:upto]:
        if m["op"] == "I":
            feed.on_idle(GAME, m["mid"])
        else:
            feed.on_patch(GAME, m["mid"], m["ops"])


async def _rows(conn) -> dict[str, tuple]:  # noqa: F811
    rows = await conn.fetch(f"SELECT espn_play_id, {FIELDS} FROM plays WHERE game_id=$1", GAME)
    return {r["espn_play_id"]: tuple(r[k] for k in KEYS) for r in rows}


def _final_plays() -> list[dict]:
    return PlayByPlayCollector(None, None, GAME, AsyncMock()).changed_plays(SUMMARIES[-1])


async def test_a_pushed_game_ends_as_espns_final_list(sink, conn):  # noqa: F811
    _replay(_feed(sink))
    await sink.flush()
    await sink.reconcile(GAME, _final_plays())
    final = {p["play_id"]: tuple(p[k] for k in KEYS) for p in _final_plays()}
    assert await _rows(conn) == final


async def test_the_push_alone_already_stores_what_espns_last_summary_says(sink, conn):  # noqa: F811
    """Before any reconcile: the plays of ESPN's final summary and no other, field for field."""
    _replay(_feed(sink))
    await sink.flush()
    final = {p["play_id"]: tuple(p[k] for k in KEYS) for p in _final_plays()}
    assert await _rows(conn) == final


async def test_an_older_poll_never_overwrites_what_the_push_stored(sink, conn):  # noqa: F811
    feed = _feed(sink)
    _replay(feed)
    await sink.flush()
    before = await _rows(conn)
    poll = PlayByPlayCollector(
        None, sink, game_id=GAME, http=AsyncMock(), gate=lambda play: feed.accepts(GAME, play)
    )
    for summary in SUMMARIES[:-1]:  # the three taken during the game: behind what is stored
        poll.collect = AsyncMock(side_effect=lambda s=summary: poll.changed_plays(s))
        await poll.poll()
        await sink.flush()
        assert await _rows(conn) == before


async def test_without_the_gate_the_older_poll_would_overwrite(sink, conn):  # noqa: F811
    """What the gate is for: the same poll with no gate puts older fields back."""
    _replay(_feed(sink))
    await sink.flush()
    before = await _rows(conn)
    poll = PlayByPlayCollector(None, sink, game_id=GAME, http=AsyncMock())
    poll.collect = AsyncMock(side_effect=lambda: poll.changed_plays(SUMMARIES[0]))
    await poll.poll()
    await sink.flush()
    assert await _rows(conn) != before


async def test_restarting_mid_game_changes_nothing_and_doubles_nothing(sink, conn):  # noqa: F811
    _replay(_feed(sink), upto=300)
    await sink.flush()
    first = await _rows(conn)
    again = _feed(sink)
    _replay(again, upto=300)
    await sink.flush()
    assert await _rows(conn) == first
    assert await conn.fetchval("SELECT count(*) FROM plays WHERE game_id=$1", GAME) == len(first)


async def test_the_feed_writes_by_itself(sink, conn):  # noqa: F811
    feed = _feed(sink)
    worker = asyncio.create_task(feed.flush_worker())
    _replay(feed, upto=60)
    for _ in range(200):
        await asyncio.sleep(0.02)
        if len(await _rows(conn)) >= len(feed.document(GAME).play_ids()):
            break
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    assert set(await _rows(conn)) >= set(feed.document(GAME).play_ids())


async def test_a_loss_in_the_middle_of_a_game_ends_as_espns_final_list(sink, conn):  # noqa: F811
    """The connection is lost for a while and the poll stores its older plays, then the push
    comes back with everything it has, so nothing older stays."""
    feed = _feed(sink)
    poll = PlayByPlayCollector(
        None, sink, game_id=GAME, http=AsyncMock(), gate=lambda play: feed.accepts(GAME, play)
    )
    for part, summary in ((200, SUMMARIES[0]), (350, SUMMARIES[1]), (None, SUMMARIES[2])):
        _replay(feed, upto=part)
        feed.on_drop()
        poll.collect = AsyncMock(side_effect=lambda s=summary: poll.changed_plays(s))
        await poll.poll()
        await sink.flush()
        _replay(feed, upto=part)
        await sink.flush()
    rows = await _rows(conn)
    final = {p["play_id"]: tuple(p[k] for k in KEYS) for p in _final_plays()}
    assert {k: rows.get(k) for k in final} == final


def _go_on(feed: PushFeed, start: int, upto: int | None = None) -> None:
    for m in PUSH["messages"][start:upto]:
        if m["op"] == "I":
            feed.on_idle(GAME, m["mid"])
        else:
            feed.on_patch(GAME, m["mid"], m["ops"])


async def _stamped(conn) -> dict[str, tuple]:  # noqa: F811
    rows = await conn.fetch(
        f"SELECT espn_play_id, {FIELDS}, player_name, created_at, updated_at FROM plays"
        " WHERE game_id=$1",
        GAME,
    )
    return {
        r["espn_play_id"]: (
            tuple(r[k] for k in KEYS) + (r["player_name"],),
            r["created_at"],
            r["updated_at"],
        )
        for r in rows
    }


async def test_a_row_says_when_it_last_changed_and_only_then(sink, conn):  # noqa: F811
    feed = _feed(sink)
    _replay(feed, upto=100)
    await sink.flush()
    first = await _stamped(conn)
    assert first and all(made == changed for _, made, changed in first.values())
    _go_on(feed, 100)
    await sink.flush()
    after = await _stamped(conn)
    kept = first.keys() & after.keys()
    corrected = {k for k in kept if first[k][0] != after[k][0]}
    assert corrected and corrected != kept
    assert {k for k in kept if after[k][2] > first[k][2]} == corrected
    assert all(after[k][1] == first[k][1] for k in kept)  # when it was made does not move


async def test_storing_the_whole_copy_again_is_no_change(sink, conn):  # noqa: F811
    """As after every new checkpoint: the push stores everything it has."""
    feed = _feed(sink)
    _replay(feed)
    await sink.flush()
    first = await _stamped(conn)
    checkpoint = json.loads(json.dumps(feed.document(GAME)._doc))
    feed.on_checkpoint(GAME, PUSH["messages"][-1]["mid"] + 1, checkpoint)
    assert sink.pending == len(checkpoint["plays"])
    await sink.flush()
    assert await _stamped(conn) == first


async def test_the_migration_applies_to_a_database_that_has_it(sink, conn):  # noqa: F811
    _replay(_feed(sink), upto=60)
    await sink.flush()
    first = await _stamped(conn)
    path = "storage/postgres/migrations/018_plays_updated_at.sql"
    await conn.execute((Path(__file__).resolve().parents[2] / path).read_text())
    assert await _stamped(conn) == first


# -- taking a play back ---------------------------------------------------------------------------


async def _ids(conn) -> set[str]:  # noqa: F811
    rows = await conn.fetch("SELECT espn_play_id FROM plays WHERE game_id=$1", GAME)
    return {r["espn_play_id"] for r in rows}


async def _stored(sink) -> list[dict]:
    plays = _final_plays()
    for play in plays:
        sink.produce(TOPIC_PLAYS, GAME, play)
    await sink.flush()
    return plays


async def test_a_play_taken_back_is_gone_and_no_other(sink, conn):  # noqa: F811
    plays = await _stored(sink)
    taken = [plays[100]["play_id"], plays[101]["play_id"]]
    sink.retract(GAME, taken)
    sink.retract("401910065", [plays[102]["play_id"]])  # another game's play of that id: none
    assert sink.pending == 3
    await sink.flush()
    assert sink.pending == 0
    assert await _ids(conn) == {p["play_id"] for p in plays} - set(taken)


async def test_a_play_someone_reacted_to_is_never_taken_back(sink, conn):  # noqa: F811
    plays = await _stored(sink)
    play_id = plays[100]["play_id"]
    row = await conn.fetchval("SELECT id FROM plays WHERE espn_play_id=$1", play_id)
    user = uuid.uuid4()
    await conn.execute("INSERT INTO users (id, username) VALUES ($1, 'fan')", user)
    await conn.execute(
        "INSERT INTO reactions (user_id, play_id, emoji) VALUES ($1, $2, 'fire')", user, row
    )
    sink.retract(GAME, [play_id, plays[101]["play_id"]])
    with structlog.testing.capture_logs() as logs:
        await sink.flush()
    assert logs == []  # not a refused write: it was never tried
    assert await _ids(conn) == {p["play_id"] for p in plays} - {plays[101]["play_id"]}


async def test_the_last_word_wins_within_one_write(sink, conn):  # noqa: F811
    first, second, *_ = _final_plays()
    sink.produce(TOPIC_PLAYS, GAME, first)
    sink.retract(GAME, [first["play_id"]])
    sink.produce(TOPIC_PLAYS, GAME, second)
    sink.retract(GAME, [second["play_id"]])
    sink.produce(TOPIC_PLAYS, GAME, second)
    await sink.flush()
    assert await _ids(conn) == {second["play_id"]}


async def test_the_last_word_wins_after_a_write_that_failed(sink, conn):  # noqa: F811
    first, second, *_ = _final_plays()
    sink.produce(TOPIC_PLAYS, GAME, second)
    await sink.flush()
    await sink._pool.close()  # the connection is gone: what follows waits in the buffer
    sink.produce(TOPIC_PLAYS, GAME, first)
    sink.retract(GAME, [second["play_id"]])
    await sink.flush()
    assert sink.pending == 2
    sink.retract(GAME, [first["play_id"]])
    sink.produce(TOPIC_PLAYS, GAME, second)
    await sink.connect()
    await sink.flush()
    assert await _ids(conn) == {second["play_id"]}


async def test_the_last_word_wins_when_it_comes_during_the_write_that_fails(sink, conn):  # noqa: F811
    first, second, *_ = _final_plays()
    sink.produce(TOPIC_PLAYS, GAME, second)
    await sink.flush()
    sink.produce(TOPIC_PLAYS, GAME, first)
    sink.retract(GAME, [second["play_id"]])
    pool = sink._pool

    class Failing:
        def acquire(self, timeout=None):  # the snapshot is out; these come while it fails
            sink.retract(GAME, [first["play_id"]])
            sink.produce(TOPIC_PLAYS, GAME, second)
            raise asyncpg.InterfaceError("the connection was lost")

    sink._pool = Failing()
    await sink.flush()
    sink._pool = pool
    await sink.flush()
    assert await _ids(conn) == {second["play_id"]}
