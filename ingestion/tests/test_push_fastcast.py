"""The connection to ESPN's push service, against a fake socket replaying the recording."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import structlog

from src.push.fastcast import Fastcast
from tests.push_replay import (
    GAME,
    PUSH,
    PUSH_SECOND,
    SECOND,
    TOPIC,
    Answer,
    FakeHttp,
    FakeSocket,
    wire,
)

pytestmark = pytest.mark.asyncio

CP_URL = "https://fcast.example/checkpoint"
CP_MID = PUSH["checkpoint"]["mid"]


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def on_checkpoint(self, game, mid, data):
        self.events.append(("checkpoint", game, mid, len(data["plays"])))

    def on_patch(self, game, mid, ops):
        self.events.append(("patch", game, mid, len(ops)))

    def on_idle(self, game, mid):
        self.events.append(("idle", game, mid))

    def on_game_drop(self, game, why):
        self.events.append(("drop", game, why))

    def on_drop(self):
        self.events.append(("lost",))


class Session:
    """A Fastcast running against one or more fake sockets, with a clock that counts sleeps."""

    def __init__(self) -> None:
        self.sockets: list[FakeSocket] = []
        self.http = FakeHttp()
        self.http.checkpoints[CP_URL] = PUSH["checkpoint"]["data"]
        self.handler = Recorder()
        self.slept: list[float] = []
        self.topics = {GAME}
        self.now = [1000.0]
        self.fastcast = Fastcast(
            self.http, connect=self._connect, sleep=self._sleep, clock=lambda: self.now[0]
        )
        self.task = None

    def _connect(self, url, **kwargs):
        assert "Token" in url and "a-token" in url
        sock = FakeSocket()
        self.sockets.append(sock)
        return sock

    async def _sleep(self, seconds):
        self.slept.append(seconds)
        await asyncio.sleep(0)

    async def start(self):
        self.task = asyncio.create_task(self.fastcast.run(lambda: self.topics, self.handler))
        await self.settle()

    async def settle(self):
        for _ in range(30):
            await asyncio.sleep(0)

    async def stop(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    @property
    def sock(self) -> FakeSocket:
        return self.sockets[-1]

    async def hello(self):
        """The server's answers up to a checkpoint for the game."""
        self.sock.put({"op": "C", "rc": 200, "hbi": 30, "sid": "a-session"})
        await self.settle()
        for topic in self.sock.subscriptions():
            self.sock.put({"op": "S", "rc": 200, "tc": topic})
            self.sock.put({"op": "H", "tc": topic, "mid": CP_MID, "pl": CP_URL, "useCDN": True})
        await self.settle()


@pytest_asyncio.fixture
async def session():
    s = Session()
    await s.start()
    yield s
    await s.stop()


async def test_it_says_hello_subscribes_and_fetches_the_games_checkpoint(session):
    await session.hello()
    assert session.sock.sent[0] == {"op": "C"}
    assert session.sock.subscriptions() == [TOPIC]
    assert session.sock.sent[1] == {"op": "S", "sid": "a-session", "tc": TOPIC}
    assert session.handler.events == [
        ("checkpoint", GAME, CP_MID, len(PUSH["checkpoint"]["data"]["plays"]))
    ]


async def test_every_message_of_the_recording_reaches_the_handler_in_order(session):
    await session.hello()
    for m in PUSH["messages"]:
        session.sock.incoming.put_nowait(wire(m))
    await session.settle()
    for _ in range(40):
        await asyncio.sleep(0)
    seen = [e for e in session.handler.events if e[0] in ("patch", "idle")]
    assert [(e[0] == "idle", e[2]) for e in seen] == [
        (m["op"] == "I", m["mid"]) for m in PUSH["messages"]
    ]


async def test_a_heartbeat_and_an_unknown_message_are_harmless(session):
    await session.hello()
    session.sock.put({"op": "B"})
    session.sock.put({"op": "Z", "tc": TOPIC, "mid": 5})
    await session.settle()
    assert session.handler.events[-1][0] == "checkpoint"
    assert not session.task.done()


async def test_a_game_that_goes_live_later_is_subscribed_to_on_the_same_connection(session):
    await session.hello()
    session.topics.add("401910067")
    session.sock.put({"op": "B"})  # any message lets the loop look at the games again
    await session.settle()
    session.sock.put({"op": "B"})
    await session.settle()
    assert session.sock.subscriptions() == [TOPIC, "gp-basketball-nba-401910067"]
    assert len(session.sockets) == 1


async def test_a_lost_connection_is_reported_and_reopened_with_a_growing_wait(session):
    await session.hello()
    for _ in range(4):
        session.sock.incoming.put_nowait(None)
        await session.settle()
        await session.settle()
    waits = [s for s in session.slept if s >= 1]
    assert waits[:4] == [1, 2, 4, 8]
    assert session.handler.events.count(("lost",)) >= 4
    assert len(session.sockets) >= 5


async def test_the_wait_grows_to_thirty_seconds_and_starts_over_after_a_steady_session(session):
    for _ in range(8):
        session.sock.incoming.put_nowait(None)
        await session.settle()
        await session.settle()
    assert max(session.slept) == 30
    # a session that answered but did not last is not a good one
    session.sock.put({"op": "C", "rc": 200, "sid": "s"})
    await session.settle()
    session.sock.incoming.put_nowait(None)
    await session.settle()
    await session.settle()
    assert session.slept[-1] == 30
    session.sock.put({"op": "C", "rc": 200, "sid": "s"})
    await session.settle()
    session.now[0] += 60
    session.sock.incoming.put_nowait(None)
    await session.settle()
    await session.settle()
    assert session.slept[-1] == 1


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("no route"), Answer(PUSH["checkpoint"]["data"], RuntimeError("404 not found"))],
)
async def test_a_checkpoint_that_cannot_be_fetched_drops_that_game_and_is_asked_for_again(
    session, failure
):
    session.http.fail_checkpoint = [failure]
    session.sock.put({"op": "C", "rc": 200, "sid": "a-session"})
    await session.settle()
    session.sock.put({"op": "H", "tc": TOPIC, "mid": CP_MID, "pl": CP_URL})
    await session.settle()
    assert session.handler.events[-1][0] == "drop"
    await session.fastcast.resync(GAME)
    await session.settle()
    session.sock.put({"op": "H", "tc": TOPIC, "mid": CP_MID, "pl": CP_URL})
    await session.settle()
    assert session.handler.events[-1][0] == "checkpoint"
    assert session.sock.subscriptions() == [TOPIC, TOPIC]


async def test_a_payload_that_cannot_be_read_drops_that_game_only(session):
    await session.hello()
    session.sock.put({"op": "P", "tc": TOPIC, "mid": CP_MID + 1, "pl": "not json"})
    session.sock.incoming.put_nowait(wire(PUSH["messages"][0]))
    await session.settle()
    assert session.handler.events[1][0] == "drop"
    assert session.handler.events[-1][0] == "patch"
    assert len(session.sockets) == 1


async def test_a_refused_hello_or_subscription_is_not_silent(session):
    session.sock.put({"op": "C", "rc": 401, "sid": "a-session"})
    await session.settle()
    await session.settle()
    assert ("lost",) in session.handler.events
    assert session.sockets[0].subscriptions() == []


async def test_silence_is_measured_from_the_last_message(session):
    now = session.now
    await session.hello()
    now[0] += 40
    assert session.fastcast.silence() == 40
    session.sock.put({"op": "B"})
    await session.settle()
    assert session.fastcast.silence() == 0


async def test_with_nothing_arriving_a_game_that_goes_live_is_still_subscribed_to(
    session, monkeypatch
):
    monkeypatch.setattr("src.push.fastcast.RECV_SECONDS", 0.01)
    await session.hello()
    session.topics.add("401910067")
    await asyncio.sleep(0.1)
    await session.settle()
    assert session.sock.subscriptions() == [TOPIC, "gp-basketball-nba-401910067"]
    assert not session.task.done()


async def test_a_refused_subscription_is_logged_and_the_session_goes_on(session):
    with structlog.testing.capture_logs() as logs:
        await session.hello()
        session.sock.put({"op": "S", "rc": 403, "tc": TOPIC})
        await session.settle()
    assert any(x["event"] == "push.subscription_refused" for x in logs)
    assert len(session.sockets) == 1


async def test_asking_for_a_checkpoint_without_a_connection_does_nothing(session):
    session.sock.sent.clear()
    fresh = Fastcast(session.http, connect=lambda *a, **k: None)
    await fresh.resync(GAME)
    assert session.sock.sent == []


async def test_a_message_that_points_at_a_checkpoint_is_fetched_as_one(session):
    """Real: ESPN sent message 2083 of BOS @ DAL with only an address (its play is in there)."""
    pointer = next(m for m in PUSH_SECOND["messages"] if "checkpoint" in m)
    session.topics.add(SECOND)
    await session.hello()
    session.http.checkpoints["https://fcast.example/2083"] = pointer["checkpoint"]
    session.sock.incoming.put_nowait(
        wire({**pointer, "edge": "https://fcast.example/2083"}, topic=f"gp-basketball-nba-{SECOND}")
    )
    await session.settle()
    plays = len(pointer["checkpoint"]["plays"])
    assert session.handler.events[-1] == ("checkpoint", SECOND, pointer["mid"], plays)


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[1, 2]",
        '{"op": "P", "mid": 1, "pl": "x"}',
        '{"op": "H", "tc": "gp-basketball-nba-401910064"}',
    ],
)
async def test_a_message_that_is_not_what_it_should_be_is_skipped(session, raw):
    """The session goes on and the next message counts."""
    await session.hello()
    with structlog.testing.capture_logs() as logs:
        session.sock.incoming.put_nowait(raw)
        session.sock.incoming.put_nowait(wire(PUSH["messages"][0]))
        await session.settle()
        await session.settle()
    assert any(x["event"] == "push.message_malformed" for x in logs)
    assert session.handler.events[-1][0] == "patch"
    assert len(session.sockets) == 1


async def test_closing_closes_the_client_it_was_given(session):
    session.http.aclose = AsyncMock()
    await session.fastcast.aclose()
    session.http.aclose.assert_awaited_once()


async def test_a_finished_games_messages_are_not_read(session):
    """Its topic still streams; its checkpoints are not downloaded and nothing is decoded."""
    await session.hello()
    session.topics.clear()
    asked = len(session.http.urls)
    session.sock.incoming.put_nowait(wire(PUSH["messages"][0]))
    session.sock.put({"op": "H", "tc": TOPIC, "mid": CP_MID, "pl": CP_URL})
    await session.settle()
    assert [e[0] for e in session.handler.events] == ["checkpoint"]
    assert len(session.http.urls) == asked


async def test_it_is_connected_once_a_session_answered(session):
    assert session.fastcast.connected is False
    await session.hello()
    assert session.fastcast.connected is True
    session.sock.incoming.put_nowait(None)
    await session.settle()
    assert session.fastcast.connected is False
