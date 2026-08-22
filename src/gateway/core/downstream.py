"""Outbound HTTP boundaries for Gateway-owned downstream services."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import Request

from ai_routing_shared.utils import get_logger

from .config import GatewaySettings
from .errors import (
    DownstreamServiceError,
    DownstreamUnavailableError,
    downstream_details,
)

logger = get_logger(__name__)
_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class TimeoutPolicy:
    """Separate connection and read budgets prevent hung downstream calls."""

    connect: float
    read: float
    write: float
    pool: float

    def as_httpx(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect,
            read=self.read,
            write=self.write,
            pool=self.pool,
        )


class DownstreamClients:
    """Connection-pooled clients with an explicit service boundary."""

    def __init__(self, settings: GatewaySettings) -> None:
        self.settings = settings
        self._clients: dict[str, httpx.AsyncClient] = {}
        self._policies = {
            "auth": TimeoutPolicy(settings.auth_connect_timeout, settings.auth_read_timeout, settings.auth_write_timeout, settings.auth_pool_timeout),
            "router": TimeoutPolicy(settings.router_connect_timeout, settings.router_read_timeout, settings.router_write_timeout, settings.router_pool_timeout),
            "billing": TimeoutPolicy(settings.billing_connect_timeout, settings.billing_read_timeout, settings.billing_write_timeout, settings.billing_pool_timeout),
            "provider": TimeoutPolicy(settings.provider_connect_timeout, settings.provider_read_timeout, settings.provider_write_timeout, settings.provider_pool_timeout),
        }
        self._urls = {
            "auth": settings.auth_service_url,
            "router": settings.router_service_url,
            "billing": settings.billing_service_url,
            "provider": settings.provider_service_url,
        }

    async def start(self) -> None:
        """Create pools once per process instead of once per request."""

        limits = httpx.Limits(
            max_connections=self.settings.downstream_max_connections,
            max_keepalive_connections=self.settings.downstream_max_keepalive_connections,
        )
        for service, base_url in self._urls.items():
            self._clients[service] = httpx.AsyncClient(
                base_url=base_url,
                timeout=self._policies[service].as_httpx(),
                limits=limits,
                follow_redirects=False,
                headers={"User-Agent": "ai-routing-gateway/0.1"},
            )

    async def close(self) -> None:
        """Close all connection pools during application shutdown."""

        clients, self._clients = self._clients, {}
        await asyncio.gather(*(client.aclose() for client in clients.values()))

    def client(self, service: str) -> httpx.AsyncClient:
        """Return a configured client or fail fast on an unknown boundary."""

        try:
            return self._clients[service]
        except KeyError as exc:
            raise RuntimeError(f"Unknown downstream service: {service}") from exc

    def request_headers(self, request: Request, *, content_type: str | None = None) -> dict[str, str]:
        """Build an allow-listed outbound header set; credentials never propagate."""

        headers = {"X-Request-Id": getattr(request.state, "request_id", "")}
        if content_type:
            headers["Content-Type"] = content_type
        user_agent = request.headers.get("user-agent")
        if user_agent:
            headers["User-Agent"] = user_agent[:256]
        return {key: value for key, value in headers.items() if value}

    async def request(
        self,
        service: str,
        method: str,
        path: str,
        *,
        request: Request | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        retry_safe: bool = False,
        retries: int | None = None,
    ) -> httpx.Response:
        """Perform a bounded request and retry only idempotent/transient failures."""

        client = self.client(service)
        max_retries = self.settings.downstream_max_retries if retries is None else max(0, retries)
        outbound_headers = dict(headers or {})
        if request is not None:
            outbound_headers = {
                **self.request_headers(request, content_type="application/json" if json is not None else None),
                **outbound_headers,
            }
        for attempt in range(max_retries + 1):
            try:
                response = await client.request(method, path, json=json, headers=outbound_headers)
            except httpx.TimeoutException as exc:
                if retry_safe and attempt < max_retries:
                    await asyncio.sleep(self.settings.downstream_retry_backoff_seconds * (2**attempt))
                    continue
                logger.warning("downstream_timeout", service=service, method=method, path=path)
                raise DownstreamUnavailableError(
                    f"Downstream service '{service}' timed out.",
                    details=downstream_details(service),
                ) from exc
            except httpx.RequestError as exc:
                if retry_safe and attempt < max_retries:
                    await asyncio.sleep(self.settings.downstream_retry_backoff_seconds * (2**attempt))
                    continue
                logger.warning("downstream_unreachable", service=service, method=method, path=path)
                raise DownstreamUnavailableError(
                    f"Downstream service '{service}' is unavailable.",
                    details=downstream_details(service),
                ) from exc

            if retry_safe and response.status_code in _RETRYABLE_STATUS_CODES and attempt < max_retries:
                await asyncio.sleep(self.settings.downstream_retry_backoff_seconds * (2**attempt))
                continue
            return response

        raise AssertionError("downstream retry loop must return or raise")

    @staticmethod
    def ensure_success(response: httpx.Response, service: str) -> None:
        """Map non-success responses without returning upstream bodies to clients."""

        if response.is_error:
            raise DownstreamServiceError(
                f"Downstream service '{service}' returned an error.",
                details=downstream_details(service, response.status_code),
            )

    @staticmethod
    def json_or_error(response: httpx.Response, service: str) -> dict[str, Any]:
        """Decode a JSON object while preserving the downstream boundary."""

        DownstreamClients.ensure_success(response, service)
        try:
            payload = response.json()
        except ValueError as exc:
            raise DownstreamServiceError(
                f"Downstream service '{service}' returned invalid JSON.",
                details=downstream_details(service, response.status_code),
            ) from exc
        if not isinstance(payload, dict):
            raise DownstreamServiceError(
                f"Downstream service '{service}' returned an invalid payload.",
                details=downstream_details(service, response.status_code),
            )
        return payload

    @asynccontextmanager
    async def stream(
        self,
        service: str,
        method: str,
        path: str,
        *,
        request: Request | None = None,
        json: Any = None,
    ) -> AsyncIterator[httpx.Response]:
        """Open one streaming response; a partially consumed POST is never retried."""

        client = self.client(service)
        headers = self.request_headers(request, content_type="application/json") if request else {}
        try:
            async with client.stream(method, path, json=json, headers=headers) as response:
                if response.is_error:
                    raise DownstreamServiceError(
                        f"Downstream service '{service}' returned an error.",
                        details=downstream_details(service, response.status_code),
                    )
                yield response
        except httpx.TimeoutException as exc:
            raise DownstreamUnavailableError(
                f"Downstream service '{service}' timed out.",
                details=downstream_details(service),
            ) from exc
        except httpx.RequestError as exc:
            raise DownstreamUnavailableError(
                f"Downstream service '{service}' is unavailable.",
                details=downstream_details(service),
            ) from exc
