"""Request correlation middleware owned by the Gateway."""

from __future__ import annotations

import re
import uuid
from typing import Any

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach a safe request ID to request state, logs, downstream calls, and responses."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        inbound = request.headers.get("X-Request-Id", "")
        request_id = inbound if _REQUEST_ID_RE.fullmatch(inbound) else uuid.uuid4().hex
        request.state.request_id = request_id
        structlog.contextvars.bind_contextvars(request_id=request_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-Id"] = request_id
            return response
        finally:
            structlog.contextvars.unbind_contextvars("request_id")
