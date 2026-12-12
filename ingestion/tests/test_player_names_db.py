"""Migration 019 makes the stored names what the reader says, on two real games' stored plays.

ORL @ DET and NO @ POR of 2026-11-29 as the production API listed them before: Tristan da Silva
without a name, timeouts and team rebounds with a "player".
Needs TEST_DATABASE_URL (see test_reconcile_db.py); skipped without it.
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime
from pathlib import Path

import pytest

from src.collectors.playbyplay import _extract_player_name

from .test_reconcile_db import DSN, ROOT, conn  # noqa: F401

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set"),
]

FIX = Path(__file__).parent / "fixtures" / "names"
MIGRATION = (ROOT / "storage/postgres/migrations/019_player_names.sql").read_text
COLUMNS = (
    "game_id", "espn_play_id", "sequence_number", "quarter", "clock", "event_type", "description",
    "team", "player_name", "home_score", "away_score", "espn_order", "scoring_play", "score_value",
)  # fmt: skip


async def _seed(conn) -> list[dict]:  # noqa: F811
    plays = []
    for path in sorted(FIX.glob("stored_*.json.gz")):
        stored = json.loads(gzip.decompress(path.read_bytes()))
        game = stored["game"]
        await conn.execute(
            "INSERT INTO games (id, home_team, away_team, status, home_score, away_score,"
            " start_time, venue) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            game["id"], game["home_team"], game["away_team"], game["status"], game["home_score"],
            game["away_score"], datetime.fromisoformat(game["start_time"]), game["venue"],
        )  # fmt: skip
        plays += stored["plays"]
    slots = ", ".join(f"${i + 1}" for i in range(len(COLUMNS)))
    await conn.executemany(
        f"INSERT INTO plays ({', '.join(COLUMNS)}) VALUES ({slots})",
        [tuple(p[c] for c in COLUMNS) for p in plays],
    )
    return plays


async def _names(conn) -> dict[str, tuple]:  # noqa: F811
    rows = await conn.fetch("SELECT espn_play_id, player_name, description, updated_at FROM plays")
    return {r["espn_play_id"]: (r["player_name"], r["description"], r["updated_at"]) for r in rows}


async def test_the_stored_names_become_what_the_reader_says(conn):  # noqa: F811
    plays = await _seed(conn)
    wrong = {
        p["espn_play_id"]
        for p in plays
        if p["player_name"] != _extract_player_name(p["description"])
    }
    nameless = [p for p in plays if p["description"].startswith("Tristan da Silva ")]
    assert nameless and all(p["player_name"] is None for p in nameless)
    assert any(p["player_name"] == "Trail Blazers" for p in plays)
    assert any((p["player_name"] or "").endswith(" Full") for p in plays)
    before = await _names(conn)

    await conn.execute(MIGRATION())

    after = await _names(conn)
    assert {k: n for k, (n, _, _) in after.items()} == {
        k: _extract_player_name(text) for k, (_, text, _) in after.items()
    }
    # what changed says so, and nothing else was touched
    assert {k for k in after if after[k][2] > before[k][2]} == wrong
    assert 0 < len(wrong) < len(plays) / 10


async def test_a_second_run_changes_nothing(conn):  # noqa: F811
    await _seed(conn)
    await conn.execute(MIGRATION())
    first = await _names(conn)
    await conn.execute(MIGRATION())
    assert await _names(conn) == first
