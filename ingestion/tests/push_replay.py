"""Replays a recorded ESPN push session (tests/fixtures/push) over a fake connection.

The messages' operations, numbers and times are ESPN's; only the JSON envelope is rebuilt
around them, as ESPN sends it."""

from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path

FIX = Path(__file__).parent / "fixtures" / "push"


def _load(name: str) -> dict:
    return json.loads(gzip.decompress((FIX / f"{name}.json.gz").read_bytes()))


# Three games of 2026-11-30: LAL @ HOU, BOS @ DAL (its stream has pointer messages) and
# NO @ SAC from before tip-off (its checkpoint has no plays yet).
GAMES = ("401910064", "401910065", "401910067")
RECORDED = {g: _load(f"push_{g}") for g in GAMES}
SUMMARIES = {g: _load(f"summaries_{g}")["summaries"] for g in GAMES}
GAME = "401910064"
PUSH = RECORDED[GAME]
SECOND = "401910065"
PUSH_SECOND = RECORDED[SECOND]
TOPIC = f"gp-basketball-nba-{GAME}"
HOST = {"ip": "push.example", "token": "a-token", "securePort": 9573}


def wire(message: dict, topic: str = TOPIC) -> str:
    body = {"op": message["op"], "tc": topic, "mid": message["mid"]}
    if message["op"] == "I":
        body["pl"] = "0"
    elif "checkpoint" in message:  # a pointer: the change is only in that checkpoint
        body["pl"] = json.dumps({"useCDN": True, "eventId": "0", "edgeUrl": message["edge"]})
    else:
        body["pl"] = json.dumps({"ts": 1, "~c": 0, "pl": message["ops"]})
    return json.dumps(body)


class FakeSocket:
    """A socket the test feeds. ``sent`` is what the client said; ``None`` ends the session."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed = False

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def recv(self) -> str:
        item = await self.incoming.get()
        if item is None:
            raise ConnectionError("closed by the server")
        return item

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    def put(self, message: dict) -> None:
        self.incoming.put_nowait(json.dumps(message))

    def subscriptions(self) -> list[str]:
        return [m["tc"] for m in self.sent if m["op"] == "S"]


class FakeHttp:
    """Answers the host address and the checkpoint; ``fail_checkpoint``: the next answers
    to a checkpoint, an exception to raise or an ``Answer``."""

    def __init__(self) -> None:
        self.checkpoints: dict[str, dict] = {}
        self.fail_checkpoint: list[Exception] = []
        self.urls: list[str] = []

    async def get(self, url: str, params=None):
        self.urls.append(url)
        if "websockethost" in url:
            return Answer(HOST)
        if self.fail_checkpoint:
            answer = self.fail_checkpoint.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return Answer(self.checkpoints[url])


class Answer:
    def __init__(self, body, error: Exception | None = None) -> None:
        self._body, self._error = body, error

    def raise_for_status(self) -> None:
        if self._error:
            raise self._error

    def json(self):
        return self._body
