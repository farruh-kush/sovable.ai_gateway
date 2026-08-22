"""Gateway liveness and readiness probes."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

router = APIRouter()


async def _dependency_status(request: Request) -> dict[str, str]:
    redis = getattr(request.app.state, "redis", None)
    downstream = getattr(request.app.state, "downstream", None)
    redis_ok = False
    if redis is not None:
        try:
            redis_ok = await redis.ping()
        except (OSError, RuntimeError):
            redis_ok = False
    downstream_ok = downstream is not None
    return {
        "redis": "ok" if redis_ok else "unavailable",
        "downstream": "ok" if downstream_ok else "unavailable",
    }


@router.get("/health")
async def health(request: Request) -> dict[str, object]:
    """Return liveness plus dependency signals without requiring credentials."""

    dependencies = await _dependency_status(request)
    return {
        "status": "healthy" if all(value == "ok" for value in dependencies.values()) else "degraded",
        "service": "gateway",
        "dependencies": dependencies,
    }


@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """Expose process and application metrics for the cluster scraper."""

    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/readyz")
async def readiness(request: Request) -> JSONResponse:
    """Return 503 until startup completed and quota/downstream dependencies are ready."""

    dependencies = await _dependency_status(request)
    ready = bool(getattr(request.app.state, "ready", False)) and all(
        value == "ok" for value in dependencies.values()
    )
    payload = {
        "status": "ready" if ready else "not_ready",
        "service": "gateway",
        "dependencies": dependencies,
    }
    return JSONResponse(payload, status_code=200 if ready else 503)
