"""What the push feed tells the sink at every message of a recorded game.

The cross-service tests (tests/integration) cannot load the push modules next to the API, so they
use these steps from a file. From the ``ingestion`` directory:

    python -m tests.push_steps      # writes tests/integration/fixtures/pushed_<game>.json.gz

``test_push_steps.py`` checks that the files are what the code gives today."""

from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path
from unittest.mock import AsyncMock

from src.push.feed import PushFeed
from tests.push_replay import RECORDED

OUT = Path(__file__).resolve().parents[2] / "tests" / "integration" / "fixtures"
STEP_GAMES = ("401910064", "401910065")


class _Connection:
    connected = True

    def silence(self) -> float:
        return 0.0


class _Sink:
    def __init__(self) -> None:
        self.plays: list[dict] = []
        self.gone: list[str] = []

    def produce(self, topic: str, key: str, value: dict) -> None:
        # polled_at is the time of the replay: not part of the recording, and not stored
        self.plays.append({k: v for k, v in value.items() if k != "polled_at"})

    def retract(self, game_id: str, play_ids: list[str]) -> None:
        self.gone += play_ids

    def take(self) -> dict:
        step, self.plays, self.gone = {"plays": self.plays, "gone": self.gone}, [], []
        return step


def steps(game: str) -> list[dict]:
    """The steps of a game that tell the sink anything; the first is the checkpoint."""
    rec, sink = json.loads(json.dumps(RECORDED[game])), _Sink()
    feed = PushFeed(_Connection(), sink, settings=None, http=AsyncMock(), mode="on")
    feed.set_live({game})
    feed.on_checkpoint(game, rec["checkpoint"]["mid"], rec["checkpoint"]["data"])
    out = [sink.take()]
    for m in rec["messages"]:
        if m["op"] == "I":
            feed.on_idle(game, m["mid"])
        elif "checkpoint" in m:
            feed.on_checkpoint(game, m["mid"], m["checkpoint"])
        else:
            feed.on_patch(game, m["mid"], m["ops"])
        step = sink.take()
        if step["plays"] or step["gone"]:
            out.append(step)
    return out


def path(game: str) -> Path:
    return OUT / f"pushed_{game}.json.gz"


async def main() -> None:
    for game in STEP_GAMES:
        body = json.dumps(steps(game), separators=(",", ":")).encode()
        path(game).write_bytes(gzip.compress(body, mtime=0))


if __name__ == "__main__":
    asyncio.run(main())
