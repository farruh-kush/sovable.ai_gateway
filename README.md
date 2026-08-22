# Gateway Microservice

**Author: Farruh**

The Gateway is the public HTTP boundary for the AI Routing Layer. This repository is a self-contained deployment unit for the Gateway service. It preserves the OpenAI-compatible request and response contract while enforcing API-key policy, quotas, request correlation, cache coordination, and downstream failure isolation.

## Request flow

```text
Client
  -> Gateway edge middleware
     -> request ID and body-size checks
     -> OpenAI-compatible validation
     -> Auth Service API-key validation
     -> Redis rate limit and monthly budget checks
     -> model allow-list enforcement
     -> Router / Billing / Provider boundary
     -> normalized response or SSE stream
```

The Gateway never forwards a client API key to Router, Billing, or Provider. It sends only the validated principal identifiers needed for internal accounting and authorization. Auth cookies and authorization headers are limited to the Auth Service proxy routes.

## Public endpoints

| Endpoint | Authentication | Downstream | Behavior |
|---|---|---|---|
| `GET /health` | None | Redis and pool status | Liveness response; returns HTTP 200 even when degraded. |
| `GET /readyz` | None | Redis and pool status | Readiness response; returns HTTP 503 until startup dependencies are ready. |
| `POST /v1/chat/completions` | API key | Router | OpenAI-compatible JSON or `text/event-stream`; cache is used only for deterministic non-streaming requests. |
| `POST /v1/embeddings` | API key | Router | Normalized embedding response. |
| `GET /v1/models` | API key | Router | Authenticated model catalogue. |
| `GET /v1/generations/{generation_id}` | API key | Billing | User-scoped generation metadata. |
| `/auth/*` | Session-dependent | Auth | Registration, refresh, logout, session, and OAuth activation proxy routes. |
| `/v1/keys` | `X-Admin-Key` | Auth | Admin-only API-key management. |
| `GET /v1/admin/overview` | `X-Admin-Key` | Router and Provider | Sanitized operational snapshot. |

All application errors use the stable envelope below. Upstream response bodies are not copied into public errors.

```json
{
  "error": {
    "code": "downstream_unavailable",
    "message": "Downstream service 'router' is unavailable.",
    "service": "router"
  }
}
```

Every response receives `X-Request-Id`. A caller-supplied ID is reused only when it matches the safe character and length policy; otherwise the Gateway generates a new ID. The same ID is placed on allow-listed downstream requests and in structured logs.

## Configuration

Configuration is environment-driven. No provider credentials or admin keys belong in source control.

| Variable | Default | Purpose |
|---|---:|---|
| `APP_ENV` | `development` | Use `production` to activate production safety validation. |
| `LOG_LEVEL` | `INFO` | Structured log level. |
| `CORS_ORIGINS` | `["*"]` | JSON list of browser origins; a wildcard is rejected in production. |
| `MAX_BODY_BYTES` | `2000000` | Maximum request body declared by `Content-Length`. |
| `DOCS_ENABLED` | `true` | Enable `/docs` and `/redoc`; disable in restricted production environments. |
| `AUTH_SERVICE_URL` | `http://auth:8001` | Auth and activation boundary. |
| `ROUTER_SERVICE_URL` | `http://router:8002` | Routing and model boundary. |
| `BILLING_SERVICE_URL` | `http://billing:8004` | Generation metadata and billing boundary. |
| `PROVIDER_SERVICE_URL` | `http://provider:8003` | Provider health boundary used by admin overview. |
| `REDIS_URL` | `redis://redis:6379/0` | Atomic rate limits, monthly spend snapshot, and response cache. |
| `REDIS_REQUIRED` | `true` | Reserved operational flag; quota failures remain fail-closed. |
| `ADMIN_API_KEY` | `change-me-in-production` | Admin credential; production startup rejects the default. |
| `DOWNSTREAM_MAX_RETRIES` | `2` | Maximum retries for explicitly retry-safe requests. |
| `DOWNSTREAM_RETRY_BACKOFF_SECONDS` | `0.05` | Exponential backoff base. |
| `DOWNSTREAM_MAX_CONNECTIONS` | `200` | Per-service connection-pool ceiling. |
| `DOWNSTREAM_MAX_KEEPALIVE_CONNECTIONS` | `50` | Per-service keep-alive pool ceiling. |
| `*_CONNECT_TIMEOUT` | service-specific | Connection establishment budget. |
| `*_READ_TIMEOUT` | service-specific | Response/read budget; Router defaults to 120 seconds for completions. |
| `*_WRITE_TIMEOUT` | service-specific | Request upload budget. |
| `*_POOL_TIMEOUT` | service-specific | Wait-for-connection budget. |
| `CACHE_ENABLED` | `true` | Enable deterministic non-streaming chat caching. |
| `CACHE_TTL_SECONDS` | `3600` | Maximum response-cache lifetime. |
| `CACHE_LOCK_TTL_SECONDS` | `30` | Cross-worker single-flight lock lifetime. |
| `CACHE_LOCK_WAIT_SECONDS` | `1.0` | Maximum wait for another worker to populate a cache entry. |
| `CACHE_LOCK_POLL_SECONDS` | `0.025` | Cross-worker cache-lock polling interval. |

Use `.env.example` as a local-development starting point. In production, inject values through the deployment secret mechanism rather than copying a local `.env` file into the image.

## Dependency boundaries

| Dependency | Gateway responsibility | Failure behavior |
|---|---|---|
| Auth Service | Validate raw API keys and serve activation/session flows. | Invalid keys return `401`; unreachable Auth returns structured `503`; malformed Auth JSON returns `502`. |
| Redis | Enforce atomic sliding-window quotas, read monthly spend snapshots, and coordinate deterministic cache misses. | Quota and budget checks fail closed with structured `503`; health becomes degraded. |
| Router Service | Route chat and embedding requests and provide model metadata. | Non-streaming errors map to `502`/`503`; response schemas are validated before return. POST completion retries are disabled to avoid duplicate work. |
| Billing Service | Return user-scoped generation metadata. | `401`, `403`, and `404` become an ownership-safe authorization response; transport and schema failures are sanitized. |
| Provider Service | Supply provider health data for admin overview only. | Admin overview reports partial `unavailable` status and never exposes provider credentials. |

The pooled HTTP clients are created once per process and closed during lifespan shutdown. Retry is restricted to idempotent or explicitly retry-safe operations. Streaming POSTs are never retried after a response has begun, because replaying a partially consumed generation can duplicate work or corrupt client state.

## Rate limits, quotas, and caching

Rate limits use Redis sorted sets and an atomic Lua decision: expired entries are removed, the current count is checked, and the request is recorded only when capacity remains. Minute and day limits are checked per validated API-key ID. Monthly budget enforcement reads the Billing Service spend snapshot from Redis and blocks at or above the configured limit.

Cache keys include the validated API-key ID and the complete serialized request, including provider preferences and response format. This prevents cross-tenant or cross-policy cache reuse. Only non-streaming requests with `temperature=0` are cacheable. Cache misses are single-flight within a worker and use a short Redis lock across workers. Invalid cache entries are treated as misses.

## Streaming SSE behavior

`POST /v1/chat/completions` with `stream=true` returns `text/event-stream` with `Cache-Control: no-cache, no-transform`, `Connection: keep-alive`, and `X-Accel-Buffering: no`. Upstream SSE lines are forwarded without inventing provider-specific content. If the Router becomes unavailable before or during the stream, the Gateway emits a structured SSE error event followed by `data: [DONE]`.

## Logs and debugging

Logs are structured and should be searched by `request_id`. The Gateway emits events such as `auth_service_invalid_principal`, `downstream_timeout`, `downstream_unreachable`, `rate_limit_exceeded`, `cache_entry_invalid`, and `stream_downstream_error`. Sensitive values are intentionally omitted: raw API keys, cookies, authorization values, prompts, response bodies, and provider credentials must not appear in logs.

A useful incident trace starts with the client-visible `X-Request-Id`, follows the same ID through Gateway and downstream service logs, then compares the endpoint, sanitized service name, upstream status, and elapsed time. The Gateway error envelope is the public contract; internal stack traces stay in service logs.

## Local run

From the repository root, install the Gateway and its test tools:

```bash
sudo pip3 install -e ".[dev]"
```

For a local process with Redis and downstream services available:

```bash
export APP_ENV=development
export AUTH_SERVICE_URL=http://127.0.0.1:8001
export ROUTER_SERVICE_URL=http://127.0.0.1:8002
export BILLING_SERVICE_URL=http://127.0.0.1:8004
export PROVIDER_SERVICE_URL=http://127.0.0.1:8003
export REDIS_URL=redis://127.0.0.1:6379/0
export ADMIN_API_KEY=local-only-admin-key
uvicorn gateway.main:app --host 127.0.0.1 --port 8000 --reload
```

For a dependency-free deterministic validation run, use the service test suite. It uses in-process HTTP transports and fake dependencies, so it does not contact provider APIs or require secrets:

```bash
python3 -m pytest -q
ruff check src tests
```

## Rollback and recovery

Rollback the Gateway image or deployment to the last known-good immutable build, then verify `/readyz` and a non-sensitive authenticated smoke request. Do not roll back Redis schema or cache data for a Gateway-only release; rate-limit keys and cache entries are version-independent and expire naturally. If the cache is suspected of returning stale or invalid data, set `CACHE_ENABLED=false` and redeploy or restart the Gateway workers. If a downstream is unstable, reduce traffic through routing policy or disable the affected provider in the Router/Provider control plane rather than bypassing Gateway authentication and quotas.

When recovering from an incident, preserve the request ID, deployment version, configuration checksum, upstream status, and test result. Rotate `ADMIN_API_KEY` through the secret manager if it was exposed. Never include credentials, cookies, prompts, or complete upstream response bodies in an incident ticket.
