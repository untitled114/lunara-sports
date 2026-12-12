"""Visitor counting: the site's page views and person signals (services/visit_service.py)."""

from datetime import date

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.session import get_session
from ..services.visit_service import (
    SITE_ORIGINS,
    daily_summary,
    household_token_ok,
    parse_body,
    record_visit,
    report_token_ok,
)

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["visits"])


@router.post("/visits", status_code=204, response_class=Response)
async def post_visit(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """One page view or person signal from the site's counter. Always 204, with no body, so
    nothing about why a message was dropped can be probed. Only the site's own address counts."""
    if request.headers.get("origin") not in SITE_ORIGINS:
        return Response(status_code=204)
    body = parse_body(await request.body())
    if body is not None:
        try:
            await record_visit(
                session,
                body,
                request.headers.get("cf-ipcountry"),
                request.headers.get("user-agent"),
            )
        except SQLAlchemyError as e:
            await session.rollback()
            logger.warning("visits.store_failed", error=str(e))
    return Response(status_code=204)


@router.post("/visits/household", status_code=204, response_class=Response)
async def household(request: Request) -> Response:
    """The household link's check, with the token in the body so no address or log holds it:
    204 for the right token, 404 for anything else."""
    raw = await request.body()
    token = raw.decode("utf-8", "replace").strip() if len(raw) <= 200 else ""
    return Response(status_code=204 if household_token_ok(token) else 404)


def require_report_token(token: str | None = Header(default=None, alias="x-report-token")) -> None:
    """404, as for an address that does not exist, unless the request carries the secret."""
    if not report_token_ok(token):
        raise HTTPException(status_code=404)


@router.get("/internal/visitors/daily", dependencies=[Depends(require_report_token)])
async def visitors_daily(
    day: date = Query(alias="date"), session: AsyncSession = Depends(get_session)
) -> dict:
    """One Eastern day's visitor summary, for a daily report that holds the secret."""
    return await daily_summary(session, day)
