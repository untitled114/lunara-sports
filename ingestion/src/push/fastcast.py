"""The connection to ESPN's push service: one WebSocket, one topic per live game.

ESPN does not document this service. A message says what it is in ``op``: ``C`` the session,
``S`` the answer to a subscription, ``H`` where a game's checkpoint is, ``R`` and ``P`` patches
(replayed, live; a few carry only the address of a checkpoint that holds the change), ``I`` an
empty one that still counts in the numbering, ``B`` a heartbeat.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

import structlog

from src.push.document import decode_payload, pointed_at

logger = structlog.get_logger(__name__)

HOST_URL = "https://fastcast.semfs.engsvc.go.com/public/websockethost"
TOPIC_PREFIX = "gp-basketball-nba-"
RECV_SECONDS = 5  # how often the loop looks at which games are live when nothing arrives
CHECKPOINT_TIMEOUT = 5  # the other games wait for it
CLOSE_TIMEOUT = 2
MAX_WAIT = 30
STEADY_SECONDS = 60  # a session this long was a good one: the wait starts over


class Handler(Protocol):
    def on_checkpoint(self, game: str, mid: int, data: dict) -> None: ...  # pragma: no cover

    def on_patch(self, game: str, mid: int, ops: list[dict]) -> None: ...  # pragma: no cover

    def on_idle(self, game: str, mid: int) -> None: ...  # pragma: no cover

    def on_game_drop(self, game: str, why: str) -> None: ...  # pragma: no cover

    def on_drop(self) -> None: ...  # pragma: no cover


def _connect(url: str, **options):
    """Open a connection. The package is only needed when the push is on."""
    import websockets

    return websockets.connect(url, **options)


def topic(game_id: str) -> str:
    return f"{TOPIC_PREFIX}{game_id}"


class Fastcast:
    def __init__(
        self,
        http,
        *,
        connect: Callable | None = None,
        sleep: Callable[[float], Awaitable] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._connect = connect or _connect
        self._sleep = sleep
        self._clock = clock
        self._ws = None
        self._sid: str | None = None
        self._ready = False
        self._subscribed: set[str] = set()
        self._last = clock()
        self._games: Callable[[], set[str]] = set

    def silence(self) -> float:
        """Seconds since the last message of any kind."""
        return self._clock() - self._last

    @property
    def connected(self) -> bool:
        """Whether a message can be sent: there is a session that answered."""
        return self._ws is not None and self._sid is not None

    async def run(self, games: Callable[[], set[str]], handler: Handler) -> None:
        """Stay connected, reconnecting with a growing wait, until cancelled."""
        self._games = games
        attempt = 0
        while True:
            self._ready = False
            started = self._clock()
            try:
                await self._session(games, handler)
            except Exception as exc:
                logger.warning("push.lost", error_class=type(exc).__name__)
            handler.on_drop()
            if self._ready and self._clock() - started >= STEADY_SECONDS:
                attempt = 0
            wait = min(2**attempt, MAX_WAIT)
            attempt += 1
            await self._sleep(wait)

    async def aclose(self) -> None:
        """Close the HTTP client, which is this feed's own."""
        await self._http.aclose()

    async def resync(self, game: str) -> None:
        """Ask for a game's checkpoint again (it answers on the same connection)."""
        if self._ws is not None and self._sid:
            await self._subscribe(game)

    async def _session(self, games: Callable[[], set[str]], handler: Handler) -> None:
        host = (await self._http.get(HOST_URL)).json()
        url = (
            f"wss://{host['ip']}:{host['securePort']}/FastcastService/pubsub/profiles/12000"
            f"?TrafficManager-Token={host['token']}"
        )
        async with self._connect(
            url, max_size=None, open_timeout=15, close_timeout=CLOSE_TIMEOUT
        ) as ws:
            self._ws, self._sid, self._subscribed = ws, None, set()
            self._last = self._clock()
            try:
                await ws.send(json.dumps({"op": "C"}))
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), RECV_SECONDS)
                    except TimeoutError:
                        raw = None
                    if raw is not None:
                        self._last = self._clock()
                        await self._read(raw, handler)
                    await self._sync(games())
            finally:
                self._ws = self._sid = None

    async def _sync(self, games: set[str]) -> None:
        """Subscribe to the games that are live and not subscribed yet."""
        if self._sid:
            for game in sorted(games - self._subscribed):
                await self._subscribe(game)

    async def _subscribe(self, game: str) -> None:
        self._subscribed.add(game)
        await self._ws.send(json.dumps({"op": "S", "sid": self._sid, "tc": topic(game)}))

    async def _read(self, raw: str, handler: Handler) -> None:
        """One message that is not what it should be is skipped: the others still count."""
        try:
            message = json.loads(raw)
            if message.get("op") in ("H", "R", "P", "I"):
                message["tc"], message["mid"]
        except (ValueError, KeyError, AttributeError) as exc:
            logger.warning("push.message_malformed", error_class=type(exc).__name__)
            return
        await self._receive(message, handler)

    async def _receive(self, message: dict, handler: Handler) -> None:
        op = message.get("op")
        if op == "C":
            if message.get("rc") != 200:
                raise ConnectionError(f"session refused: {message.get('rc')}")
            self._sid, self._ready = message["sid"], True
        elif op == "S":
            if message.get("rc") != 200:
                logger.warning("push.subscription_refused", topic=message.get("tc"))
        elif op in ("H", "R", "P", "I"):
            game = message["tc"].removeprefix(TOPIC_PREFIX)
            if game in self._games():  # a finished game's topic still streams
                await self._game_message(op, game, message, handler)

    async def _game_message(self, op: str, game: str, message: dict, handler: Handler) -> None:
        try:
            if op == "I":
                handler.on_idle(game, message["mid"])
                return
            address = message["pl"] if op == "H" else pointed_at(message["pl"])
            if address is None:
                handler.on_patch(game, message["mid"], decode_payload(message["pl"]))
            else:
                answer = await asyncio.wait_for(self._http.get(address), CHECKPOINT_TIMEOUT)
                answer.raise_for_status()
                handler.on_checkpoint(game, message["mid"], answer.json())
        except Exception as exc:
            logger.warning("push.message_unreadable", game_id=game, error_class=type(exc).__name__)
            handler.on_game_drop(game, type(exc).__name__)
