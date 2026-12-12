"""The visitors and page views tables, as the ORM declares them (migration 017 in PostgreSQL)."""

from sqlalchemy import inspect


async def test_visitors_and_page_views_have_their_columns(engine):
    async with engine.connect() as conn:
        cols = await conn.run_sync(
            lambda c: {
                t: {col["name"] for col in inspect(c).get_columns(t)}
                for t in ("visitors", "page_views")
            }
        )
    assert cols["visitors"] == {
        "id",
        "first_seen",
        "first_person_at",
        "device",
        "country",
        "referrer_host",
    }
    assert cols["page_views"] == {"id", "visitor_id", "viewed_at", "path", "route", "person"}
