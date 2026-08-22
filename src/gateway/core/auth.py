"""Gateway authentication and request-policy dependencies."""

from __future__ import annotations

from fastapi import Depends, Header, Request
from pydantic import ValidationError

from ai_routing_shared.exceptions import (
    AuthenticationError,
    BudgetExceededError,
    ModelNotAllowedError,
    RateLimitError,
)
from ai_routing_shared.models import ApiKey
from ai_routing_shared.utils import get_logger

from .config import GatewaySettings, get_settings
from .downstream import DownstreamClients
from .errors import DownstreamResponseError, DownstreamUnavailableError

logger = get_logger(__name__)


def get_downstream(request: Request) -> DownstreamClients:
    """Resolve the application-scoped outbound client registry."""

    clients = getattr(request.app.state, "downstream", None)
    if clients is None:
        raise DownstreamUnavailableError(
            "Gateway downstream clients are not initialized.",
            details={"service": "gateway"},
        )
    return clients


async def get_api_key(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    settings: GatewaySettings = Depends(get_settings),
) -> ApiKey:
    """Validate exactly one API key through the Auth Service."""

    bearer_key: str | None = None
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            raise AuthenticationError("Authorization must use the Bearer scheme.")
        bearer_key = value.strip()

    header_key = x_api_key.strip() if x_api_key else None
    if bearer_key and header_key and bearer_key != header_key:
        raise AuthenticationError("Conflicting API credentials were provided.")
    raw_key = bearer_key or header_key
    if not raw_key:
        raise AuthenticationError("Missing API key. Provide it via 'Authorization: Bearer <key>'.")
    if len(raw_key) > 512:
        raise AuthenticationError("Invalid API key.")

    clients = get_downstream(request)
    response = await clients.request(
        "auth",
        "POST",
        "/internal/validate-key",
        request=request,
        json={"raw_key": raw_key},
        retry_safe=True,
    )
    if response.status_code in {401, 403}:
        raise AuthenticationError("Invalid or expired API key.")
    if response.status_code != 200:
        raise DownstreamUnavailableError(
            "Authentication service is temporarily unavailable.",
            details={"service": "auth", "upstream_status": response.status_code},
        )
    try:
        principal = ApiKey.model_validate(response.json())
    except (ValueError, ValidationError) as exc:
        logger.error("auth_service_invalid_principal")
        raise DownstreamResponseError(
            "Authentication service returned an invalid principal.",
            details={"service": "auth"},
        ) from exc
    if not principal.is_active:
        raise AuthenticationError("Invalid or expired API key.")
    return principal


async def enforce_rate_limit(
    request: Request,
    api_key: ApiKey = Depends(get_api_key),
) -> ApiKey:
    """Enforce per-minute and per-day limits atomically in Redis."""

    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise DownstreamUnavailableError("Quota service is unavailable.", details={"service": "redis"})
    try:
        minute_ok = await redis.check_rate_limit(
            f"rl:{api_key.id}:minute", api_key.requests_per_minute, 60
        )
        day_ok = await redis.check_rate_limit(
            f"rl:{api_key.id}:day", api_key.requests_per_day, 86_400
        )
    except Exception as exc:
        logger.error("rate_limit_store_unavailable", error_type=type(exc).__name__)
        raise DownstreamUnavailableError("Quota service is unavailable.", details={"service": "redis"}) from exc

    if not minute_ok:
        raise RateLimitError(
            "Per-minute rate limit exceeded.",
            details={"limit": api_key.requests_per_minute, "window": "1m"},
        )
    if not day_ok:
        raise RateLimitError(
            "Per-day rate limit exceeded.",
            details={"limit": api_key.requests_per_day, "window": "24h"},
        )
    return api_key


async def enforce_budget(
    request: Request,
    api_key: ApiKey = Depends(enforce_rate_limit),
) -> ApiKey:
    """Block requests whose cached Billing Service spend reaches the key budget."""

    if api_key.monthly_budget_usd is None:
        return api_key
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise DownstreamUnavailableError("Quota service is unavailable.", details={"service": "redis"})
    try:
        current_spend = await redis.get_monthly_spend(api_key.id)
    except Exception as exc:
        logger.error("budget_store_unavailable", error_type=type(exc).__name__)
        raise DownstreamUnavailableError("Quota service is unavailable.", details={"service": "redis"}) from exc
    if current_spend >= api_key.monthly_budget_usd:
        raise BudgetExceededError(
            f"Monthly budget of ${api_key.monthly_budget_usd:.2f} USD has been reached.",
            details={"spend": round(current_spend, 6), "budget": api_key.monthly_budget_usd},
        )
    return api_key


def enforce_model_whitelist(model: str, api_key: ApiKey) -> None:
    """Reject models outside the allow-list attached to the validated key."""

    if api_key.allowed_models and model not in api_key.allowed_models:
        raise ModelNotAllowedError(
            f"Model '{model}' is not permitted for this API key.",
            details={"allowed_models": api_key.allowed_models},
        )
