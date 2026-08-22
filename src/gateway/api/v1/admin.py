"""Admin-only operational overview assembled from internal health signals."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Request

from ...core.admin import require_admin_key as check_admin_key
from ...core.auth import get_downstream
from ...core.config import GatewaySettings, get_settings
from ...core.downstream import DownstreamClients
from ...core.errors import GatewayError

router = APIRouter()


def require_admin_key(
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    settings: GatewaySettings = Depends(get_settings),
) -> None:
    """FastAPI dependency for management routes."""

    check_admin_key(x_admin_key, settings)


async def _safe_get(
    downstream: DownstreamClients,
    service: str,
    path: str,
    request: Request,
) -> dict[str, Any]:
    """Return a sanitized unavailable result for one failed internal probe."""

    try:
        response = await downstream.request(service, "GET", path, request=request, retry_safe=True, retries=1)
        return downstream.json_or_error(response, service)
    except (GatewayError, ValueError, TypeError):
        return {"status": "unavailable"}


@router.get("/admin/overview", dependencies=[Depends(require_admin_key)])
async def admin_overview(
    request: Request,
    downstream: DownstreamClients = Depends(get_downstream),
) -> dict[str, Any]:
    """Return a safe operational snapshot without provider credentials or prompt data."""

    router_health, models, routing, provider_health = await asyncio.gather(
        _safe_get(downstream, "router", "/health", request),
        _safe_get(downstream, "router", "/route/models", request),
        _safe_get(downstream, "router", "/route/routing/summary", request),
        _safe_get(downstream, "provider", "/health", request),
    )
    providers = provider_health.get("providers", {})
    provider_items = [
        {
            "name": name,
            "configured": bool(details.get("configured", False)),
            "circuit_open": bool(details.get("circuit_open", False)),
            "error_count": int(details.get("error_count", 0) or 0),
            "last_latency_ms": details.get("last_latency_ms"),
        }
        for name, details in sorted(providers.items())
        if isinstance(details, dict)
    ]
    model_items = models.get("data", []) if isinstance(models.get("data"), list) else []
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "gateway": {"status": "healthy", "service": "gateway"},
        "router": router_health,
        "provider": {
            "status": provider_health.get("status", "unavailable"),
            "service": provider_health.get("service", "provider"),
        },
        "providers": provider_items,
        "models": {"object": "list", "data": model_items},
        "routing": routing,
        "summary": {
            "providers_total": len(provider_items),
            "providers_configured": sum(1 for item in provider_items if item["configured"]),
            "circuits_open": sum(1 for item in provider_items if item["circuit_open"]),
            "models_total": len(model_items),
        },
    }
