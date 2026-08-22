from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import pytest_asyncio

from ai_routing_shared.models import ApiKey
from gateway.core.config import GatewaySettings
from gateway.main import create_app


class FakeRedis:
    def __init__(self) -> None:
        self.cache: dict[str, str] = {}
        self.spend: dict[str, float] = {}
        self.rate_calls: list[tuple[str, int, int]] = []

    async def check_rate_limit(self, key: str, limit: int, window_seconds: int) -> bool:
        self.rate_calls.append((key, limit, window_seconds))
        return True

    async def get_monthly_spend(self, api_key_id: str) -> float:
        return self.spend.get(api_key_id, 0.0)

    async def get_cached_response(self, cache_key: str) -> str | None:
        return self.cache.get(f"cache:{cache_key}")

    async def set_cached_response(self, cache_key: str, response: str, ttl_seconds: int = 3600) -> None:
        self.cache[f"cache:{cache_key}"] = response

    async def ping(self) -> bool:
        return True


class FakeDownstream:
    def __init__(self, principal: ApiKey) -> None:
        self.principal = principal
        self.calls: list[dict[str, Any]] = []
        self.router_calls = 0
        self.chat_status = 200
        self.chat_payload: dict[str, Any] | None = None
        self.stream_body = b'data: {"id":"chunk_1"}\n\ndata: [DONE]\n\n'

    async def request(self, service: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"service": service, "method": method, "path": path, **kwargs})
        request = httpx.Request(method, f"http://{service}{path}")
        if service == "auth" and path == "/internal/validate-key":
            return httpx.Response(200, json=self.principal.model_dump(mode="json"), request=request)
        if service == "router" and path == "/route/chat/completions":
            self.router_calls += 1
            payload = self.chat_payload or {
                "id": "chatcmpl_test",
                "created": 1,
                "model": "gpt-4o-mini",
                "provider": "openai",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
            return httpx.Response(self.chat_status, json=payload, request=request)
        if service == "router" and path == "/route/embeddings":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
                    "model": "text-embedding-3-small",
                    "provider": "openai",
                    "usage": {"prompt_tokens": 2, "total_tokens": 2},
                },
                request=request,
            )
        if service == "router" and path == "/route/models":
            return httpx.Response(200, json={"object": "list", "data": []}, request=request)
        return httpx.Response(200, json={"status": "healthy"}, request=request)

    def json_or_error(self, response: httpx.Response, service: str) -> dict[str, Any]:
        from gateway.core.errors import DownstreamServiceError

        if response.is_error:
            raise DownstreamServiceError(
                f"Downstream service '{service}' returned an error.",
                details={"service": service, "upstream_status": response.status_code},
            )
        payload = response.json()
        if not isinstance(payload, dict):
            raise DownstreamServiceError("Invalid downstream payload.", details={"service": service})
        return payload

    @asynccontextmanager
    async def stream(self, service: str, method: str, path: str, **kwargs: Any):
        request = httpx.Request(method, f"http://{service}{path}")
        yield httpx.Response(200, content=self.stream_body, request=request)


@pytest.fixture
def principal() -> ApiKey:
    return ApiKey(
        id="key_test",
        user_id="user_test",
        requests_per_minute=10,
        requests_per_day=100,
        allowed_models=["gpt-4o-mini", "text-embedding-3-small"],
    )


@pytest.fixture
def settings() -> GatewaySettings:
    return GatewaySettings(
        app_env="test",
        auth_service_url="http://auth.test",
        router_service_url="http://router.test",
        billing_service_url="http://billing.test",
        provider_service_url="http://provider.test",
        redis_url="redis://redis.test/0",
        admin_api_key="test-admin-key",
        cache_enabled=True,
        downstream_max_retries=1,
    )


@pytest_asyncio.fixture
async def app(settings: GatewaySettings, principal: ApiKey):
    application = create_app(settings)
    application.state.redis = FakeRedis()
    application.state.downstream = FakeDownstream(principal)
    application.state.ready = True
    yield application


@pytest_asyncio.fixture
async def client(app: Any):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway.test") as http_client:
        yield http_client
