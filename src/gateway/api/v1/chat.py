"""OpenAI-compatible chat completions proxy."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ai_routing_shared.models import (
    ApiKey,
    ChatCompletionRequest,
    ChatCompletionResponse,
)
from ai_routing_shared.utils import get_logger

from ...core.auth import enforce_budget, enforce_model_whitelist, get_downstream
from ...core.cache import cache_lock
from ...core.config import GatewaySettings, get_settings
from ...core.downstream import DownstreamClients
from ...core.errors import DownstreamServiceError, DownstreamUnavailableError

router = APIRouter()
logger = get_logger(__name__)


def _compute_cache_key(request: ChatCompletionRequest, api_key_id: str = "") -> str:
    """Build a tenant-scoped key from every response-affecting request field."""

    payload = {
        "api_key_id": api_key_id,
        "request": request.model_dump(mode="json"),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()


def _router_payload(body: ChatCompletionRequest, api_key: ApiKey) -> dict[str, Any]:
    payload = body.model_dump(mode="json")
    payload["_api_key_id"] = api_key.id
    payload["_user_id"] = api_key.user_id
    return payload


def _cached_response(cached: str | None, model: str) -> JSONResponse | None:
    if not cached:
        return None
    try:
        response_data = json.loads(cached)
        response_data["cache_hit"] = True
        result = ChatCompletionResponse.model_validate(response_data)
    except (ValueError, TypeError):
        logger.warning("cache_entry_invalid", model=model)
        return None
    response = JSONResponse(content=result.model_dump(mode="json"))
    response.headers["X-Cache"] = "HIT"
    return response


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    api_key: ApiKey = Depends(enforce_budget),
    settings: GatewaySettings = Depends(get_settings),
    downstream: DownstreamClients = Depends(get_downstream),
) -> ChatCompletionResponse | JSONResponse | StreamingResponse:
    """Enforce policy, route the request, and normalize the response."""

    enforce_model_whitelist(body.model, api_key)
    payload = _router_payload(body, api_key)
    redis = getattr(request.app.state, "redis", None)
    cacheable = settings.cache_enabled and not body.stream and body.temperature == 0
    cache_key = _compute_cache_key(body, api_key.id) if cacheable else None

    if body.stream:
        return _stream_from_router(payload, request, downstream)

    async def complete_from_router() -> JSONResponse:
        response = await downstream.request(
            "router",
            "POST",
            "/route/chat/completions",
            request=request,
            json=payload,
            retry_safe=False,
        )
        result_payload = downstream.json_or_error(response, "router")
        try:
            result = ChatCompletionResponse.model_validate(result_payload)
        except ValueError as exc:
            raise DownstreamServiceError(
                "Router returned an invalid chat completion.",
                details={"service": "router"},
            ) from exc
        if cache_key and redis is not None:
            await redis.set_cached_response(cache_key, result.model_dump_json(), settings.cache_ttl_seconds)
        json_response = JSONResponse(content=result.model_dump(mode="json"))
        json_response.headers["X-Cache"] = "MISS" if cache_key else "BYPASS"
        if result.generation_id:
            json_response.headers["X-Generation-Id"] = result.generation_id
        return json_response

    if cache_key and redis is not None:
        async with cache_lock(request.app, cache_key):
            owner = uuid4().hex
            distributed_lock = False
            if hasattr(redis, "acquire_cache_lock"):
                attempts = max(
                    1,
                    int(settings.cache_lock_wait_seconds / settings.cache_lock_poll_seconds),
                )
                for _ in range(attempts):
                    if await redis.acquire_cache_lock(
                        cache_key, owner, settings.cache_lock_ttl_seconds
                    ):
                        distributed_lock = True
                        break
                    cached_response = _cached_response(
                        await redis.get_cached_response(cache_key), body.model
                    )
                    if cached_response is not None:
                        return cached_response
                    await asyncio.sleep(settings.cache_lock_poll_seconds)
            try:
                cached_response = _cached_response(
                    await redis.get_cached_response(cache_key), body.model
                )
                if cached_response is not None:
                    return cached_response
                return await complete_from_router()
            finally:
                if distributed_lock:
                    await redis.release_cache_lock(cache_key, owner)
    return await complete_from_router()


async def _sse_events(response: Any) -> AsyncIterator[str]:
    """Preserve upstream SSE line boundaries without duplicating blank frames."""

    async for line in response.aiter_lines():
        yield f"{line}\n" if line else "\n"


async def _stream_body(
    payload: dict[str, Any],
    request: Request,
    downstream: DownstreamClients,
) -> AsyncIterator[str]:
    try:
        async with downstream.stream(
            "router",
            "POST",
            "/route/chat/completions",
            request=request,
            json=payload,
        ) as response:
            async for event in _sse_events(response):
                yield event
    except DownstreamUnavailableError as exc:
        logger.warning("stream_downstream_unavailable", error_code=exc.error_code)
        yield f'data: {json.dumps({"error": {"code": exc.error_code, "message": exc.message}})}\n\n'
        yield "data: [DONE]\n\n"
    except DownstreamServiceError as exc:
        logger.warning("stream_downstream_error", error_code=exc.error_code)
        yield f'data: {json.dumps({"error": {"code": exc.error_code, "message": exc.message}})}\n\n'
        yield "data: [DONE]\n\n"


def _stream_from_router(
    payload: dict[str, Any], request: Request, downstream: DownstreamClients
) -> StreamingResponse:
    """Proxy a streaming response with buffering disabled and request correlation."""

    return StreamingResponse(
        _stream_body(payload, request, downstream),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
