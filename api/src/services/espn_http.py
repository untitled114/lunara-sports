"""The API's ESPN client: one plain httpx client, with httpx's own default headers.

A deployment may ship an optional transport module (``OPTIONAL_TRANSPORT``) whose ``build()``
returns the client instead; without it, the plain client is used.
"""

from __future__ import annotations

import importlib

import httpx

OPTIONAL_TRANSPORT = f"{__package__}.espn_transport"


class EspnHttp:
    """GETs from ESPN: 15 seconds at most, redirects followed."""

    def __init__(self, *, timeout: float = 15.0) -> None:
        self._client = httpx.AsyncClient(timeout=timeout, follow_redirects=True)

    async def get(self, url: str, params: dict | None = None) -> httpx.Response:
        return await self._client.get(url, params=params)

    async def aclose(self) -> None:
        await self._client.aclose()


def build_espn_http() -> EspnHttp:
    """The ESPN client the API shares: the optional transport's, or the plain one."""
    try:
        module = importlib.import_module(OPTIONAL_TRANSPORT)
    except ModuleNotFoundError as e:
        if e.name != OPTIONAL_TRANSPORT:
            raise
        return EspnHttp()
    return module.build()
