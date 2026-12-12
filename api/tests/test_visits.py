"""Counting real people on the website: page views, the person signal and what is refused.

Requests use the site's own routes and the body the site's counter sends
(frontend/src/lib/visits.js). Every expected value comes from what the code stored.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from src.db.models import PageView, Visitor
from src.services import visit_service
from src.services.visit_service import VIEWS_PER_MINUTE, record_visit, route_name


@pytest.fixture(autouse=True)
def fresh_limits():
    visit_service.reset_limits()
    yield
    visit_service.reset_limits()


SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def view(visitor, path, device="phone", referrer=None):
    body = {"visitor_id": str(visitor), "type": "view", "path": path, "device": device}
    if referrer:
        body["referrer"] = referrer
    return body


def person(visitor, path):
    return {"visitor_id": str(visitor), "type": "person", "path": path}


SITE = "https://www.lunara-app.com"


async def send(client, body, country="US", ua=SAFARI, origin=SITE):
    raw = body if isinstance(body, str) else json.dumps(body)
    return await client.post(
        "/visits",
        content=raw,
        headers={
            "content-type": "text/plain",
            "cf-ipcountry": country,
            "user-agent": ua,
            **({"origin": origin} if origin else {}),
        },
    )


async def stored(session):
    visitors = (await session.execute(select(Visitor))).scalars().all()
    views = (await session.execute(select(PageView).order_by(PageView.id))).scalars().all()
    return visitors, views


async def test_a_page_view_stores_the_visitor_and_the_page(client, seeded_session):
    v = uuid.uuid4()
    r = await send(client, view(v, "/game/401909317", referrer="www.google.com"))
    assert r.status_code == 204 and r.content == b""
    visitors, views = await stored(seeded_session)
    assert [(x.id, x.device, x.country, x.referrer_host, x.first_person_at) for x in visitors] == [
        (v, "phone", "US", "www.google.com", None)
    ]
    assert [(x.visitor_id, x.path, x.route, x.person) for x in views] == [
        (v, "/game/401909317", "game", False)
    ]


@pytest.mark.parametrize(
    ("path", "route"),
    [
        ("/", "home"),
        ("/scoreboard", "scoreboard"),
        ("/game/401909317", "game"),
        ("/standings", "standings"),
        ("/teams", "teams"),
        ("/team/CLE", "team"),
        ("/schedule", "schedule"),
        ("/players", "players"),
        ("/player/4066261", "player"),
        ("/stats", "stats"),
        ("/stats/leaders/pts", "leaders"),
        ("/terms", "terms"),
        ("/privacy", "privacy"),
        ("/admin", "other"),
        ("/standings/", "standings"),
        ("/Standings", "standings"),
        ("/game/401909317/", "game"),
    ],
)
def test_every_site_route_has_its_name(path, route):
    assert route_name(path) == route


async def test_the_query_and_fragment_are_not_kept(client, seeded_session):
    await send(client, view(uuid.uuid4(), "/players?team=NY#top"))
    _, views = await stored(seeded_session)
    assert [(x.path, x.route) for x in views] == [("/players", "players")]


async def test_the_person_signal_marks_the_page_and_the_first_time_once(client, seeded_session):
    v = uuid.uuid4()
    await send(client, view(v, "/standings"))
    await send(client, view(v, "/players"))
    await send(client, person(v, "/players"))
    visitors, views = await stored(seeded_session)
    first = visitors[0].first_person_at
    assert first is not None
    assert [(x.path, x.person) for x in views] == [("/standings", False), ("/players", True)]
    await send(client, view(v, "/stats"))
    await send(client, person(v, "/stats"))
    visitors, views = await stored(seeded_session)
    assert visitors[0].first_person_at == first
    assert [x.person for x in views] == [False, True, True]


async def test_a_person_signal_for_a_visitor_with_no_page_views_left_stores_nothing(
    client, seeded_session
):
    v = uuid.uuid4()
    seeded_session.add(Visitor(id=v, device="desktop"))
    await seeded_session.commit()
    await send(client, person(v, "/standings"))
    visitors, views = await stored(seeded_session)
    assert visitors[0].first_person_at is None and views == []


async def test_a_person_signal_from_an_unknown_visitor_stores_nothing(client, seeded_session):
    await send(client, person(uuid.uuid4(), "/standings"))
    assert await stored(seeded_session) == ([], [])


@pytest.mark.parametrize("country", ["XX", "T1", "usa", "", "1A"])
async def test_unknown_tor_or_malformed_countries_store_none(client, seeded_session, country):
    await send(client, view(uuid.uuid4(), "/"), country=country)
    visitors, _ = await stored(seeded_session)
    assert visitors[0].country is None


@pytest.mark.parametrize(
    "ua",
    [
        "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        "python-requests/2.32.3",
        "curl/8.5.0",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "HeadlessChrome/120.0.0.0 Safari/537.36",
        "",
    ],
)
async def test_bots_and_tools_are_not_counted(client, seeded_session, ua):
    r = await send(client, view(uuid.uuid4(), "/"), ua=ua)
    assert r.status_code == 204
    assert await stored(seeded_session) == ([], [])


V = str(uuid.UUID(int=1))


@pytest.mark.parametrize(
    "body",
    [
        "hello",
        "[1, 2]",
        json.dumps({"visitor_id": 5, "type": "view", "path": "/", "device": "phone"}),
        json.dumps({"visitor_id": "not-a-uuid", "type": "view", "path": "/", "device": "phone"}),
        json.dumps(
            {"visitor_id": V, "type": "view", "path": "/" + "a" * 10_000, "device": "phone"}
        ),
        json.dumps({"visitor_id": V, "type": "view", "path": "/" + "a" * 300, "device": "phone"}),
        json.dumps({"visitor_id": V, "type": "view", "path": "https://x", "device": "phone"}),
        json.dumps({"visitor_id": V, "type": "view", "path": 5, "device": "phone"}),
        json.dumps({"visitor_id": V, "type": "view", "path": "standings", "device": "phone"}),
        json.dumps({"visitor_id": V, "type": "view", "path": "//evil.example", "device": "phone"}),
        json.dumps({"visitor_id": V, "type": "view", "path": "/", "device": "console"}),
        json.dumps({"visitor_id": V, "type": "click", "path": "/", "device": "phone"}),
        json.dumps(
            {"visitor_id": V, "type": "view", "path": "/", "device": "phone", "pad": "x" * 3000}
        ),
    ],
)
async def test_malformed_or_hostile_bodies_store_nothing_and_still_answer_204(
    client, seeded_session, body
):
    r = await send(client, body)
    assert r.status_code == 204 and r.content == b""
    assert await stored(seeded_session) == ([], [])


@pytest.mark.parametrize(
    ("referrer", "kept"),
    [
        ("news.ycombinator.com", "news.ycombinator.com"),
        ("WWW.Reddit.com", "www.reddit.com"),
        ("www.lunara-app.com", None),
        ("lunara-app.com", None),
        ("not a host!", None),
    ],
)
async def test_the_referring_site_is_a_host_name_and_never_the_site_itself(
    client, seeded_session, referrer, kept
):
    await send(client, view(uuid.uuid4(), "/", referrer=referrer))
    visitors, views = await stored(seeded_session)
    assert visitors[0].referrer_host == kept and len(views) == 1


async def test_a_returning_visitor_keeps_its_first_device_country_and_referrer(
    client, seeded_session
):
    v = uuid.uuid4()
    await send(client, view(v, "/", device="phone", referrer="www.google.com"), country="US")
    await send(client, view(v, "/standings", device="desktop", referrer="t.co"), country="CA")
    visitors, views = await stored(seeded_session)
    assert [(x.device, x.country, x.referrer_host) for x in visitors] == [
        ("phone", "US", "www.google.com")
    ]
    assert len(views) == 2


async def test_one_visitor_is_limited_to_a_number_of_page_views_a_minute(seeded_session):
    v = uuid.uuid4()
    start = datetime(2026, 11, 27, 19, 0, tzinfo=UTC)
    for i in range(VIEWS_PER_MINUTE + 5):
        await record_visit(
            seeded_session, view(v, "/scoreboard"), "US", SAFARI, now=start + timedelta(seconds=i)
        )
    _, views = await stored(seeded_session)
    assert len(views) == VIEWS_PER_MINUTE
    await record_visit(
        seeded_session, view(v, "/scoreboard"), "US", SAFARI, now=start + timedelta(seconds=95)
    )
    _, views = await stored(seeded_session)
    assert len(views) == VIEWS_PER_MINUTE + 1


# The household link: a private token only the household has; a right token answers 204.


@pytest.fixture
def household(monkeypatch):
    from src.config import Settings
    from src.services import visit_service

    token = secrets.token_urlsafe(24)
    monkeypatch.setattr(visit_service, "_settings", Settings(household_token=token))
    return token


async def test_the_household_link_answers_204_for_the_right_token_only(client, household):
    assert (
        await client.post(
            "/visits/household", content=household, headers={"content-type": "text/plain"}
        )
    ).status_code == 204
    wrong = household[:-1] + ("a" if household[-1] != "a" else "b")
    assert (
        await client.post(
            "/visits/household", content=wrong, headers={"content-type": "text/plain"}
        )
    ).status_code == 404
    assert (await client.post("/visits/household", content="")).status_code == 404
    assert (await client.get("/visits/household", params={"token": household})).status_code == 405


async def test_without_a_token_configured_every_household_check_fails(client, monkeypatch):
    from src.config import Settings
    from src.services import visit_service

    monkeypatch.setattr(visit_service, "_settings", Settings(household_token=""))
    for token in ("", "anything"):
        r = await client.post(
            "/visits/household", content=token, headers={"content-type": "text/plain"}
        )
        assert r.status_code == 404


async def test_the_token_is_compared_in_constant_time(client, household, monkeypatch):
    from src.services import visit_service

    seen = []
    real = visit_service.hmac.compare_digest
    monkeypatch.setattr(
        visit_service.hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b)
    )
    await client.post(
        "/visits/household", content=household, headers={"content-type": "text/plain"}
    )
    assert seen == [1]


async def test_the_token_comes_from_the_environment(client, monkeypatch):
    from src.services import visit_service

    token = secrets.token_urlsafe(24)
    monkeypatch.setenv("HOUSEHOLD_TOKEN", token)
    monkeypatch.setattr(visit_service, "_settings", None)
    assert (
        await client.post(
            "/visits/household", content=token, headers={"content-type": "text/plain"}
        )
    ).status_code == 204


# The daily summary for the server's report (Eastern days, people only, the household never sends).


async def _summary_rows(session):
    visitors, views = await stored(session)
    return visitors, views


async def test_the_daily_summary_matches_the_stored_rows_on_both_sides_of_midnight(seeded_session):
    from src.services.visit_service import daily_summary
    from tests.visits_scenario import DAY, B, E, expected_summary, record_all

    await record_all(seeded_session, record_visit)
    visitors, views = await _summary_rows(seeded_session)
    for day in (DAY, DAY + timedelta(days=1)):
        got = await daily_summary(seeded_session, day)
        assert got == expected_summary(visitors, views, day)
    nov27 = await daily_summary(seeded_session, DAY)
    # B only loaded a page: its country, referrer and page appear nowhere.
    b = next(v for v in visitors if v.id == B)
    b_route = next(p.route for p in views if p.visitor_id == B)
    assert b.country not in {c["country"] for c in nov27["countries"]}
    assert b.referrer_host not in {r["host"] for r in nov27["referrers"]}
    assert b_route not in {p["route"] for p in nov27["top_pages"]}
    # E first acted just after midnight on a page opened at 23:58: a new person on that day,
    # not a returning one, and absent from the next day.
    e = next(v for v in visitors if v.id == E)
    assert e.referrer_host in {r["host"] for r in nov27["referrers"]}
    nov28 = await daily_summary(seeded_session, DAY + timedelta(days=1))
    # Back the next morning, E is returning there, not new a second time.
    assert e.referrer_host not in {r["host"] for r in nov28["referrers"]}


REPORT = "/internal/visitors/daily"


@pytest.fixture
def report_secret(monkeypatch):
    from src.config import Settings
    from src.services import visit_service

    secret = secrets.token_urlsafe(24)
    monkeypatch.setattr(visit_service, "_settings", Settings(visitor_report_token=secret))
    return secret


async def test_the_internal_route_serves_the_summary_and_checks_the_date(
    client, seeded_session, report_secret
):
    from tests.visits_scenario import DAY, expected_summary, record_all

    await record_all(seeded_session, record_visit)
    visitors, views = await _summary_rows(seeded_session)
    headers = {"x-report-token": report_secret}
    r = await client.get(REPORT, params={"date": DAY.isoformat()}, headers=headers)
    assert r.status_code == 200 and r.json() == expected_summary(visitors, views, DAY)
    for params in ({}, {"date": "27-11-2026"}, {"date": "2026-13-01"}):
        assert (await client.get(REPORT, params=params, headers=headers)).status_code == 422


async def test_the_internal_route_answers_404_without_the_report_secret(client, report_secret):
    wrong = report_secret[:-1] + ("a" if report_secret[-1] != "a" else "b")
    day = {"date": "2026-11-27"}
    for headers in ({}, {"x-report-token": ""}, {"x-report-token": wrong}):
        assert (await client.get(REPORT, params=day, headers=headers)).status_code == 404
        # No date either: still 404, so the route cannot be told apart from a missing one.
        assert (await client.get(REPORT, headers=headers)).status_code == 404
    # The secret counts only in its header, never in the address.
    assert (await client.get(REPORT, params={**day, "token": report_secret})).status_code == 404


async def test_without_a_report_secret_configured_the_internal_route_is_closed(client, monkeypatch):
    from src.config import Settings
    from src.services import visit_service

    monkeypatch.setattr(visit_service, "_settings", Settings(visitor_report_token=""))
    for headers in ({}, {"x-report-token": ""}, {"x-report-token": "anything"}):
        r = await client.get(REPORT, params={"date": "2026-11-27"}, headers=headers)
        assert r.status_code == 404


async def test_the_report_secret_comes_from_the_environment_and_is_compared_in_constant_time(
    client, monkeypatch
):
    from src.services import visit_service

    secret = secrets.token_urlsafe(24)
    monkeypatch.setenv("VISITOR_REPORT_TOKEN", secret)
    monkeypatch.setattr(visit_service, "_settings", None)
    seen = []
    real = visit_service.hmac.compare_digest
    monkeypatch.setattr(
        visit_service.hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b)
    )
    headers = {"x-report-token": secret}
    r = await client.get(REPORT, params={"date": "2026-11-27"}, headers=headers)
    assert r.status_code == 200 and seen == [1]


# Ninety days, then gone.


async def test_page_views_older_than_90_days_go_and_so_do_visitors_left_with_none(seeded_session):
    from src.services.visit_service import delete_old_visits

    now = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
    old, recent = uuid.uuid4(), uuid.uuid4()
    await record_visit(
        seeded_session, view(old, "/standings"), "US", SAFARI, now=now - timedelta(days=91)
    )
    await record_visit(
        seeded_session, view(recent, "/standings"), "US", SAFARI, now=now - timedelta(days=91)
    )
    await record_visit(
        seeded_session, view(recent, "/players"), "US", SAFARI, now=now - timedelta(days=89)
    )
    _, before = await stored(seeded_session)
    old_views = [p for p in before if p.viewed_at.replace(tzinfo=UTC) < now - timedelta(days=90)]
    deleted = await delete_old_visits(seeded_session, now)
    visitors, views = await stored(seeded_session)
    assert deleted == len(old_views) > 0
    assert [v.id for v in visitors] == [recent]
    assert [(p.visitor_id, p.path) for p in views] == [(recent, "/players")]


@pytest.mark.parametrize(
    ("now_et", "hours"),
    [
        ((2026, 11, 27, 3, 59), 1 / 60),
        ((2026, 11, 27, 4, 0), 24),
        ((2026, 11, 27, 23, 0), 5),
        ((2027, 3, 13, 23, 0), 4),  # the night clocks spring forward: 04:00 EDT is 4 real hours on
    ],
)
def test_the_job_waits_until_the_next_4am_eastern(now_et, hours):
    from zoneinfo import ZoneInfo

    from src.services.visit_service import seconds_until_next_run

    now = datetime(*now_et, tzinfo=ZoneInfo("America/New_York")).astimezone(UTC)
    assert seconds_until_next_run(now) == pytest.approx(hours * 3600)


async def test_the_job_survives_a_database_error_and_runs_again(monkeypatch):
    import asyncio

    from src.services import visit_service

    calls, warnings = [], []

    class Broken:
        async def __aenter__(self):
            calls.append(1)
            raise RuntimeError("database is down")

        async def __aexit__(self, *exc):
            return False

    async def fake_sleep(seconds):
        if len(calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(visit_service, "get_session_factory", lambda: Broken)
    monkeypatch.setattr(visit_service.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(visit_service.logger, "warning", lambda event, **kw: warnings.append(event))
    with pytest.raises(asyncio.CancelledError):
        await visit_service.run_visit_retention()
    assert len(calls) == 2 and warnings == ["visits.retention_failed"] * 2


# Limits: the view a person signal marks, the addresses that count, the per-minute caps, a
# database error and the startup cleanup.


async def test_a_person_signal_marks_only_a_recent_view_of_the_same_page(client, seeded_session):
    v = uuid.uuid4()
    month_ago = datetime.now(UTC) - timedelta(days=30)
    await record_visit(seeded_session, view(v, "/standings"), "US", SAFARI, now=month_ago)
    await send(client, person(v, "/standings"))
    await send(client, person(v, "/players"))
    visitors, views = await stored(seeded_session)
    assert visitors[0].first_person_at is None
    assert [p.person for p in views] == [False]


@pytest.mark.parametrize(
    "origin", ["https://preview.example.com", "http://localhost:3000", "null", None]
)
async def test_only_the_sites_own_address_is_counted(client, seeded_session, origin):
    await send(client, view(uuid.uuid4(), "/standings"), origin=origin)
    assert await stored(seeded_session) == ([], [])


async def test_the_bare_domain_counts_too(client, seeded_session):
    await send(client, view(uuid.uuid4(), "/standings"), origin="https://lunara-app.com")
    visitors, _ = await stored(seeded_session)
    assert len(visitors) == 1


async def test_new_visitors_and_all_page_views_are_capped_per_minute(seeded_session, monkeypatch):
    monkeypatch.setattr(visit_service, "NEW_VISITORS_PER_MINUTE", 3)
    monkeypatch.setattr(visit_service, "ALL_VIEWS_PER_MINUTE", 5)
    start = datetime(2026, 11, 27, 19, 0, tzinfo=UTC)
    ids = [uuid.uuid4() for _ in range(visit_service.NEW_VISITORS_PER_MINUTE + 2)]
    for i, v in enumerate(ids):
        await record_visit(
            seeded_session, view(v, "/"), "US", SAFARI, now=start + timedelta(seconds=i)
        )
    visitors, views = await stored(seeded_session)
    assert len(visitors) == visit_service.NEW_VISITORS_PER_MINUTE
    kept = [v.id for v in visitors]
    for i in range(visit_service.ALL_VIEWS_PER_MINUTE):
        await record_visit(
            seeded_session,
            view(kept[0], "/standings"),
            "US",
            SAFARI,
            now=start + timedelta(seconds=10 + i),
        )
    _, views = await stored(seeded_session)
    assert len(views) == visit_service.ALL_VIEWS_PER_MINUTE
    later = start + timedelta(minutes=2)
    await record_visit(seeded_session, view(uuid.uuid4(), "/"), "US", SAFARI, now=later)
    visitors, _ = await stored(seeded_session)
    assert len(visitors) == visit_service.NEW_VISITORS_PER_MINUTE + 1


async def test_a_database_error_still_answers_204_and_is_logged_as_a_warning(client, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from src.routers import visits as visits_router

    warnings = []

    async def broken(*args, **kwargs):
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    monkeypatch.setattr(visits_router, "record_visit", broken)
    monkeypatch.setattr(visits_router.logger, "warning", lambda event, **kw: warnings.append(event))
    r = await send(client, view(uuid.uuid4(), "/standings"))
    assert r.status_code == 204 and warnings == ["visits.store_failed"]


async def test_the_job_runs_once_at_startup_and_deletes_what_is_old(engine, monkeypatch):
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    old = datetime.now(UTC) - timedelta(days=91)
    async with factory() as s:
        await record_visit(s, view(uuid.uuid4(), "/standings"), "US", SAFARI, now=old)
    done = []

    async def stop(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(visit_service, "get_session_factory", lambda: factory)
    monkeypatch.setattr(visit_service.asyncio, "sleep", stop)
    monkeypatch.setattr(visit_service.logger, "info", lambda event, **kw: done.append((event, kw)))
    with pytest.raises(asyncio.CancelledError):
        await visit_service.run_visit_retention()
    async with factory() as s:
        assert await stored(s) == ([], [])
    assert done and done[0][0] == "visits.retention_done" and done[0][1]["deleted"] > 0
