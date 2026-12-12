"""The steps file of the cross-service tests is what the push feed says today."""

from __future__ import annotations

import gzip
import json

import pytest

from tests.push_steps import STEP_GAMES, path, steps


@pytest.mark.asyncio
@pytest.mark.parametrize("game", STEP_GAMES)
async def test_the_steps_file_is_what_the_feed_says(game):
    assert json.loads(gzip.decompress(path(game).read_bytes())) == steps(game)
