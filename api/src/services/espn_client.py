"""ESPN API client with Redis caching for NBA data."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime

import httpx
import structlog

from ..db.redis import get_redis
from ..eastern import ET
from .espn_http import EspnHttp, build_espn_http

logger = structlog.get_logger(__name__)

# ESPN's site API. site.web.api.espn.com serves the same data as site.api.espn.com (2026-12-07: of
# ten paths, eight answered identical bytes, two equal content).
ESPN = "https://site.web.api.espn.com"
BASE_URL = f"{ESPN}/apis/site/v2/sports/basketball/nba"

# Cache TTLs (seconds)
STANDINGS_TTL = 1800  # 30 min
ROSTER_TTL = 86400  # 24 hr
LEADERS_TTL = 3600  # 1 hr
SUMMARY_TTL = 300  # 5 min - a finished game's
LIVE_SUMMARY_TTL = 10  # 10s: ESPN renews a game's summary every 10 seconds
SCOREBOARD_TTL = 8  # 8s: live scores stay at most this old
CALENDAR_TTL = 21600  # 6 hr - the season schedule barely changes intra-day

_client: EspnHttp | None = None


def init_espn_client() -> None:
    global _client
    _client = build_espn_http()
    logger.info("espn_client.initialized", client=type(_client).__name__)


async def close_espn_client() -> None:
    global _client
    if _client:
        await _client.aclose()
        _client = None
        logger.info("espn_client.closed")


def _get_client() -> EspnHttp:
    if _client is None:
        raise RuntimeError("ESPN client not initialized - call init_espn_client() in lifespan")
    return _client


# How long a response is kept: seconds, or a function of the response.
Ttl = int | Callable[[dict], int]


async def _cached_get(
    cache_key: str, url: str, ttl: Ttl, params: dict | None = None
) -> dict | list | None:
    """Fetch from Redis cache or ESPN API with automatic caching."""
    r = get_redis()
    raw = await r.get(cache_key)
    if raw:
        logger.debug("espn.cache_hit", key=cache_key)
        return json.loads(raw)
    return await _fetch_and_cache(cache_key, url, ttl, params)


async def _fetch_and_cache(
    cache_key: str, url: str, ttl: Ttl, params: dict | None = None
) -> dict | list | None:
    """Fetch from the ESPN API and refresh the cache entry."""
    client = _get_client()
    try:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
        seconds = ttl(data) if callable(ttl) else ttl
        await get_redis().set(cache_key, json.dumps(data), ex=seconds)
        logger.debug("espn.fetched", url=url, status=resp.status_code)
        return data
    except httpx.HTTPError as e:
        logger.warning("espn.fetch_error", url=url, error=str(e))
        return None


async def get_standings(season: int | None = None) -> dict | None:
    """Fetch NBA standings from ESPN (/apis/v2/). `season` is ESPN's end-year (2026 = 2025-26)."""
    url = f"{ESPN}/apis/v2/sports/basketball/nba/standings"
    key = "espn:standings"
    if season is not None:
        url += f"?season={season}"
        key += f":{season}"
    return await _cached_get(key, url, STANDINGS_TTL)


async def get_roster(espn_id: int) -> dict | None:
    """A team's roster from ESPN's /roster endpoint: the athletes carry experience (years),
    which the team endpoint's ``enable=roster`` list leaves out."""
    return await _cached_get(
        f"espn:roster:v2:{espn_id}",
        f"{BASE_URL}/teams/{espn_id}/roster",
        ROSTER_TTL,
    )


async def get_team_roster(espn_id: int) -> dict | None:
    """Fetch team roster from ESPN by team ID."""
    return await _cached_get(
        f"espn:roster:{espn_id}",
        f"{BASE_URL}/teams/{espn_id}",
        ROSTER_TTL,
        params={"enable": "roster"},
    )


BYATHLETE_URL = f"{ESPN}/apis/common/v3/sports/basketball/nba/statistics/byathlete"


async def get_qualified_leaders(season: int, sort: str, limit: int) -> dict | None:
    """One stat's leaders for a regular season under the NBA's qualifying rules (ESPN's
    ``isqualified=true`` list), best first. ``season`` is ESPN's end-year (2027 = 2026-27)."""
    return await _cached_get(
        f"espn:leaders:q:{season}:{sort}:{limit}",
        BYATHLETE_URL,
        LEADERS_TTL,
        params={
            "region": "us",
            "lang": "en",
            "contentorigin": "espn",
            "isqualified": "true",
            "page": "1",
            "limit": str(limit),
            "sort": f"{sort}:desc",
            "season": str(season),
            "seasontype": "2",
        },
    )


async def get_all_player_stats(season: int) -> dict | None:
    """Every player with stats in a regular season (ESPN's unqualified list, one request):
    each athlete's age, position, team and per-game numbers, for the Players table."""
    return await _cached_get(
        f"espn:players:all:{season}",
        BYATHLETE_URL,
        LEADERS_TTL,
        params={
            "region": "us",
            "lang": "en",
            "contentorigin": "espn",
            "isqualified": "false",
            "page": "1",
            "limit": "600",
            "sort": "offensive.avgPoints:desc",
            "season": str(season),
            "seasontype": "2",
        },
    )


async def get_player_count(season: int) -> int | None:
    """How many players have stats in a regular season (ESPN's total for an unqualified
    list); None when ESPN does not answer."""
    data = await _cached_get(
        f"espn:players:count:{season}",
        BYATHLETE_URL,
        LEADERS_TTL,
        params={
            "region": "us",
            "lang": "en",
            "contentorigin": "espn",
            "isqualified": "false",
            "page": "1",
            "limit": "1",
            "sort": "offensive.avgPoints:desc",
            "season": str(season),
            "seasontype": "2",
        },
    )
    count = ((data or {}).get("pagination") or {}).get("count")
    return int(count) if isinstance(count, int | float) else None


async def get_team_stats(season: int) -> dict | None:
    """Every team's per-game season statistics (and its opponents') for one regular season.

    `season` is ESPN's end-year (2027 = 2026-27). One request covers all 30 teams.
    """
    return await _cached_get(
        f"espn:teamstats:{season}",
        f"{COMMON_V3}/statistics/byteam",
        STANDINGS_TTL,
        params={"limit": "30", "season": str(season), "seasontype": "2"},
    )


def _summary_ttl(summary: dict) -> int:
    """Minutes for a finished game's summary; until then it changes every few seconds."""
    competitions = summary.get("header", {}).get("competitions") or [{}]
    state = competitions[0].get("status", {}).get("type", {}).get("state")
    return SUMMARY_TTL if state == "post" else LIVE_SUMMARY_TTL


async def get_game_summary(event_id: str) -> dict | None:
    """Fetch game summary (box score) from ESPN."""
    return await _cached_get(
        f"espn:summary:{event_id}",
        f"{BASE_URL}/summary",
        _summary_ttl,
        params={"event": event_id},
    )


async def get_game_summary_fresh(event_id: str) -> dict | None:
    """Game summary straight from ESPN, refreshing the cached copy.

    For final numbers: the cached summary can be older than a game's last plays.
    """
    return await _fetch_and_cache(
        f"espn:summary:{event_id}",
        f"{BASE_URL}/summary",
        _summary_ttl,
        params={"event": event_id},
    )


ATHLETE_STATS_TTL = 3600  # 1 hr
ATHLETE_INFO_TTL = 86400  # 24 hr

COMMON_V3 = f"{ESPN}/apis/common/v3/sports/basketball/nba"


async def get_athlete_stats(espn_id: str) -> dict | None:
    """Fetch career season-by-season stats for an athlete."""
    return await _cached_get(
        f"espn:athlete:stats:{espn_id}",
        f"{COMMON_V3}/athletes/{espn_id}/stats",
        ATHLETE_STATS_TTL,
    )


async def get_athlete_gamelog(espn_id: str) -> dict | None:
    """Fetch per-game log for an athlete (current season)."""
    return await _cached_get(
        f"espn:athlete:gamelog:{espn_id}",
        f"{COMMON_V3}/athletes/{espn_id}/gamelog",
        ATHLETE_STATS_TTL,
    )


async def get_athlete_info(espn_id: str) -> dict | None:
    """Fetch athlete bio/info from ESPN common v3 API."""
    return await _cached_get(
        f"espn:athlete:info:{espn_id}",
        f"{COMMON_V3}/athletes/{espn_id}",
        ATHLETE_INFO_TTL,
    )


async def get_scoreboard(date_str: str | None = None) -> dict | None:
    """Fetch scoreboard for a given date (YYYYMMDD format)."""
    params = {}
    if date_str:
        params["dates"] = date_str
    cache_key = f"espn:scoreboard:{date_str or 'today'}"
    return await _cached_get(
        cache_key,
        f"{BASE_URL}/scoreboard",
        SCOREBOARD_TTL,
        params=params or None,
    )


async def get_scoreboard_calendar() -> list[date]:
    """Dates (ET) that have NBA games in the current ESPN season calendar.

    Uses its own cache key/TTL (not `get_scoreboard`'s 8s live-score TTL) - the
    season calendar barely changes intra-day, so a long TTL avoids re-hitting ESPN
    on essentially every call to the `/games/next` fallback path.
    """
    data = await _cached_get("espn:scoreboard:calendar", f"{BASE_URL}/scoreboard", CALENDAR_TTL)
    raw = ((data or {}).get("leagues") or [{}])[0].get("calendar") or []
    out = set()
    for item in raw:
        s = item if isinstance(item, str) else item.get("startDate", "")
        if s:
            out.add(datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(ET).date())
    return sorted(out)
