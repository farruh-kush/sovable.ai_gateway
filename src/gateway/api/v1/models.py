"""Authenticated model discovery proxy."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ai_routing_shared.models import ApiKey

from ...core.auth import get_api_key, get_downstream
from ...core.downstream import DownstreamClients

router = APIRouter()


@router.get("/models")
async def list_models(
    request: Request,
    api_key: ApiKey = Depends(get_api_key),
    downstream: DownstreamClients = Depends(get_downstream),
) -> dict[str, Any]:
    """Return the Router Service model catalogue for an authenticated caller."""

    response = await downstream.request(
        "router",
        "GET",
        "/route/models",
        request=request,
        retry_safe=True,
    )
    return downstream.json_or_error(response, "router")
