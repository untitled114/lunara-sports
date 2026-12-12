"""The API's ESPN client: a plain httpx client, or the optional transport module's when present."""

from __future__ import annotations

import sys

import httpx
import pytest

from src.services import espn_http
from src.services.espn_http import OPTIONAL_TRANSPORT, EspnHttp, build_espn_http


def test_without_the_optional_module_the_plain_client_is_used(monkeypatch):
    monkeypatch.setitem(sys.modules, OPTIONAL_TRANSPORT, None)  # import raises ModuleNotFoundError
    client = build_espn_http()
    assert type(client) is EspnHttp


def test_with_the_optional_module_its_client_is_used(monkeypatch):
    sentinel = object()

    class Module:
        @staticmethod
        def build():
            return sentinel

    monkeypatch.setitem(sys.modules, OPTIONAL_TRANSPORT, Module)
    assert build_espn_http() is sentinel


def test_a_missing_dependency_inside_the_optional_module_is_not_hidden(monkeypatch):
    def broken(name):
        raise ModuleNotFoundError("No module named 'somedep'", name="somedep")

    monkeypatch.setattr(espn_http.importlib, "import_module", broken)
    with pytest.raises(ModuleNotFoundError, match="somedep"):
        build_espn_http()


@pytest.mark.asyncio
async def test_the_plain_client_gets_with_params_follows_redirects_and_closes():
    seen = []

    def answer(request):
        seen.append(str(request.url))
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://espn.test/new?x=1"})
        return httpx.Response(200, json={"ok": True})

    client = EspnHttp(timeout=2.0)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(answer), timeout=2.0, follow_redirects=True
    )
    resp = await client.get("https://espn.test/old", params={"event": "1"})
    assert resp.json() == {"ok": True}
    assert seen == ["https://espn.test/old?event=1", "https://espn.test/new?x=1"]
    await client.aclose()
    assert client._client.is_closed


def test_the_plain_client_reads_espn_with_redirects_and_a_15_second_limit():
    client = EspnHttp()
    assert client._client.follow_redirects is True
    assert client._client.timeout == httpx.Timeout(15.0)
