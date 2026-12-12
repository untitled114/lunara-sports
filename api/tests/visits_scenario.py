"""One day of visits on the site's real routes, shared by the summary tests (SQLite here,
PostgreSQL in tests/integration), and the summary recomputed from the stored rows.

Times are Eastern: 2026-11-27, with one visitor's first person day on the 26th, one person
acting at 23:59 and again at 00:01 on the 28th, and one who opens a page at 23:58, first
acts at 00:02 and comes back that morning.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
DAY = date(2026, 11, 27)
A, B, C, D, E = (uuid.UUID(int=n) for n in (0xA, 0xB, 0xC, 0xD, 0xE))


def at(d: date, hh: int, mm: int) -> datetime:
    return datetime.combine(d, time(hh, mm), ET).astimezone(UTC)


def _view(v, path, device, referrer=None):
    body = {"visitor_id": str(v), "type": "view", "path": path, "device": device}
    if referrer:
        body["referrer"] = referrer
    return body


def _person(v, path):
    return {"visitor_id": str(v), "type": "person", "path": path}


# (when, body, country): what the site's counter sends, in order
EVENTS = [
    (at(DAY - timedelta(days=1), 21, 0), _view(C, "/players", "desktop"), "US"),
    (at(DAY - timedelta(days=1), 21, 1), _person(C, "/players"), "US"),
    (at(DAY, 19, 5), _view(A, "/", "phone", "www.google.com"), "US"),
    (at(DAY, 19, 6), _person(A, "/"), "US"),
    (at(DAY, 19, 8), _view(A, "/game/401909317", "phone"), "US"),
    (at(DAY, 20, 0), _view(B, "/standings", "desktop", "t.co"), "CA"),
    (at(DAY, 21, 30), _view(C, "/players", "desktop"), "US"),
    (at(DAY, 21, 31), _person(C, "/players"), "US"),
    (at(DAY, 23, 58), _view(E, "/scoreboard", "phone", "www.bing.com"), "US"),
    (at(DAY, 23, 59), _view(D, "/stats", "desktop", "news.ycombinator.com"), "GB"),
    (at(DAY, 23, 59), _person(D, "/stats"), "GB"),
    (at(DAY + timedelta(days=1), 0, 2), _person(E, "/scoreboard"), "US"),
    (at(DAY + timedelta(days=1), 8, 0), _view(E, "/standings", "phone"), "US"),
    (at(DAY + timedelta(days=1), 8, 1), _person(E, "/standings"), "US"),
    (at(DAY + timedelta(days=1), 0, 1), _view(D, "/stats/leaders/pts", "desktop"), "GB"),
    (at(DAY + timedelta(days=1), 0, 1), _person(D, "/stats/leaders/pts"), "GB"),
]


async def record_all(session, record_visit):
    for when, body, country in EVENTS:
        await record_visit(session, body, country, SAFARI, now=when)


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def expected_summary(visitors, views, day: date) -> dict:
    """The summary recomputed from stored rows, independently of the service's queries."""
    start = datetime.combine(day, time(0), ET).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(0), ET).astimezone(UTC)
    by_id = {v.id: v for v in visitors}
    todays = [p for p in views if start <= _utc(p.viewed_at) < end]
    people = {p.visitor_id for p in todays if p.person}
    # New: people with no page view marked as a person's before this day.
    earlier = {p.visitor_id for p in views if p.person and _utc(p.viewed_at) < start}
    new = people - earlier
    mine = [p for p in todays if p.visitor_id in people]
    pages = Counter((p.route, p.visitor_id) for p in mine)
    routes = sorted({r for r, _ in pages})
    top = [
        {
            "route": r,
            "people": len({v for rr, v in pages if rr == r}),
            "views": sum(n for (rr, _), n in pages.items() if rr == r),
        }
        for r in routes
    ]
    top.sort(key=lambda x: (-x["people"], -x["views"], x["route"]))

    def ranked(values, key):
        counts = Counter(values)
        return sorted(
            ({key: k, "people": n} for k, n in counts.items()), key=lambda x: (-x["people"], x[key])
        )

    return {
        "date": day.isoformat(),
        "people": len(people),
        "new_people": len(new),
        "returning_people": len(people - new),
        "page_views": len(mine),
        "devices": {
            "phone": sum(by_id[v].device == "phone" for v in people),
            "desktop": sum(by_id[v].device == "desktop" for v in people),
        },
        "top_pages": top,
        "countries": ranked([by_id[v].country for v in people if by_id[v].country], "country"),
        "referrers": ranked(
            [by_id[v].referrer_host for v in new if by_id[v].referrer_host], "host"
        ),
    }
