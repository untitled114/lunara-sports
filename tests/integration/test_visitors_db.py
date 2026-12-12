"""The daily visitors summary on a real PostgreSQL: the same day of visits as the unit tests,
recorded through the API's own code, summed by the service, checked against the stored rows."""

from __future__ import annotations

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest
from api_src.db.models import PageView, Visitor
from api_src.services.visit_service import daily_summary, record_visit
from sqlalchemy import select

from tests.integration.conftest import requires_db

pytestmark = [requires_db, pytest.mark.asyncio]

# The day of visits the API's unit tests use (api/tests is not an importable package here).
_spec = importlib.util.spec_from_file_location(
    "visits_scenario", Path(__file__).parents[2] / "api/tests/visits_scenario.py"
)
scenario = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scenario)


async def test_the_summary_on_postgres_matches_the_rows_across_eastern_midnight(
    session_factory,
):
    DAY, expected_summary, record_all = (
        scenario.DAY,
        scenario.expected_summary,
        scenario.record_all,
    )

    async with session_factory() as session:
        await record_all(session, record_visit)
        visitors = (await session.execute(select(Visitor))).scalars().all()
        views = (await session.execute(select(PageView))).scalars().all()
        for day in (DAY, DAY + timedelta(days=1)):
            assert await daily_summary(session, day) == expected_summary(
                visitors, views, day
            )


async def test_ninety_days_later_the_day_is_gone_on_postgres(session_factory):
    from datetime import UTC, datetime, time

    from api_src.services.visit_service import delete_old_visits

    async with session_factory() as session:
        await scenario.record_all(session, record_visit)
        # Past 90 days for every page in the scenario (the last one is the next morning).
        later = datetime.combine(scenario.DAY + timedelta(days=92), time(9), UTC)
        stored_views = len((await session.execute(select(PageView))).scalars().all())
        assert await delete_old_visits(session, later) == stored_views
        assert (await session.execute(select(Visitor))).scalars().all() == []
        assert (await session.execute(select(PageView))).scalars().all() == []
