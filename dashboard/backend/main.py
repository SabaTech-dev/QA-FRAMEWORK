import os
import secrets as _secrets
from typing import Optional

from database import get_db_session, init_db
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.responses import Response as FastAPIResponse
from starlette.datastructures import MutableHeaders
from integration.qa_framework_client import get_qa_test_suites
from middleware.apm import APMMiddleware, init_app_info
from middleware.rate_limit import RateLimitMiddleware
from middleware.security_headers import SecurityHeadersMiddleware
from models import User
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from services.auth_service import get_current_user, get_qa_visual_principal

from api.v1 import router as api_router
from api.v1.health import router as health_router
from api.v1.health import set_startup_complete
from api.v1.integrations import include_router as include_integrations_router
from config import settings
from core.logging_config import configure_logging, get_logger
from src.infrastructure.qa_visual import create_qa_visual_router

# Configure structured logging
log_level = os.getenv("LOG_LEVEL", "INFO")
environment = os.getenv("ENVIRONMENT", "development")
configure_logging(log_level=log_level, environment=environment)
logger = get_logger(__name__)

# API docs (OpenAPI/Swagger/Redoc) must not be exposed in production
# (finding F3 of incident 112853a6): FastAPI disables the endpoints when
# the URLs are None.
app = FastAPI(
    title="QA-Framework Dashboard API",
    description="API para la dashboard unificada de QA-FRAMEWORK",
    version="0.1.0",
    openapi_url=None if settings.is_production else "/api/v1/openapi.json",
    docs_url=None if settings.is_production else "/api/v1/docs",
    redoc_url=None if settings.is_production else "/api/v1/redoc",
)


# CORS middleware (F-8 hardening): Bearer auth, no cookies, so no
# credentials. Origins come from CORS_ORIGINS (comma-separated env var);
# localhost dev defaults only apply outside production. Without
# CORS_ORIGINS in production the allowlist is empty (fail closed).

_CORS_ALLOWED_METHODS = frozenset(["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])


class CorsMethodGuardMiddleware:
    """Strip CORS headers from actual responses to non-allowed methods.

    Starlette's CORSMiddleware only enforces the method allowlist on
    preflights; simple requests with a disallowed method (e.g. TRACE) still
    get access-control-allow-origin when the Origin is allowed. Browsers
    reject those anyway, but the negative contract is cheaper to prove than
    to argue about: no CORS headers on methods we do not serve.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"].upper() not in _CORS_ALLOWED_METHODS:

            async def send_without_cors(message):
                if message["type"] == "http.response.start":
                    headers = MutableHeaders(scope=message)
                    if "access-control-allow-origin" in headers:
                        del headers["access-control-allow-origin"]
                await send(message)

            await self.app(scope, receive, send_without_cors)
        else:
            await self.app(scope, receive, send)


def _parse_cors_origins(raw: str) -> tuple[list[str], list[str], list[str]]:
    """Split CORS_ORIGINS with benign normalization (trim + rstrip '/').

    Returns (origins, normalized, discarded): normalized lists entries that
    required a trailing-slash fix, discarded lists entries that ended up
    empty. Normalization only tightens/cleans input; it never widens the
    allowlist (the raw malformed value is not added as-is). The "*"
    wildcard is discarded (fail closed).
    """
    origins: list[str] = []
    normalized: list[str] = []
    discarded: list[str] = []
    for entry in raw.split(","):
        cleaned = entry.strip().rstrip("/")
        if cleaned == "*":
            # ponytail: wildcard allow-all in disguise (CVE-2026-68517) —
            # fail closed, surface via discarded/boot WARN.
            discarded.append(entry.strip())
            continue
        if not cleaned:
            if entry.strip():
                discarded.append(entry.strip())
            continue
        if entry.strip() != cleaned:
            normalized.append(cleaned)
        origins.append(cleaned)
    return origins, normalized, discarded


_cors_origins, _cors_normalized, _cors_discarded = _parse_cors_origins(
    os.getenv("CORS_ORIGINS", "")
)
if _cors_normalized or _cors_discarded:
    # A malformed CORS_ORIGINS used to fail closed silently (empty or
    # mismatched allowlist tumbles the frontend with no clue). Surface it.
    logger.warning(
        "CORS_ORIGINS contained malformed entries (benign normalization "
        "applied; fail-closed allowlist semantics unchanged)",
        extra={
            "event": "cors_origins_normalized",
            "normalized": _cors_normalized,
            "discarded": _cors_discarded,
        },
    )
if not _cors_origins and not settings.is_production:
    _cors_origins = [
        settings.frontend_url,
        "http://localhost:3000",
        "http://localhost:8080",
    ]
# CorsMethodGuard added AFTER CORSMiddleware so it wraps OUTSIDE it
# (add_middleware prepends): request passes the guard first, and the
# response is scrubbed after CORSMiddleware has added its headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=sorted(_CORS_ALLOWED_METHODS),
    allow_headers=["Authorization", "Content-Type"],
)
app.add_middleware(CorsMethodGuardMiddleware)

# Add Security Headers middleware (before other middleware)
app.add_middleware(SecurityHeadersMiddleware)

# Add Rate Limiting middleware
app.add_middleware(RateLimitMiddleware)

# Add APM middleware
app.add_middleware(APMMiddleware)

# Include API routers
app.include_router(api_router, prefix="/api/v1")
app.include_router(health_router, prefix="/api/v1")

# Include integration router
include_integrations_router(app)

# QA Visual router (Fase C) — vendored copy under dashboard/backend/src,
# mounted behind the dashboard auth (S-1) with owner scoping (S-1R):
# every endpoint requires a valid JWT via Depends(get_current_user) and
# reports are scoped to the calling user (QAVisualPrincipal.owner =
# username); superusers (is_superuser) bypass the scoping as admins.
# Reports persisted before owner-scoping are admin-only. The mount still
# requires an explicit deploy opt-in with QA_VISUAL_ENABLED=1.
if os.getenv("QA_VISUAL_ENABLED") == "1":
    app.include_router(
        create_qa_visual_router(
            dependencies=[Depends(get_current_user)],
            get_current_principal=get_qa_visual_principal,
        )
    )

# Accuracy testing router (card c9825844) — vendored copy under
# dashboard/backend/src, same opt-in pattern as qa-visual. Security
# contracts: L-1 per-tenant salt derived server-side (ACCURACY_SPLIT_SECRET,
# required — the router factory fails closed on an empty secret) and L-2
# owner-scoped resources with to_dict_full() served to superusers only.
# Response provider (card 2f9afe89): built from env; None when no API key
# is configured, which keeps POST /accuracy/sessions at its explicit 503
# "no provider configured" signal (fail-closed by omission).
if os.getenv("ACCURACY_TESTING_ENABLED") == "1":
    from src.infrastructure.accuracy_testing.endpoint import create_accuracy_router
    from src.infrastructure.accuracy_testing.llm_gateway_provider import (
        create_response_provider_from_env,
    )
    from src.infrastructure.accuracy_testing.security import AccuracyPrincipal

    def _accuracy_principal(user: User = Depends(get_current_user)) -> AccuracyPrincipal:
        return AccuracyPrincipal(
            owner=str(user.tenant_id) if user.tenant_id else f"user-{user.id}",
            is_admin=bool(user.is_superuser),
        )

    app.include_router(
        create_accuracy_router(
            principal_dependency=_accuracy_principal,
            response_provider=create_response_provider_from_env(),
            split_secret=os.getenv("ACCURACY_SPLIT_SECRET", ""),
        )
    )

# Add Prometheus metrics endpoint — auth-gated (card 0c1d2025, REA-1 I-1 HIGH).
# The old raw ASGI mount (prometheus_client.make_asgi_app) was public: the
# ingress tunnel exposes the whole backend, so /metrics served internal
# Prometheus metrics to anyone. A Mount cannot use Depends directly, so the
# metrics are served by a small FastAPI sub-app whose route declares the auth
# dependency. Access requires either a valid dashboard JWT (get_current_user)
# or the long-lived Prometheus scrape bearer token set via METRICS_BEARER_TOKEN.
# If METRICS_BEARER_TOKEN is unset, only dashboard JWTs authenticate.
# NOTE(2026-12-23): re-aplicado — el merge del fix-batch CORS (base pre-metrics)
# revertió este bloque silenciosamente; detectado en verificación del redeploy.
_metrics_scrape_bearer = HTTPBearer(auto_error=False)


async def _metrics_auth(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_metrics_scrape_bearer),
    db: AsyncSession = Depends(get_db_session),
) -> None:
    """Authorize /metrics: scrape token or dashboard JWT; 401 otherwise."""
    expected_token = os.getenv("METRICS_BEARER_TOKEN", "")
    if expected_token and credentials is not None:
        if _secrets.compare_digest(credentials.credentials, expected_token):
            return
    if credentials is None:
        # HTTPBearer(auto_error=False) never raises; enforce 401 here.
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Fall back to dashboard JWT validation (raises 401 on failure).
    await get_current_user(credentials, db)


metrics_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@metrics_app.get("/", dependencies=[Depends(_metrics_auth)], include_in_schema=False)
async def prometheus_metrics() -> FastAPIResponse:
    return FastAPIResponse(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


app.mount("/metrics", metrics_app)


@app.on_event("startup")
async def startup_event():
    """Initialize database and other resources on startup"""
    logger.info("Initializing QA-Framework Dashboard...")
    await init_db()
    set_startup_complete()

    # Initialize APM
    init_app_info(version="0.1.0", environment=settings.ENVIRONMENT)

    logger.info("QA-Framework Dashboard initialized successfully")


@app.get("/")
async def root():
    return {"message": "QA-Framework Dashboard API", "version": "0.1.0"}


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "qa-framework-dashboard-api"}


@app.get("/api/v1/me")
async def get_current_user_info(current_user: User = Depends(get_current_user)):
    return current_user


@app.get("/api/v1/integration/qa-framework/suites")
async def get_qa_framework_suites(current_user: User = Depends(get_current_user)):
    """Get available test suites from QA-FRAMEWORK"""
    try:
        suites = await get_qa_test_suites()
        return {"suites": suites}
    except Exception as e:
        logger.error(f"Error getting QA-FRAMEWORK suites: {e}")
        raise HTTPException(status_code=500, detail=f"Error connecting to QA-FRAMEWORK: {str(e)}")


# Only run uvicorn directly when executed as script, not when imported
if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
