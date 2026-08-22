"""Authenticated generation metadata lookup."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ai_routing_shared.exceptions import AuthorisationError
from ai_routing_shared.models import ApiKey, GenerationRecord

from ...core.auth import get_api_key, get_downstream
from ...core.downstream import DownstreamClients
from ...core.errors import DownstreamServiceError

router = APIRouter()


@router.get("/generations/{generation_id}", response_model=GenerationRecord)
async def get_generation(
    generation_id: str,
    request: Request,
    api_key: ApiKey = Depends(get_api_key),
    downstream: DownstreamClients = Depends(get_downstream),
) -> GenerationRecord:
    """Retrieve a generation record scoped to the authenticated user."""

    response = await downstream.request(
        "billing",
        "GET",
        f"/internal/generations/{generation_id}",
        request=request,
        headers={"X-User-Id": api_key.user_id},
        retry_safe=True,
    )
    if response.status_code in {401, 403, 404}:
        raise AuthorisationError("You do not have access to this generation record.")
    result_payload = downstream.json_or_error(response, "billing")
    try:
        return GenerationRecord.model_validate(result_payload)
    except ValueError as exc:
        raise DownstreamServiceError(
            "Billing service returned an invalid generation record.",
            details={"service": "billing"},
        ) from exc
