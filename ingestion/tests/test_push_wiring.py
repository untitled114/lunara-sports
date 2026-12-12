"""Ingestion runs the push next to the poll: off by default, and never in the poll's way."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog

from src.__main__ import _run_loops, build_feed
from src.collectors.playbyplay import PlayByPlayCollector
from src.config import Settings
from src.push.feed import PushFeed
from tests.push_replay import GAME, SUMMARIES
from tests.test_main_orchestrator import _io, _patch_run, _pbp, _scoreboard, _split_wait_for

pytestmark = pytest.mark.asyncio
SUMMARIES = SUMMARIES[GAME]
SUMMARY = SUMMARIES[0]


class FakeFeed:
    def __init__(self, run=None, accepts=True) -> None:
        self.live: list[set[str]] = []
        self.dropped = 0
        self.finished: list[tuple] = []
        self.accept = accepts
        self._run = run

    def set_live(self, games):
        self.live.append(set(games))

    def accepts(self, game, play):
        if isinstance(self.accept, Exception):
            raise self.accept
        return self.accept

    def listed(self, game, ids):
        if isinstance(self.accept, Exception):
            raise self.accept
        return {(game, i) for i in ids}

    def on_drop(self):
        self.dropped += 1

    def finish(self, game, fingerprints):
        self.finished.append((game, fingerprints))

    async def run(self):
        if self._run:
            await self._run()
        await asyncio.Event().wait()


async def _loops(feed, *, games=None, collector=None, wait_for=None):
    """Run ingestion's loops for a couple of cycles with a feed; the collector class mock."""
    settings = MagicMock()
    sink, http = _io()
    scoreboard = _scoreboard()
    scoreboard.collect = AsyncMock(
        side_effect=games
        or [
            [{"game_id": "g1", "status": "live"}],
            [{"game_id": "g1", "status": "final"}],
        ]
    )
    with ExitStack() as stack:
        m = _patch_run(
            stack,
            settings=settings,
            sink=sink,
            http=http,
            scoreboard=scoreboard,
            pbp=collector or _pbp(),
            wait_for=wait_for or _split_wait_for(pbp_cycles=1, scoreboard_cycles=2),
        )
        stack.enter_context(patch("src.__main__.build_feed", return_value=feed))
        with pytest.raises(asyncio.CancelledError):
            await _run_loops(settings, sink, http)
    return m


@pytest.mark.parametrize("mode", ["off", "shadow", "on"])
async def test_the_mode_decides_whether_there_is_a_feed(mode):
    settings = Settings(database_url="postgresql://x", push_mode=mode)
    sink, _ = _io()
    feed = build_feed(settings, sink)
    assert (feed is None) is (mode == "off")
    if feed is not None:
        assert isinstance(feed, PushFeed) and feed._mode == mode


async def test_it_is_off_unless_asked_for():
    assert Settings(database_url="postgresql://x").push_mode == "off"


async def test_a_feed_that_cannot_be_built_leaves_the_poll_alone():
    settings = Settings(database_url="postgresql://x", push_mode="on")
    sink, _ = _io()
    with patch.dict("sys.modules", {"src.push.fastcast": None}):  # the package is not there
        assert build_feed(settings, sink) is None


async def test_the_feed_follows_the_games_that_are_live():
    feed = FakeFeed()
    await _loops(feed)
    assert {"g1"} in feed.live and set() in feed.live


async def test_without_a_feed_the_collector_is_built_as_before():
    settings_calls = await _loops(None)
    call = settings_calls["PlayByPlayCollector"].call_args
    assert "gate" not in call.kwargs


async def test_with_a_feed_every_collector_tells_it_what_espn_lists():
    m = await _loops(FakeFeed())
    listed = m["PlayByPlayCollector"].call_args.kwargs["listed"]
    assert listed({"a play"}) == {("g1", "a play")}


async def test_a_feed_that_cannot_say_what_to_offer_again_is_logged_once_and_offers_nothing():
    m = await _loops(FakeFeed(accepts=RuntimeError("broken")))
    listed = m["PlayByPlayCollector"].call_args.kwargs["listed"]
    with structlog.testing.capture_logs() as logs:
        assert listed({"a play"}) == set() and listed({"a play"}) == set()
    assert [e["event"] for e in logs] == ["push.gate_failed"]


async def test_with_a_feed_every_collector_asks_it_before_storing_a_play():
    feed = FakeFeed(accepts=False)
    m = await _loops(feed)
    gate = m["PlayByPlayCollector"].call_args.kwargs["gate"]
    assert gate({"play_id": "a play"}) is False
    assert feed.finished == [("g1", m["PlayByPlayCollector"].return_value.fingerprints)]


async def test_a_feed_that_stops_is_logged_and_the_poll_is_on_its_own():
    async def boom():
        raise RuntimeError("the service changed")

    feed = FakeFeed(run=boom)
    with structlog.testing.capture_logs() as logs:
        await _loops(feed)
    assert any(x["event"] == "push.stopped" for x in logs)
    assert feed.dropped >= 1


async def test_a_gate_that_fails_stores_the_play_and_says_so_once():
    feed = FakeFeed(accepts=RuntimeError("the feed broke"))
    m = await _loops(feed)
    gate = m["PlayByPlayCollector"].call_args.kwargs["gate"]
    with structlog.testing.capture_logs() as logs:
        assert gate({"play_id": "a"}) is True
        assert gate({"play_id": "b"}) is True
    assert len([x for x in logs if x["event"] == "push.gate_failed"]) == 1


async def test_set_live_that_fails_does_not_stop_the_poll():
    feed = FakeFeed()
    feed.set_live = MagicMock(side_effect=RuntimeError("no"))
    with structlog.testing.capture_logs() as logs:
        m = await _loops(feed)
    assert any(x["event"] == "push.set_live_failed" for x in logs)
    m["PlayByPlayCollector"].assert_called()


async def test_the_push_has_a_client_of_its_own_not_the_polls():
    settings = Settings(database_url="postgresql://x", push_mode="on")
    sink, poll_http = _io()
    feed = build_feed(settings, sink)
    assert feed._fastcast._http is not poll_http
    assert feed._fastcast._http is feed._http


async def test_the_push_package_is_not_loaded_unless_it_is_wanted():
    import subprocess
    import sys

    code = (
        "import sys; import src.__main__;"
        "print('websockets' in sys.modules, 'src.push.feed' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.stdout.split() == ["False", "False"], out.stderr


async def test_a_report_that_fails_does_not_stop_a_finished_game_from_closing():
    feed = FakeFeed()
    feed.finish = MagicMock(side_effect=RuntimeError("no report"))
    pbp = _pbp()
    await _loops(feed, collector=pbp)
    pbp.close.assert_awaited()


def _collector(gate=None) -> PlayByPlayCollector:
    sink = MagicMock()
    sink.flush = AsyncMock()
    c = PlayByPlayCollector(MagicMock(), sink, game_id=GAME, http=AsyncMock(), gate=gate)
    c.collect = AsyncMock(side_effect=lambda: c.changed_plays(SUMMARY))
    return c


async def test_a_refused_play_is_offered_again_and_the_others_are_stored():
    first = SUMMARY["plays"][0]["id"]
    allowed = {"value": False}
    asked: list[str] = []

    def gate(play):
        asked.append(play["play_id"])
        return allowed["value"] or play["play_id"] != first

    c = _collector(gate)
    stored = lambda: [k.kwargs["value"]["play_id"] for k in c.sink.produce.call_args_list]  # noqa: E731
    await c.poll()
    assert first not in stored() and len(stored()) == len(SUMMARY["plays"]) - 1
    c.sink.produce.reset_mock()
    asked.clear()
    await c.poll()
    assert stored() == [] and asked == [first]  # only the waiting play is asked about again
    allowed["value"] = True
    await c.poll()
    assert stored() == [first]
    c.sink.produce.reset_mock()
    await c.poll()
    assert stored() == []  # stored once


async def test_a_refused_play_that_changes_waits_with_its_newest_fields():
    """Play 480: ESPN first said "personal foul", 12 minutes later "Collin Sexton shooting foul"."""
    play_id = "401910064480"
    old, new = (
        next(p for p in s["plays"] if p["id"] == play_id) for s in (SUMMARIES[0], SUMMARIES[1])
    )
    assert old["text"] != new["text"]
    allowed = {"value": False}
    c = _collector(lambda _: allowed["value"])
    await c.poll()
    c.collect = AsyncMock(side_effect=lambda: c.changed_plays(SUMMARIES[1]))
    await c.poll()
    allowed["value"] = True
    c.sink.produce.reset_mock()
    await c.poll()
    got = {k.kwargs["value"]["play_id"]: k.kwargs["value"] for k in c.sink.produce.call_args_list}
    assert got[play_id]["description"] == new["text"]


async def test_without_a_gate_the_poll_stores_every_play():
    c = _collector()
    await c.poll()
    assert c.sink.produce.call_count == len(SUMMARY["plays"])


async def test_the_fingerprints_are_what_the_poll_stored():
    c = _collector()
    await c.poll()
    assert set(c.fingerprints) == {p["id"] for p in SUMMARY["plays"]}


async def test_shutdown_stops_the_push():
    """Ingestion ends by cancelling: the push task is cancelled and its clients are closed."""
    stopped = asyncio.Event()

    async def follow():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    feed = FakeFeed(run=follow)
    await _loops(feed)
    assert stopped.is_set()
