"""Corrections and take-backs reach the people watching, on a real PostgreSQL.

The plays are ESPN's push of two games of 2026-11-30 (LAL @ HOU and BOS @ DAL) as the push feed
told the sink, message by message (fixtures/pushed_*.json.gz, see ingestion/tests/push_steps.py);
the games are the production API's rows. ``Page`` keeps what a page keeps: after every step it
must hold exactly the stored plays.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from datetime import timedelta
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from api_src.ws import play_poller
from api_src.ws.live_feed import manager
from ingestion_src.sinks.postgres import TOPIC_PLAYS, TOPIC_SCOREBOARD, PostgresSink

from tests.integration.conftest import DSN, requires_db

pytestmark = [requires_db, pytest.mark.asyncio]

FIX = Path(__file__).parent / "fixtures"
GAME, OTHER = "401910065", "401910064"
STEPS = {
    g: json.loads(gzip.decompress((FIX / f"pushed_{g}.json.gz").read_bytes()))
    for g in (GAME, OTHER)
}
GAMES = json.loads((FIX / "lunara_games_20261130.json").read_text())
NEVER = float("inf")


class Page:
    """What one page holds: the history it got on joining, and every message after."""

    def __init__(self, history: list[dict], alone: bool = True) -> None:
        self.plays = {p["id"]: p for p in history}
        self.kinds: list[str] = []
        self.alone = alone  # nobody else here could hold a play this page does not

    def take(self, message: dict) -> None:
        kind, data = message["type"], message["data"]
        self.kinds.append(kind)
        if kind == "play":
            assert data["id"] not in self.plays, "a play it has, sent as a new one"
            self.plays[data["id"]] = data
        elif kind == "play_update":
            assert data and {p["id"] for p in data} <= self.plays.keys()
            self.plays.update({p["id"]: p for p in data})
        elif kind == "play_removed":
            assert data["ids"] and (
                not self.alone or set(data["ids"]) <= self.plays.keys()
            )
            for row in data["ids"]:
                self.plays.pop(row, None)
        else:
            raise AssertionError(kind)


class Watching:
    """The poller's world: the games being watched and the pages watching them."""

    def __init__(self, session_factory) -> None:
        self.factory = session_factory
        self.pages: dict[str, list[Page]] = {}

    async def join(self, game: str) -> Page:
        page = Page(await play_poller.get_recent_plays(game, limit=500))
        self.pages.setdefault(game, []).append(page)
        return page

    async def broadcast(self, game: str, message: dict) -> None:
        for page in self.pages[game]:
            page.take(json.loads(json.dumps(message)))

    async def cycle(self) -> list[str]:
        """One poll; the kinds of message the first game's first page got in it."""
        page = next(iter(self.pages.values()))[0]
        page.kinds.clear()
        await play_poller.poll_once(self.factory)
        return list(page.kinds)


@pytest.fixture
def watching(monkeypatch, session_factory):
    w = Watching(session_factory)
    monkeypatch.setattr(play_poller, "_rooms", {})
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", 0.0)
    monkeypatch.setattr(play_poller, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(manager, "active_games", lambda: list(w.pages))
    monkeypatch.setattr(manager, "broadcast", w.broadcast)
    return w


@pytest_asyncio.fixture
async def sink(db):
    s = PostgresSink(DSN)
    await s.connect()
    for game in GAMES:
        s.produce(TOPIC_SCOREBOARD, game["id"], {**game, "game_id": game["id"]})
    await s.flush()
    yield s
    await s.close()


async def store(sink: PostgresSink, step: dict, game: str = GAME) -> None:
    for play in step["plays"]:
        sink.produce(TOPIC_PLAYS, game, play)
    if step["gone"]:
        sink.retract(game, step["gone"])
    await sink.flush()


async def stored(session_factory, game: str = GAME) -> dict[int, dict]:
    async with session_factory() as session:
        rows = await session.scalars(
            play_poller.select(play_poller.Play).where(play_poller.Play.game_id == game)
        )
        return {p.id: play_poller._play_to_dict(p) for p in rows}


def known_before(n: int, game: str = GAME) -> set[str]:
    return {p["play_id"] for step in STEPS[game][:n] for p in step["plays"]}


# The first step (after the checkpoint) with each thing in it.
def first_step(want, start: int = 1) -> int:
    for n in range(start, len(STEPS[GAME])):
        new = {p["play_id"] for p in STEPS[GAME][n]["plays"]}
        if want(new - known_before(n), new & known_before(n), STEPS[GAME][n]["gone"]):
            return n
    raise AssertionError("no such step in the recording")


async def test_a_page_holds_the_stored_plays_after_every_message_of_a_game(
    sink, watching, session_factory
):
    await store(sink, STEPS[GAME][0])
    page = await watching.join(GAME)
    assert page.plays == await stored(session_factory)
    seen: set[str] = set()
    for step in STEPS[GAME][1:]:
        await store(sink, step)
        kinds = await watching.cycle()
        assert kinds.count("play_update") <= 1 and kinds.count("play_removed") <= 1
        assert kinds == sorted(kinds, key=["play_removed", "play_update", "play"].index)
        seen |= set(kinds)
        assert page.plays == await stored(session_factory)
    assert seen == {"play_removed", "play_update", "play"}
    assert (
        len({p["espn_play_id"] for p in page.plays.values()}) == len(page.plays) == 494
    )


async def test_a_correction_is_one_update_and_not_a_new_play(
    sink, watching, session_factory
):
    n = first_step(lambda new, old, gone: old and not new and not gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)
    page = await watching.join(GAME)
    before = dict(page.plays)
    await store(sink, STEPS[GAME][n])
    assert await watching.cycle() == ["play_update"]
    assert page.plays.keys() == before.keys() and page.plays != before
    assert await watching.cycle() == []


async def test_a_renumbering_of_many_plays_is_one_message(
    sink, watching, session_factory
):
    sizes = []
    await store(sink, STEPS[GAME][0])
    page = await watching.join(GAME)
    for step in STEPS[GAME][1:]:
        before = dict(page.plays)
        await store(sink, step)
        kinds = await watching.cycle()
        changed = [
            i for i in before.keys() & page.plays.keys() if before[i] != page.plays[i]
        ]
        sizes.append((len(changed), kinds.count("play_update")))
    assert max(sizes) == (57, 1)


async def test_a_take_back_goes_out_at_the_next_comparison_and_once(
    sink, watching, session_factory, monkeypatch
):
    n = first_step(lambda new, old, gone: gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)
    page = await watching.join(GAME)
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", NEVER)
    await watching.cycle()  # the first cycle compares
    await store(sink, STEPS[GAME][n])
    assert "play_removed" not in await watching.cycle()
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", 0.0)
    assert (await watching.cycle()).count("play_removed") == 1
    assert page.plays == await stored(session_factory)
    assert await watching.cycle() == []


async def test_corrections_and_new_plays_do_not_wait_for_the_comparison(
    sink, watching, session_factory, monkeypatch
):
    n = first_step(lambda new, old, gone: new and old and not gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)
    page = await watching.join(GAME)
    await watching.cycle()
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", NEVER)
    await store(sink, STEPS[GAME][n])
    kinds = await watching.cycle()
    assert kinds[0] == "play_update" and set(kinds[1:]) == {"play"}
    assert page.plays == await stored(session_factory)


async def _late(
    db, sink, watching, monkeypatch, overlap: timedelta
) -> tuple[Page, str]:
    """A play whose transaction began before others were stored and sent, committed after."""
    plays = STEPS[GAME][0]["plays"]
    await store(sink, {"plays": plays[:100], "gone": []})
    page = await watching.join(GAME)
    await watching.cycle()
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", NEVER)
    monkeypatch.setattr(play_poller, "OVERLAP", overlap)
    other = await asyncpg.connect(DSN)
    late = plays[100]
    try:
        transaction = other.transaction()
        await transaction.start()
        await other.execute("SELECT now()")
        await store(sink, {"plays": plays[101:105], "gone": []})
        await watching.cycle()
        await other.execute(
            "INSERT INTO plays (game_id, espn_play_id, sequence_number, quarter, description)"
            " VALUES ($1, $2, $3, $4, $5)",
            GAME,
            late["play_id"],
            late["sequence_number"],
            late["quarter"],
            late["description"],
        )
        await transaction.commit()
    finally:
        await other.close()
    return page, late["play_id"]


async def test_a_play_committed_late_still_goes_out(
    db, sink, watching, session_factory, monkeypatch
):
    page, _ = await _late(db, sink, watching, monkeypatch, timedelta(seconds=5))
    assert await watching.cycle() == ["play"]
    assert page.plays == await stored(session_factory)


async def test_a_play_committed_later_than_the_overlap_goes_out_at_the_comparison(
    db, sink, watching, session_factory, monkeypatch
):
    page, late = await _late(db, sink, watching, monkeypatch, timedelta(0))
    assert await watching.cycle() == []
    monkeypatch.setattr(play_poller, "CHECK_INTERVAL", 0.0)
    assert await watching.cycle() == ["play"]
    assert late in {p["espn_play_id"] for p in page.plays.values()}


async def test_two_games_do_not_mix(sink, watching, session_factory):
    await store(sink, STEPS[GAME][0])
    await store(sink, STEPS[OTHER][0], OTHER)
    first, second = await watching.join(GAME), await watching.join(OTHER)
    for a, b in zip(STEPS[GAME][1:60], STEPS[OTHER][1:60], strict=True):
        await store(sink, a)
        await store(sink, b, OTHER)
        await watching.cycle()
    assert first.plays == await stored(session_factory)
    assert second.plays == await stored(session_factory, OTHER)
    assert {p["game_id"] for p in second.plays.values()} == {OTHER}


async def test_a_second_person_joining_costs_the_first_nothing(
    sink, watching, session_factory
):
    n = first_step(lambda new, old, gone: new and old and not gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)
    first = await watching.join(GAME)
    await store(sink, STEPS[GAME][n])
    second = Page(await play_poller.get_recent_plays(GAME, limit=500))  # has it already
    kinds = await watching.cycle()
    assert "play" in kinds and "play_update" in kinds
    assert first.plays == second.plays == await stored(session_factory)


async def test_a_room_that_emptied_starts_from_its_next_joiners_history(
    sink, watching, session_factory
):
    await store(sink, STEPS[GAME][0])
    await watching.join(GAME)
    await watching.cycle()
    watching.pages.clear()
    play_poller.forget_room(GAME)
    for step in STEPS[GAME][1:40]:
        await store(sink, step)
    page = await watching.join(GAME)
    assert await watching.cycle() == []
    assert page.plays == await stored(session_factory)


async def test_a_game_nobody_joined_yet_sends_nothing(sink, watching, session_factory):
    await store(sink, STEPS[GAME][0])
    watching.pages[GAME] = [Page([])]  # in the room; its history query has not run
    assert await watching.cycle() == []


class _PausedAfterHistory:
    """A session that stops after its second query (the history) until told to go on."""

    def __init__(self, session, reached: asyncio.Event, go: asyncio.Event) -> None:
        self._session, self._reached, self._go, self._queries = session, reached, go, 0

    async def __aenter__(self):
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._session.__aexit__(*exc)

    async def execute(self, query):
        result = await self._session.execute(query)
        self._queries += 1
        if self._queries == 2:
            self._reached.set()
            await self._go.wait()
        return result


async def test_two_first_joiners_at_once_both_get_everything(
    sink, watching, session_factory, monkeypatch
):
    """After an API restart everyone reconnects at once: one's history is read, plays are stored,
    and another's history makes the room."""
    n = first_step(lambda new, old, gone: new and old and not gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)
    reached, go = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        play_poller,
        "get_session_factory",
        lambda: lambda: _PausedAfterHistory(session_factory(), reached, go),
    )
    slow = asyncio.create_task(play_poller.get_recent_plays(GAME, limit=500))
    await reached.wait()
    monkeypatch.setattr(play_poller, "get_session_factory", lambda: session_factory)
    await store(sink, STEPS[GAME][n])
    quick = {p["id"]: p for p in await play_poller.get_recent_plays(GAME, limit=500)}
    go.set()
    page = Page(await slow)
    assert page.plays.keys() < quick.keys()
    watching.pages[GAME] = [page]
    await watching.cycle()
    assert page.plays == quick == await stored(session_factory)
    assert await watching.cycle() == []


async def _slow_joiner(watching, session_factory, monkeypatch, meanwhile) -> Page:
    """Someone whose history is read before ``meanwhile`` and whose joining ends after it."""
    reached, go = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        play_poller,
        "get_session_factory",
        lambda: lambda: _PausedAfterHistory(session_factory(), reached, go),
    )
    slow = asyncio.create_task(play_poller.get_recent_plays(GAME, limit=500))
    await reached.wait()
    monkeypatch.setattr(play_poller, "get_session_factory", lambda: session_factory)
    await meanwhile()
    go.set()
    return Page(await slow, alone=False)


async def test_a_play_taken_back_while_two_join_first_leaves_the_slower_page_too(
    sink, watching, session_factory, monkeypatch
):
    n = first_step(lambda new, old, gone: gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)

    async def meanwhile():
        await store(sink, STEPS[GAME][n])
        await play_poller.get_recent_plays(
            GAME, limit=500
        )  # the quicker one makes the room

    page = await _slow_joiner(watching, session_factory, monkeypatch, meanwhile)
    assert set(STEPS[GAME][n]["gone"]) <= {
        p["espn_play_id"] for p in page.plays.values()
    }
    watching.pages[GAME] = [page]
    await watching.cycle()
    assert page.plays == await stored(session_factory)
    assert await watching.cycle() == []


async def test_a_play_that_came_and_went_between_two_looks_leaves_who_joined_in_between(
    sink, watching, session_factory
):
    n = first_step(lambda new, old, gone: gone)
    gone = STEPS[GAME][n]["gone"][0]
    came = next(
        i
        for i, s in enumerate(STEPS[GAME])
        if gone in [p["play_id"] for p in s["plays"]]
    )
    for step in STEPS[GAME][:came]:
        await store(sink, step)
    first = await watching.join(GAME)
    await watching.cycle()
    for step in STEPS[GAME][came:n]:
        await store(sink, step)
    second = await watching.join(GAME)
    first.alone = second.alone = False
    assert gone in {p["espn_play_id"] for p in second.plays.values()}
    await store(sink, STEPS[GAME][n])
    new = {
        p["id"] for p in (await stored(session_factory)).values()
    } - first.plays.keys()
    for (
        row
    ) in new:  # sent to both, and already in the second's history: a page ignores it
        second.plays.pop(row, None)
    await watching.cycle()
    assert first.plays == second.plays == await stored(session_factory)


async def test_someone_joining_while_a_take_back_goes_out_stops_nothing(
    sink, watching, session_factory, monkeypatch
):
    n = first_step(lambda new, old, gone: gone)
    for step in STEPS[GAME][:n]:
        await store(sink, step)
    page = await watching.join(GAME)
    await store(sink, STEPS[GAME][n])
    send = watching.broadcast

    async def joining(game, message):
        await send(game, message)
        if message["type"] == "play_removed":
            play_poller._rooms[GAME].lower_to({})

    monkeypatch.setattr(manager, "broadcast", joining)
    await watching.cycle()
    assert set(STEPS[GAME][n]["gone"]).isdisjoint(
        p["espn_play_id"] for p in page.plays.values()
    )
