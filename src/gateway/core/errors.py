"""Gateway-specific exceptions with stable public error contracts."""

from __future__ import annotations

from typing import Any

from ai_routing_shared.exceptions import RoutingLayerError


class GatewayError(RoutingLayerError):
    """Base class for errors owned by the Gateway boundary."""


class BadRequestError(GatewayError):
    """Raised when a proxied request body cannot be decoded safely."""

    http_status = 400
    error_code = "invalid_request"


class DownstreamServiceError(GatewayError):
    """Raised when a downstream service returns a non-retriable failure."""

    http_status = 502
    error_code = "downstream_error"


class DownstreamUnavailableError(GatewayError):
    """Raised when a downstream service cannot be reached after retries."""

    http_status = 503
    error_code = "downstream_unavailable"


class DownstreamResponseError(GatewayError):
    """Raised when a downstream response violates the shared contract."""

    http_status = 502
    error_code = "invalid_downstream_response"


def downstream_details(service: str, status_code: int | None = None) -> dict[str, Any]:
    """Return non-sensitive diagnostics suitable for a public error envelope."""

    details: dict[str, Any] = {"service": service}
    if status_code is not None:
        details["upstream_status"] = status_code
    return details
