"""OpenAI-compatible embeddings proxy."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ai_routing_shared.models import ApiKey, EmbeddingRequest, EmbeddingResponse

from ...core.auth import enforce_budget, enforce_model_whitelist, get_downstream
from ...core.downstream import DownstreamClients
from ...core.errors import DownstreamServiceError

router = APIRouter()


@router.post("/embeddings", response_model=EmbeddingResponse)
async def create_embedding(
    body: EmbeddingRequest,
    request: Request,
    api_key: ApiKey = Depends(enforce_budget),
    downstream: DownstreamClients = Depends(get_downstream),
) -> EmbeddingResponse:
    """Forward an embedding request after Gateway policy checks."""

    enforce_model_whitelist(body.model, api_key)
    payload = body.model_dump(mode="json")
    payload["_api_key_id"] = api_key.id
    payload["_user_id"] = api_key.user_id
    response = await downstream.request(
        "router",
        "POST",
        "/route/embeddings",
        request=request,
        json=payload,
        retry_safe=False,
    )
    result_payload = downstream.json_or_error(response, "router")
    try:
        return EmbeddingResponse.model_validate(result_payload)
    except ValueError as exc:
        raise DownstreamServiceError(
            "Router returned an invalid embedding response.",
            details={"service": "router"},
        ) from exc
