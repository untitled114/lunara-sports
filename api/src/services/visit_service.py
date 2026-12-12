"""Counting real people on the website.

The site's counter (frontend/src/lib/visits.js) sends one page view per page and one person
signal on the first scroll, click, tap or key press. A visitor is the random id the site keeps
in the browser. No IP address, name or cookie is stored; the country comes from Cloudflare's
CF-IPCountry header. Anything malformed is dropped without saying why.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import uuid
from collections import deque
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import and_, delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..db.models import PageView, Visitor
from ..db.session import get_session_factory

logger = structlog.get_logger(__name__)

_settings: Settings | None = None


def _get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def _token_ok(token: str | None, expected: str) -> bool:
    """True only for the configured secret, compared in constant time; none set opens nothing."""
    if not expected or not token:
        return False
    return hmac.compare_digest(token.encode(), expected.encode())


def household_token_ok(token: str | None) -> bool:
    """True only for the configured household token; nothing works while none is set."""
    return _token_ok(token, _get_settings().household_token)


def report_token_ok(token: str | None) -> bool:
    """True only for the configured daily-summary secret; nothing works while none is set."""
    return _token_ok(token, _get_settings().visitor_report_token)


ET = ZoneInfo("America/New_York")
MAX_BODY = 2048
RETENTION = timedelta(days=90)
RUN_AT = time(4, 0)  # Eastern, after the night's last final
MAX_PATH = 200
VIEWS_PER_MINUTE = 30  # one visitor
# Everyone together: anonymous writes into a shared database stay bounded even if a script
# rotates visitor ids. One API worker, so a process-wide window is the whole site's.
NEW_VISITORS_PER_MINUTE = 60
ALL_VIEWS_PER_MINUTE = 600
# A person signal marks a view of the same page from at most this long ago.
PERSON_WINDOW = timedelta(hours=24)
# Only the site itself is counted: previews, local builds and scripts without it are not.
SITE_ORIGINS = ("https://www.lunara-app.com", "https://lunara-app.com")
DEVICES = ("phone", "desktop")
SITE_HOST = "lunara-app.com"

# The site's routes (frontend/src/App.jsx), in match order; anything else is "other".
ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("home", re.compile(r"^/$")),
    ("scoreboard", re.compile(r"^/scoreboard$")),
    ("game", re.compile(r"^/game/[^/]+$")),
    ("standings", re.compile(r"^/standings$")),
    ("teams", re.compile(r"^/teams$")),
    ("team", re.compile(r"^/team/[^/]+$")),
    ("schedule", re.compile(r"^/schedule$")),
    ("players", re.compile(r"^/players$")),
    ("player", re.compile(r"^/player/[^/]+$")),
    ("stats", re.compile(r"^/stats$")),
    ("leaders", re.compile(r"^/stats/leaders/[^/]+$")),
    ("terms", re.compile(r"^/terms$")),
    ("privacy", re.compile(r"^/privacy$")),
)

BOT_AGENT = re.compile(
    r"bot|crawl|spider|slurp|headless|python|curl|wget|httpclient|java/|go-http|okhttp|axios|"
    r"node-fetch|scrapy|phantom|lighthouse",
    re.I,
)
COUNTRY = re.compile(r"^[A-Z]{2}$")
HOST = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
PATH = re.compile(r"^/(?!/)[\x21-\x7e]*$")


def route_name(path: str) -> str:
    """The route a path belongs to, by the site's own route table (which, like the site's
    router, ignores a trailing slash and capitals)."""
    key = path.lower().rstrip("/") or "/"
    for name, pattern in ROUTES:
        if pattern.match(key):
            return name
    return "other"


_new_visitors: deque[datetime] = deque()
_all_views: deque[datetime] = deque()


def reset_limits() -> None:
    _new_visitors.clear()
    _all_views.clear()


def _room(window: deque[datetime], cap: int, now: datetime) -> bool:
    """True while fewer than `cap` events happened in the minute before `now`."""
    while window and window[0] <= now - timedelta(minutes=1):
        window.popleft()
    return len(window) < cap


def parse_body(raw: bytes) -> dict | None:
    """The counter's JSON body, or None for anything else (size, encoding, shape)."""
    if len(raw) > MAX_BODY:
        return None
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _clean_path(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    path = value.split("?", 1)[0].split("#", 1)[0]
    if len(path) > MAX_PATH or not PATH.match(path):
        return None
    return path


def _country(header: str | None) -> str | None:
    value = (header or "").strip()
    if not COUNTRY.match(value) or value in ("XX", "T1"):
        return None
    return value


def _referrer(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    host = value.strip().lower()
    if len(host) > 100 or not HOST.match(host):
        return None
    if host == SITE_HOST or host.endswith("." + SITE_HOST):
        return None
    return host


def _visitor_id(value: object) -> uuid.UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def record_visit(
    session: AsyncSession,
    body: dict,
    country_header: str | None,
    user_agent: str | None,
    now: datetime | None = None,
) -> bool:
    """Store one page view or person signal; False when it was dropped."""
    now = now or datetime.now(UTC)
    if not user_agent or BOT_AGENT.search(user_agent):
        return False
    vid = _visitor_id(body.get("visitor_id"))
    path = _clean_path(body.get("path"))
    kind = body.get("type")
    if vid is None or path is None or kind not in ("view", "person"):
        return False

    visitor = await session.get(Visitor, vid)
    if kind == "person":
        if visitor is None:
            return False
        latest = (
            await session.execute(
                select(PageView)
                .where(
                    PageView.visitor_id == vid,
                    PageView.path == path,
                    PageView.viewed_at > now - PERSON_WINDOW,
                )
                .order_by(PageView.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest is None:
            return False
        latest.person = True
        if visitor.first_person_at is None:
            visitor.first_person_at = now
        await session.commit()
        return True

    device = body.get("device")
    if device not in DEVICES:
        return False
    if visitor is None:
        if not _room(_new_visitors, NEW_VISITORS_PER_MINUTE, now):
            return False
        visitor = Visitor(
            id=vid,
            first_seen=now,
            device=device,
            country=_country(country_header),
            referrer_host=_referrer(body.get("referrer")),
        )
        session.add(visitor)
        # The visitor's row must exist before its first page view references it.
        await session.flush()
    else:
        recent = await session.scalar(
            select(func.count())
            .select_from(PageView)
            .where(PageView.visitor_id == vid, PageView.viewed_at > now - timedelta(minutes=1))
        )
        if recent >= VIEWS_PER_MINUTE:
            return False
    if not _room(_all_views, ALL_VIEWS_PER_MINUTE, now):
        await session.rollback()
        return False
    session.add(PageView(visitor_id=vid, viewed_at=now, path=path, route=route_name(path)))
    await session.commit()
    if visitor.first_seen == now:
        _new_visitors.append(now)
    _all_views.append(now)
    return True


def _ranked(rows, key: str) -> list[dict]:
    return sorted(({key: k, "people": n} for k, n in rows), key=lambda x: (-x["people"], x[key]))


async def daily_summary(session: AsyncSession, day: date) -> dict:
    """One Eastern day for the daily report: people (visitors with a page marked as a person's that day),
    new people (no page of theirs was a person's before the day) and returning ones,
    their page views, devices, pages, countries, and the sites that sent the day's new people.
    Visitors who only loaded pages are not people. Everything is counted in the database."""
    start = datetime.combine(day, time(0), ET).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(0), ET).astimezone(UTC)
    window = and_(PageView.viewed_at >= start, PageView.viewed_at < end)
    people_ids = select(PageView.visitor_id).where(window, PageView.person.is_(True)).distinct()
    is_person = Visitor.id.in_(people_ids)
    # New: no page of theirs was a person's before this day. (A late signal can mark the
    # previous evening's page; they are new on that day only.) first_person_at keeps visitors
    # whose earliest pages were already deleted after 90 days from counting as new again.
    is_new = and_(
        Visitor.first_person_at >= start,
        ~exists().where(
            PageView.visitor_id == Visitor.id,
            PageView.person.is_(True),
            PageView.viewed_at < start,
        ),
    )

    async def count(stmt) -> int:
        return await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0

    people = await count(people_ids)
    new = await count(select(Visitor.id).where(is_person, is_new))
    page_views = await count(select(PageView.id).where(window, PageView.visitor_id.in_(people_ids)))
    devices = dict(
        (
            await session.execute(
                select(Visitor.device, func.count()).where(is_person).group_by(Visitor.device)
            )
        ).all()
    )
    pages = (
        await session.execute(
            select(PageView.route, func.count(func.distinct(PageView.visitor_id)), func.count())
            .where(window, PageView.visitor_id.in_(people_ids))
            .group_by(PageView.route)
        )
    ).all()
    countries = (
        await session.execute(
            select(Visitor.country, func.count())
            .where(is_person, Visitor.country.is_not(None))
            .group_by(Visitor.country)
        )
    ).all()
    referrers = (
        await session.execute(
            select(Visitor.referrer_host, func.count())
            .where(is_person, is_new, Visitor.referrer_host.is_not(None))
            .group_by(Visitor.referrer_host)
        )
    ).all()
    return {
        "date": day.isoformat(),
        "people": people,
        "new_people": new,
        "returning_people": people - new,
        "page_views": page_views,
        "devices": {"phone": devices.get("phone", 0), "desktop": devices.get("desktop", 0)},
        "top_pages": sorted(
            ({"route": r, "people": p, "views": v} for r, p, v in pages),
            key=lambda x: (-x["people"], -x["views"], x["route"]),
        ),
        "countries": _ranked(countries, "country"),
        "referrers": _ranked(referrers, "host"),
    }


async def delete_old_visits(session: AsyncSession, now: datetime) -> int:
    """Delete page views older than 90 days, then visitors left with none; the views deleted."""
    # The database decides what goes; rows already loaded in this session are not compared in
    # Python (SQLite returns times without a zone).
    result = await session.execute(
        delete(PageView)
        .where(PageView.viewed_at < now - RETENTION)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(Visitor)
        .where(~exists().where(PageView.visitor_id == Visitor.id))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return result.rowcount or 0


def seconds_until_next_run(now: datetime) -> float:
    """Seconds from now to the next 04:00 Eastern (daylight saving included)."""
    local = now.astimezone(ET)
    target = datetime.combine(local.date(), RUN_AT, ET)
    if target <= local:
        target = datetime.combine(local.date() + timedelta(days=1), RUN_AT, ET)
    return (target.astimezone(UTC) - now.astimezone(UTC)).total_seconds()


async def run_visit_retention() -> None:
    """At startup and then every night at 04:00 Eastern, delete what is older than 90 days. A
    failure is logged and the next run tries again."""
    while True:
        try:
            async with get_session_factory()() as session:
                deleted = await delete_old_visits(session, datetime.now(UTC))
            logger.info("visits.retention_done", deleted=deleted)
        except Exception as e:
            logger.warning("visits.retention_failed", error=str(e))
        await asyncio.sleep(seconds_until_next_run(datetime.now(UTC)))
