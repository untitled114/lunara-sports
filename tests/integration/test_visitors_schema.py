"""Migration 017 on a real PostgreSQL: visitors and their page views."""

from __future__ import annotations

import uuid

import asyncpg
import pytest

from tests.integration.conftest import requires_db

pytestmark = [requires_db, pytest.mark.asyncio]

COLUMNS = {
    ("visitors", "id", "uuid"),
    ("visitors", "first_seen", "timestamp with time zone"),
    ("visitors", "first_person_at", "timestamp with time zone"),
    ("visitors", "device", "character varying"),
    ("visitors", "country", "character varying"),
    ("visitors", "referrer_host", "character varying"),
    ("page_views", "id", "bigint"),
    ("page_views", "visitor_id", "uuid"),
    ("page_views", "viewed_at", "timestamp with time zone"),
    ("page_views", "path", "character varying"),
    ("page_views", "route", "character varying"),
    ("page_views", "person", "boolean"),
}


async def test_the_tables_have_their_columns(db):
    rows = await db.fetch(
        "SELECT table_name, column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name IN ('visitors', 'page_views')"
    )
    assert {
        (r["table_name"], r["column_name"], r["data_type"]) for r in rows
    } == COLUMNS


async def test_a_deleted_visitor_takes_its_page_views_and_devices_are_checked(db):
    vid = uuid.uuid4()
    await db.execute("INSERT INTO visitors (id, device) VALUES ($1, 'phone')", vid)
    await db.execute(
        "INSERT INTO page_views (visitor_id, path, route) VALUES ($1, '/standings', 'standings')",
        vid,
    )
    await db.execute("DELETE FROM visitors WHERE id = $1", vid)
    assert await db.fetchval("SELECT count(*) FROM page_views") == 0
    with pytest.raises(asyncpg.CheckViolationError):
        await db.execute(
            "INSERT INTO visitors (id, device) VALUES ($1, 'console')", uuid.uuid4()
        )
