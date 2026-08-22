from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from ai_routing_shared.exceptions import RateLimitError
from gateway.core.auth import enforce_rate_limit
from gateway.core.downstream import DownstreamClients
from gateway.core.errors import DownstreamUnavailableError


@pytest.mark.asyncio
async def test_idempotent_downstream_calls_retry_transient_status(settings) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            503 if attempts == 1 else 200,
            json={"status": "ok"},
            request=request,
        )

    clients = DownstreamClients(settings)
    await clients.start()
    await clients._clients["router"].aclose()
    clients._clients["router"] = httpx.AsyncClient(
        base_url=settings.router_service_url,
        transport=httpx.MockTransport(handler),
        timeout=clients._policies["router"].as_httpx(),
    )
    try:
        response = await clients.request("router", "GET", "/health", retry_safe=True)
        assert response.status_code == 200
        assert attempts == 2
    finally:
        await clients.close()


@pytest.mark.asyncio
async def test_non_idempotent_post_is_not_retried(settings) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "temporary"}, request=request)

    clients = DownstreamClients(settings)
    await clients.start()
    await clients._clients["router"].aclose()
    clients._clients["router"] = httpx.AsyncClient(
        base_url=settings.router_service_url,
        transport=httpx.MockTransport(handler),
        timeout=clients._policies["router"].as_httpx(),
    )
    try:
        response = await clients.request("router", "POST", "/route/chat/completions", json={}, retry_safe=False)
        assert response.status_code == 503
        assert attempts == 1
    finally:
        await clients.close()


@pytest.mark.asyncio
async def test_unreachable_downstream_maps_to_safe_503(settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    clients = DownstreamClients(settings)
    await clients.start()
    await clients._clients["router"].aclose()
    clients._clients["router"] = httpx.AsyncClient(
        base_url=settings.router_service_url,
        transport=httpx.MockTransport(handler),
        timeout=clients._policies["router"].as_httpx(),
    )
    try:
        with pytest.raises(DownstreamUnavailableError) as exc_info:
            await clients.request("router", "GET", "/health", retry_safe=True)
        assert exc_info.value.error_code == "downstream_unavailable"
        assert "no route" not in str(exc_info.value)
    finally:
        await clients.close()


@pytest.mark.asyncio
async def test_rate_limit_rejection_is_structured(principal) -> None:
    class RejectingRedis:
        async def check_rate_limit(self, key: str, limit: int, window_seconds: int) -> bool:
            return False

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=RejectingRedis())))
    with pytest.raises(RateLimitError) as exc_info:
        await enforce_rate_limit(request, principal)
    assert exc_info.value.error_code == "rate_limit_exceeded"
    assert exc_info.value.details["window"] == "1m"


@pytest.mark.asyncio
async def test_concurrent_liveness_probe_is_bounded(client) -> None:
    responses = await asyncio.gather(*(client.get("/health") for _ in range(32)))
    assert len(responses) == 32
    assert all(response.status_code == 200 for response in responses)
    assert all(response.json()["service"] == "gateway" for response in responses)
