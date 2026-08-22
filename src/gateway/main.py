"""API Gateway application entry point."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ai_routing_shared.middleware import error_handler_middleware
from ai_routing_shared.utils import configure_logging, get_logger

from .api import auth as auth_proxy
from .api.v1 import admin, chat, embeddings, generations, health, keys, models
from .core.config import GatewaySettings, get_settings
from .core.downstream import DownstreamClients
from .core.middleware import RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from .core.redis_client import RedisClient
from .core.request_context import RequestContextMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start and stop shared outbound pools and quota storage."""

    settings: GatewaySettings = app.state.settings
    configure_logging(level=settings.log_level, service_name="gateway")
    redis = RedisClient(url=settings.redis_url)
    downstream = DownstreamClients(settings)
    await redis.connect()
    await downstream.start()
    app.state.redis = redis
    app.state.downstream = downstream
    app.state.ready = True
    try:
        yield
    finally:
        app.state.ready = False
        await downstream.close()
        await redis.disconnect()


def _error_response(status_code: int, code: str, message: str, **details: object) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, **details}},
    )


def create_app(settings: GatewaySettings | None = None) -> FastAPI:
    """Create the Gateway application with injectable settings for tests."""

    settings = settings or get_settings()
    logger = get_logger(__name__)
    if settings.app_env != "production" and settings.admin_api_key == "change-me-in-production":
        logger.warning("default_admin_key_in_nonproduction")

    app = FastAPI(
        title="AI Routing Layer — API Gateway",
        version="0.1.0",
        description="Unified OpenAI-compatible API gateway for multiple LLM providers.",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.ready = False
    app.state.cache_locks = {}
    app.dependency_overrides[get_settings] = lambda: settings

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials="*" not in settings.cors_origins,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Api-Key", "X-Admin-Key", "X-Request-Id"],
    )
    app.add_middleware(RequestSizeLimitMiddleware, max_body_bytes=settings.max_body_bytes)
    app.add_middleware(RequestContextMiddleware)
    app.middleware("http")(error_handler_middleware)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [
            {"loc": list(error.get("loc", ())), "msg": error.get("msg", "Invalid value")}
            for error in exc.errors()
        ]
        response = _error_response(422, "invalid_request", "Request validation failed.", fields=fields)
        response.headers["X-Request-Id"] = getattr(request.state, "request_id", "")
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        response = _error_response(exc.status_code, "http_error", str(exc.detail))
        response.headers["X-Request-Id"] = getattr(request.state, "request_id", "")
        return response

    app.include_router(health.router, tags=["Health"])
    app.include_router(auth_proxy.router, tags=["Authentication"])
    app.include_router(admin.router, prefix="/v1", tags=["Admin"])
    app.include_router(chat.router, prefix="/v1", tags=["Chat Completions"])
    app.include_router(embeddings.router, prefix="/v1", tags=["Embeddings"])
    app.include_router(keys.router, prefix="/v1", tags=["API Keys"])
    app.include_router(models.router, prefix="/v1", tags=["Models"])
    app.include_router(generations.router, prefix="/v1", tags=["Generations"])
    return app


app = create_app()
