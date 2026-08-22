"""Authentication, activation, and OAuth proxy routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..core.auth import get_downstream
from ..core.downstream import DownstreamClients
from ..core.errors import BadRequestError, DownstreamServiceError

router = APIRouter()


def _forward_auth_headers(request: Request, *, content_type: str | None = None) -> dict[str, str]:
    """Forward only headers needed for the Auth Service session boundary."""

    headers: dict[str, str] = {}
    for name in ("authorization", "cookie", "user-agent", "origin"):
        value = request.headers.get(name)
        if value:
            headers[name.title()] = value[:4096] if name in {"cookie", "user-agent"} else value
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _copy_auth_response_headers(source: Any, target: JSONResponse | RedirectResponse) -> None:
    """Preserve session cookies and redirects, but not arbitrary upstream headers."""

    location = source.headers.get("location")
    if location:
        target.headers["Location"] = location
    for cookie in source.headers.get_list("set-cookie"):
        target.raw_headers.append((b"set-cookie", cookie.encode("latin-1")))


async def _request_json(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except ValueError as exc:
        raise BadRequestError("Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise BadRequestError("Request body must be a JSON object.")
    return payload


async def _json_proxy(
    request: Request,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    retry_safe: bool = False,
) -> JSONResponse:
    clients: DownstreamClients = get_downstream(request)
    response = await clients.request(
        "auth",
        request.method,
        path,
        request=request,
        json=body,
        headers=_forward_auth_headers(request, content_type="application/json" if body is not None else None),
        retry_safe=retry_safe,
    )
    try:
        payload = response.json()
    except ValueError as exc:
        raise DownstreamServiceError(
            "Authentication service returned invalid JSON.",
            details={"service": "auth", "upstream_status": response.status_code},
        ) from exc
    result = JSONResponse(payload, status_code=response.status_code)
    _copy_auth_response_headers(response, result)
    return result


@router.post("/auth/register/{channel}/start")
async def register_start(channel: str, request: Request) -> JSONResponse:
    return await _json_proxy(request, f"/auth/register/{channel}/start", body=await _request_json(request))


@router.post("/auth/register/{channel}/verify")
async def register_verify(channel: str, request: Request) -> JSONResponse:
    return await _json_proxy(request, f"/auth/register/{channel}/verify", body=await _request_json(request))


@router.post("/auth/refresh")
async def refresh(request: Request) -> JSONResponse:
    return await _json_proxy(request, "/auth/refresh", body=await _request_json(request))


@router.post("/auth/logout")
async def logout(request: Request) -> JSONResponse:
    return await _json_proxy(request, "/auth/logout", body=await _request_json(request))


@router.get("/auth/me")
async def me(request: Request) -> JSONResponse:
    return await _json_proxy(request, "/auth/me", retry_safe=True)


async def _oauth_proxy(request: Request, provider: str, suffix: str) -> RedirectResponse | JSONResponse:
    clients: DownstreamClients = get_downstream(request)
    query = f"?{request.url.query}" if request.url.query else ""
    response = await clients.request(
        "auth",
        "GET",
        f"/auth/oauth/{provider}/{suffix}{query}",
        request=request,
        headers=_forward_auth_headers(request),
        retry_safe=True,
    )
    location = response.headers.get("location")
    if response.is_redirect and location:
        result = RedirectResponse(location, status_code=response.status_code)
        _copy_auth_response_headers(response, result)
        return result
    try:
        payload = response.json()
    except ValueError as exc:
        raise DownstreamServiceError(
            "Authentication service returned invalid OAuth JSON.",
            details={"service": "auth", "upstream_status": response.status_code},
        ) from exc
    result = JSONResponse(payload, status_code=response.status_code)
    _copy_auth_response_headers(response, result)
    return result


@router.get("/auth/oauth/{provider}/start", response_model=None)
async def oauth_start(provider: str, request: Request) -> RedirectResponse | JSONResponse:
    return await _oauth_proxy(request, provider, "start")


@router.get("/auth/oauth/{provider}/callback", response_model=None)
async def oauth_callback(provider: str, request: Request) -> RedirectResponse | JSONResponse:
    return await _oauth_proxy(request, provider, "callback")
