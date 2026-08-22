"""Admin-only API-key management proxy."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field

from ai_routing_shared.models import ApiKeyTier

from ...core.admin import require_admin_key
from ...core.auth import get_downstream
from ...core.config import GatewaySettings, get_settings
from ...core.downstream import DownstreamClients

router = APIRouter()


class CreateKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    tier: ApiKeyTier = ApiKeyTier.FREE
    monthly_budget_usd: float | None = Field(default=None, ge=0)
    allowed_models: list[str] | None = None


@router.post("/keys")
async def create_key(
    body: CreateKeyRequest,
    request: Request,
    x_admin_key: str | None = Header(default=None),
    settings: GatewaySettings = Depends(get_settings),
    downstream: DownstreamClients = Depends(get_downstream),
) -> dict[str, Any]:
    """Create a new API key through the Auth Service."""

    require_admin_key(x_admin_key, settings)
    response = await downstream.request(
        "auth",
        "POST",
        "/internal/keys",
        request=request,
        json=body.model_dump(mode="json"),
        retry_safe=False,
    )
    return downstream.json_or_error(response, "auth")


@router.get("/keys")
async def list_keys(
    request: Request,
    x_admin_key: str | None = Header(default=None),
    settings: GatewaySettings = Depends(get_settings),
    downstream: DownstreamClients = Depends(get_downstream),
) -> dict[str, Any]:
    """List API keys through the Auth Service."""

    require_admin_key(x_admin_key, settings)
    response = await downstream.request("auth", "GET", "/internal/keys", request=request, retry_safe=True)
    return downstream.json_or_error(response, "auth")
