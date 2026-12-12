"""Ingestion service entry point.

Runs two independent loops:
  1. Scoreboard loop (every 10s) - discovers games, manages PBP collectors
  2. Play-by-play loop (every 1s) - polls ESPN for each live game's plays, fast and independent

Decoupling these ensures play polling is never blocked by scoreboard HTTP calls.
Every collector shares ONE PostgresSink and ONE EspnHttp (built by ``build_io``);
only ``run()`` closes them.
"""

from __future__ import annotations

import asyncio
import os
import signal
import time
from asyncio import wait_for as _bounded  # bound by reference: tests patch asyncio.wait_for
from collections.abc import Callable
from typing import TYPE_CHECKING

import structlog

from src.collectors.playbyplay import PlayByPlayCollector
from src.collectors.scoreboard import ScoreboardCollector
from src.config import Settings
from src.http import build_http
from src.http.espn import EspnHttp
from src.logging_setup import configure_logging
from src.reconcile import reconcile_game
from src.sinks.postgres import PostgresSink

if TYPE_CHECKING:
    from src.push.feed import PushFeed

logger = structlog.get_logger(__name__)

LIVE_STATUSES = {"live", "halftime"}

PBP_INTERVAL = 1  # seconds - fast loop for play-by-play
SCOREBOARD_INTERVAL = 10  # seconds - slower loop for game discovery
POLL_FAILED_LOG_WINDOW = 60.0  # seconds - at most one pbp_poll_failed per game per window
# One game's poll (ESPN fetch + its quick retry + sink flush) gets this long; a
# hanging or flaky game then fails alone instead of stalling every other game.
PBP_POLL_TIMEOUT = 3.0  # seconds
# A finished game's reconcile: one ESPN fetch (with its quick retry) and one transaction.
RECONCILE_TIMEOUT = 15.0  # seconds

# The health check fails once ESPN's scoreboard has not answered this long.
ESPN_SILENT_SECONDS = 300
_espn_answered_at = time.monotonic()  # the start counts as an answer: the first comes in seconds


def espn_answered() -> None:
    """ESPN's scoreboard answered."""
    global _espn_answered_at
    _espn_answered_at = time.monotonic()


def health_answer(now: float | None = None) -> bytes:
    """200 while ESPN answers; 503 saying for how long it has been silent, after five minutes."""
    silent = (time.monotonic() if now is None else now) - _espn_answered_at
    if silent <= ESPN_SILENT_SECONDS:
        return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"
    body = f"ESPN silent for {int(silent)} s".encode()
    return b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)


def build_feed(settings: Settings, sink: PostgresSink) -> PushFeed | None:
    """The push feed, when the mode asks for one and it can be built; the poll never needs it.

    Its requests go through a client of its own, apart from the poll's. Nothing of it is loaded
    unless it is wanted.
    """
    if settings.push_mode not in ("shadow", "on"):
        return None
    try:
        from src.push.fastcast import Fastcast
        from src.push.feed import PushFeed

        http = EspnHttp()
        return PushFeed(Fastcast(http), sink, settings=settings, http=http, mode=settings.push_mode)
    except Exception as e:
        logger.warning("push.not_started", error=repr(e))
        return None


def _asking(feed: PushFeed, game_id: str) -> dict[str, Callable]:
    """How a game's poll asks the feed about its plays; a feed that fails to say never holds a
    play back, and offers none again."""
    failed = False

    def asked(answer: Callable, otherwise):
        nonlocal failed
        try:
            return answer()
        except Exception as e:
            if not failed:
                logger.warning("push.gate_failed", game_id=game_id, error=repr(e))
            failed = True
            return otherwise

    return {
        "gate": lambda play: asked(lambda: feed.accepts(game_id, play), True),
        "listed": lambda ids: asked(lambda: feed.listed(game_id, ids), set()),
    }


async def build_io(settings: Settings) -> tuple[PostgresSink, EspnHttp]:
    sink = PostgresSink(settings.database_url)
    await sink.connect()
    return sink, build_http()


async def _quietly(action, event: str, **ctx) -> None:
    """Await ``action()``; log a failure as ``event`` instead of raising."""
    try:
        await action()
    except Exception as e:
        logger.warning(event, error=repr(e), **ctx)


async def _poll_bounded(collector):
    """One game's poll within PBP_POLL_TIMEOUT. The poll is created inside its own task, so a
    cycle cancelled before the task starts (shutdown) leaves no poll behind unawaited."""
    return await _bounded(collector.poll(), PBP_POLL_TIMEOUT)


async def _close_quietly(closer, what: str, **ctx) -> None:
    """Await a collector's close(); log (don't raise) so the rest still close."""
    await _quietly(closer, "ingestion.close_failed", what=what, **ctx)


class _RateLimitedWarning:
    """Log ``event`` at most once per key per ``window`` seconds.

    A game that fails every 1s PBP cycle would otherwise flood the log;
    the next logged line carries how many were suppressed meanwhile.
    """

    def __init__(
        self, event: str, window: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._event = event
        self._window = window
        self._clock = clock
        self._state: dict[str, tuple[float, int]] = {}  # key -> (last logged, suppressed)

    def __call__(self, key: str, **fields) -> None:
        now = self._clock()
        last = self._state.get(key)
        if last is not None and now - last[0] < self._window:
            self._state[key] = (last[0], last[1] + 1)
            return
        suppressed = last[1] if last is not None else 0
        logger.warning(self._event, game_id=key, suppressed=suppressed, **fields)
        self._state[key] = (now, 0)

    def forget(self, key: str) -> None:
        self._state.pop(key, None)


async def run() -> None:
    settings = Settings()
    sink, http = await build_io(settings)
    try:
        await _run_loops(settings, sink, http)
    finally:
        try:
            await sink.close()  # final flush, then the pool
        finally:
            await http.aclose()


async def _run_loops(settings: Settings, sink: PostgresSink, http: EspnHttp) -> None:
    scoreboard = ScoreboardCollector(settings, sink, http)

    # game_id -> PlayByPlayCollector for active games
    pbp_collectors: dict[str, PlayByPlayCollector] = {}
    active_game_ids: set[str] = set()
    collector_lock = asyncio.Lock()
    poll_failed = _RateLimitedWarning("ingestion.pbp_poll_failed", POLL_FAILED_LOG_WINDOW)
    feed = build_feed(settings, sink)

    async def follow_push() -> None:
        try:
            await feed.run()
        except Exception as e:
            logger.warning("push.stopped", error=repr(e))
        feed.on_drop()  # nothing of it can be trusted any more: the poll stores everything

    async def report_push(gid: str, collector: PlayByPlayCollector) -> None:
        feed.finish(gid, collector.fingerprints)

    async def retire(gid: str, collector: PlayByPlayCollector) -> None:
        """Final poll (plays ESPN posts after the flip to final), then close."""
        await _quietly(
            lambda: _bounded(collector.poll(), PBP_POLL_TIMEOUT),
            "ingestion.final_poll_failed",
            game_id=gid,
        )
        logger.info(
            "ingestion.pbp_stop",
            game_id=gid,
            plays_collected=collector.new_play_count,
        )
        if feed is not None:
            await _quietly(lambda: report_push(gid, collector), "push.report_failed", game_id=gid)
        # ESPN's final play list replaces any stored play it renumbered or dropped.
        await _quietly(
            lambda: _bounded(reconcile_game(settings, sink, http, gid), RECONCILE_TIMEOUT),
            "ingestion.reconcile_failed",
            game_id=gid,
        )
        await _close_quietly(collector.close, "pbp_collector", game_id=gid)
        poll_failed.forget(gid)

    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown.set)

    logger.info(
        "ingestion.starting",
        pbp_interval=PBP_INTERVAL,
        scoreboard_interval=SCOREBOARD_INTERVAL,
    )

    async def sync_collectors(games: list[dict]) -> None:
        """Start collectors for live games; retire those whose game went final."""
        nonlocal active_game_ids
        new_active: set[str] = set()
        retiring: dict[str, PlayByPlayCollector] = {}
        async with collector_lock:
            for game in games:
                gid = game["game_id"]
                status = game["status"]

                if status in LIVE_STATUSES:
                    new_active.add(gid)
                    if gid not in pbp_collectors:
                        logger.info("ingestion.pbp_start", game_id=gid, status=status)
                        asking = _asking(feed, gid) if feed is not None else {}
                        pbp_collectors[gid] = PlayByPlayCollector(
                            settings, sink, game_id=gid, http=http, **asking
                        )

            # Finished games leave the active set now; their final
            # poll + close run below, outside the lock, so an ESPN
            # retry never stalls PBP polling for the other games.
            for gid in set(pbp_collectors.keys()) - new_active:
                retiring[gid] = pbp_collectors.pop(gid)

            active_game_ids = new_active
            if feed is not None:
                try:
                    feed.set_live(new_active)
                except Exception as e:
                    logger.warning("push.set_live_failed", error=repr(e))

        # Errors are logged inside retire(); the collector is dropped
        # either way (unflushed plays stay in the shared sink).
        await asyncio.gather(*(retire(gid, c) for gid, c in retiring.items()))

        logger.info(
            "ingestion.scoreboard_cycle",
            games=len(games),
            live_games=len(new_active),
            pbp_collectors=len(pbp_collectors),
        )

    async def scoreboard_loop() -> None:
        """Discover games and manage PBP collectors."""
        while not shutdown.is_set():
            try:
                games = await scoreboard.poll()  # the one ESPN scoreboard fetch this cycle
                if games is not None:  # None: ESPN error, keep every collector as it is
                    espn_answered()
                    await sync_collectors(games)
            except Exception as e:
                logger.warning("ingestion.scoreboard_error", error=str(e))

            try:
                await asyncio.wait_for(shutdown.wait(), timeout=SCOREBOARD_INTERVAL)
            except TimeoutError:
                pass

    async def pbp_loop() -> None:
        """Fast loop - poll play-by-play for all active games."""
        while not shutdown.is_set():
            try:
                async with collector_lock:
                    active = {gid: c for gid, c in pbp_collectors.items() if gid in active_game_ids}

                if active:
                    results = await asyncio.gather(
                        *(_poll_bounded(c) for c in active.values()),
                        return_exceptions=True,
                    )
                    for gid, result in zip(active, results, strict=True):
                        if isinstance(result, BaseException):
                            poll_failed(gid, error=repr(result))
                    logger.debug(
                        "ingestion.pbp_cycle",
                        games_polled=len(active),
                    )
            except Exception as e:
                logger.warning("ingestion.pbp_error", error=str(e))

            try:
                await asyncio.wait_for(shutdown.wait(), timeout=PBP_INTERVAL)
            except TimeoutError:
                pass

    push_task = asyncio.create_task(follow_push()) if feed is not None else None
    try:
        # Run both loops concurrently
        await asyncio.gather(
            scoreboard_loop(),
            pbp_loop(),
        )
    finally:
        logger.info("ingestion.shutting_down")
        if push_task is not None:
            push_task.cancel()
            await asyncio.gather(push_task, return_exceptions=True)
        for gid, c in pbp_collectors.items():
            await _close_quietly(c.close, "pbp_collector", game_id=gid)
        await _close_quietly(scoreboard.close, "scoreboard")


async def health_server() -> None:
    """Minimal HTTP health server on HEALTH_HOST:PORT: 200 OK while ESPN answers (health_answer).

    Binds loopback by default; set HEALTH_HOST to listen on another address.
    """
    host = os.environ.get("HEALTH_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8080"))

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(1024)
        writer.write(health_answer())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, host, port)
    async with server:
        await server.serve_forever()


async def main() -> None:
    """Health server alongside run(); returns as soon as run() does.

    The health server never finishes on its own (serve_forever), so it runs as
    a task that is cancelled when run() returns after SIGTERM/SIGINT;
    otherwise the process would not exit until it is killed.
    """
    configure_logging()
    health = asyncio.create_task(health_server())
    try:
        await run()
    finally:
        health.cancel()
        try:
            await health
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning("ingestion.health_server_failed", error=repr(e))


if __name__ == "__main__":
    asyncio.run(main())
