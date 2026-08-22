from __future__ import annotations

import asyncio

import pytest

from ai_routing_shared.exceptions import AuthorisationError
from gateway.api.v1.chat import _compute_cache_key
from gateway.core.admin import require_admin_key


@pytest.mark.asyncio
async def test_chat_completion_preserves_openai_shape_and_request_id(client, app) -> None:
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer sk-test", "X-Request-Id": "req_contract_1"},
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0,
        },
    )
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == "req_contract_1"
    assert response.headers["X-Cache"] == "MISS"
    payload = response.json()
    assert payload["object"] == "chat.completion"
    assert payload["choices"][0]["message"]["role"] == "assistant"
    assert payload["usage"]["total_tokens"] == 2
    assert app.state.downstream.calls[-1]["request"].state.request_id == "req_contract_1"


@pytest.mark.asyncio
async def test_streaming_chat_preserves_sse_and_never_uses_cache(client) -> None:
    response = await client.post(
        "/v1/chat/completions",
        headers={"X-Api-Key": "sk-test"},
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0,
            "stream": True,
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "data: [DONE]" in response.text
    assert response.headers["cache-control"] == "no-cache, no-transform"


@pytest.mark.asyncio
async def test_embeddings_are_normalized_to_shared_contract(client) -> None:
    response = await client.post(
        "/v1/embeddings",
        headers={"Authorization": "Bearer sk-test"},
        json={"model": "text-embedding-3-small", "input": "hello"},
    )
    assert response.status_code == 200
    assert response.json()["object"] == "list"
    assert response.json()["data"][0]["object"] == "embedding"


@pytest.mark.asyncio
async def test_cache_is_tenant_scoped_and_single_flight(client, app) -> None:
    body = {
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": "same"}],
        "temperature": 0,
    }
    responses = await asyncio.gather(
        *(client.post("/v1/chat/completions", headers={"X-Api-Key": "sk-test"}, json=body) for _ in range(8))
    )
    assert all(item.status_code == 200 for item in responses)
    assert sum(item.headers["X-Cache"] == "MISS" for item in responses) == 1
    assert app.state.downstream.router_calls == 1


@pytest.mark.asyncio
async def test_invalid_credentials_and_conflicting_credentials_are_rejected(client) -> None:
    missing = await client.post(
        "/v1/embeddings", json={"model": "text-embedding-3-small", "input": "hello"}
    )
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "authentication_error"

    conflicting = await client.post(
        "/v1/embeddings",
        headers={"Authorization": "Bearer one", "X-Api-Key": "two"},
        json={"model": "text-embedding-3-small", "input": "hello"},
    )
    assert conflicting.status_code == 401
    assert conflicting.json()["error"]["code"] == "authentication_error"


@pytest.mark.asyncio
async def test_malformed_request_has_structured_error_and_request_id(client) -> None:
    response = await client.post(
        "/v1/chat/completions",
        headers={"X-Request-Id": "req_bad", "X-Api-Key": "sk-test"},
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 3,
        },
    )
    assert response.status_code == 422
    assert response.headers["X-Request-Id"] == "req_bad"
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_oversized_request_is_rejected_before_auth(client) -> None:
    response = await client.post(
        "/v1/chat/completions",
        headers={"Content-Length": "3000000", "X-Request-Id": "req_large"},
        content=b"{}",
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"
    assert response.headers["X-Request-Id"] == "req_large"


@pytest.mark.asyncio
async def test_health_and_readiness_do_not_require_api_keys(client) -> None:
    health = await client.get("/health")
    ready = await client.get("/readyz")
    assert health.status_code == 200
    assert health.json()["dependencies"] == {"redis": "ok", "downstream": "ok"}
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"


def test_cache_key_changes_for_tenant_and_provider_preferences() -> None:
    from ai_routing_shared.models import ChatCompletionRequest, ChatMessage

    request = ChatCompletionRequest(
        model="gpt-4o-mini", messages=[ChatMessage(role="user", content="hello")]
    )
    from ai_routing_shared.models import ProviderPreferences

    with_provider = request.model_copy(update={"provider": ProviderPreferences(sort="latency")})
    assert _compute_cache_key(request, "key_a") != _compute_cache_key(request, "key_b")
    assert _compute_cache_key(request, "key_a") != _compute_cache_key(with_provider, "key_a")


def test_admin_key_uses_structured_authorization_error(settings) -> None:
    with pytest.raises(AuthorisationError):
        require_admin_key("wrong", settings)
