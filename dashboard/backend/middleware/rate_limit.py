"""
Rate Limiting Middleware

Implements granular rate limiting:
- Per-plan limits (Free: 100/hr, Pro: 1,000/hr, Enterprise: 10,000/hr)
- Per-endpoint limits (login: 20/min, executions: 60/min)
- Burst protection
- Redis-backed for distributed rate limiting
"""

import time
from typing import Optional, Callable
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
import structlog

from core.rate_limit_config import get_rate_limit, get_burst_limit, get_endpoint_limit
from services.cache_service import get_redis_client

logger = structlog.get_logger()


class RateLimiter:
    """
    Redis-backed rate limiter with sliding window algorithm

    Features:
    - Per-plan rate limiting
    - Endpoint-specific limits
    - Burst protection
    - Sliding window for accurate rate limiting
    """

    def __init__(self, redis_client=None):
        """
        Initialize rate limiter

        Args:
            redis_client: Redis client (optional, will use default if not provided)
        """
        self.redis = redis_client or get_redis_client()
        self.prefix = "ratelimit:"

        # D-1 HIGH (REA-1): fail-closed circuit breaker. Redis failures must not
        # leave the public surface unlimited (the old "fail open" behavior).
        self.failure_threshold = 3
        self.recovery_seconds = 30
        self._consecutive_failures = 0
        self._circuit_opened_at: Optional[float] = None

    async def is_allowed(self, identifier: str, plan: str, endpoint: str) -> tuple[bool, dict]:
        """
        Check if request is allowed

        Args:
            identifier: Unique identifier (user_id or IP)
            plan: User's subscription plan
            endpoint: API endpoint path

        Returns:
            Tuple of (is_allowed, rate_limit_info)
        """
        current_time = time.time()

        # Get limits
        hourly_limit = get_rate_limit(plan)
        burst_limit = get_burst_limit(plan)
        endpoint_limit = get_endpoint_limit(endpoint)

        # Check endpoint-specific limit first
        if endpoint_limit:
            endpoint_key = f"{self.prefix}endpoint:{identifier}:{endpoint}"
            is_allowed, info = await self._check_limit(
                endpoint_key,
                endpoint_limit,
                window=60,  # 1 minute
            )
            if not is_allowed:
                return False, info

        # Check burst limit
        burst_key = f"{self.prefix}burst:{identifier}"
        is_allowed, burst_info = await self._check_limit(
            burst_key,
            burst_limit,
            window=60,  # 1 minute
        )
        if not is_allowed:
            return False, burst_info

        # Check hourly limit
        hourly_key = f"{self.prefix}hourly:{identifier}"
        is_allowed, hourly_info = await self._check_limit(
            hourly_key,
            hourly_limit,
            window=3600,  # 1 hour
        )
        if not is_allowed:
            return False, hourly_info

        # All checks passed
        return True, hourly_info

    async def _check_limit(self, key: str, limit: int, window: int) -> tuple[bool, dict]:
        """
        Check rate limit using sliding window

        Args:
            key: Redis key
            limit: Maximum requests allowed
            window: Time window in seconds

        Returns:
            Tuple of (is_allowed, rate_limit_info)
        """
        current_time = time.time()
        window_start = current_time - window

        if self._circuit_opened_at is not None:
            elapsed = current_time - self._circuit_opened_at
            if elapsed < self.recovery_seconds:
                # Circuit OPEN: reject degraded instead of exposing the surface
                return False, {
                    "limit": limit,
                    "remaining": 0,
                    "reset": int(self._circuit_opened_at + self.recovery_seconds),
                    "window": window,
                    "degraded": True,
                }
            # HALF-OPEN: fall through and let the Redis attempt decide

        try:
            # Remove old entries
            await self.redis.zremrangebyscore(key, 0, window_start)

            # Count current entries
            current_count = await self.redis.zcard(key)

            # Calculate remaining
            remaining = max(0, limit - current_count)

            # Check if allowed
            is_allowed = current_count < limit

            if is_allowed:
                # Add current request
                await self.redis.zadd(key, {str(current_time): current_time})
                # Set expiry
                await self.redis.expire(key, window)

            # Redis answered: close circuit if it was half-open (state change -> alert)
            if self._circuit_opened_at is not None:
                self._circuit_opened_at = None
                self._consecutive_failures = 0
                logger.info("Rate limiter circuit CLOSED: Redis recovered")
            else:
                self._consecutive_failures = 0

            # Prepare info
            info = {
                "limit": limit,
                "remaining": remaining,
                "reset": int(current_time + window),
                "window": window,
            }

            return is_allowed, info

        except Exception as e:
            logger.error("Rate limit check failed", error=str(e), key=key)
            self._consecutive_failures += 1
            if (
                self._consecutive_failures >= self.failure_threshold
                and self._circuit_opened_at is None
            ):
                self._circuit_opened_at = current_time
                logger.critical(
                    "Rate limiter circuit OPEN: Redis failing repeatedly, "
                    "requests will be rejected as degraded",
                    failures=self._consecutive_failures,
                    key=key,
                )
            if self._circuit_opened_at is not None:
                return False, {
                    "limit": limit,
                    "remaining": 0,
                    "reset": int(self._circuit_opened_at + self.recovery_seconds),
                    "window": window,
                    "degraded": True,
                }
            # Under threshold: legacy fail-open allow until circuit trips
            return True, {"limit": limit, "remaining": limit, "error": str(e)}


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Rate limiting middleware for FastAPI

    Usage:
        app.add_middleware(RateLimitMiddleware)
    """

    def __init__(self, app, rate_limiter: Optional[RateLimiter] = None):
        super().__init__(app)
        self.rate_limiter = rate_limiter or RateLimiter()

        # Paths to skip rate limiting.
        # NOTE (card f90a8079): FastAPI redirect_slashes 307-redirects /metrics to
        # /metrics/, so this middleware sees the TRAILING-SLASH variant. Compare
        # with trailing slashes stripped on BOTH sides; the request path itself
        # is never mutated.
        self.skip_paths = {
            "/metrics",
            "/health",
            "/api/v1/health",
            "/docs",
            "/redoc",
            "/openapi.json",
        }
        self._skip_paths_norm = {p.rstrip("/") for p in self.skip_paths}

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """Process request with rate limiting"""

        # Skip rate limiting for certain paths (trailing-slash tolerant)
        if request.url.path.rstrip("/") in self._skip_paths_norm:
            return await call_next(request)

        # Get identifier (user_id or IP)
        identifier = self._get_identifier(request)

        # Get plan (from user or default to free)
        plan = self._get_plan(request)

        # Check rate limit
        is_allowed, rate_info = await self.rate_limiter.is_allowed(
            identifier=identifier, plan=plan, endpoint=request.url.path
        )

        # Add rate limit headers
        headers = {
            "X-RateLimit-Limit": str(rate_info.get("limit", 0)),
            "X-RateLimit-Remaining": str(rate_info.get("remaining", 0)),
            "X-RateLimit-Reset": str(rate_info.get("reset", 0)),
        }

        if not is_allowed and rate_info.get("degraded"):
            # D-1 HIGH (REA-1): circuit open -> 503 degraded, NOT 429
            logger.warning(
                "Rate limiter degraded", identifier=identifier, endpoint=request.url.path
            )
            return JSONResponse(
                status_code=503,
                content={"detail": "Rate limiter degraded"},
                headers={"Retry-After": str(rate_info.get("reset", 30))},
            )

        if not is_allowed:
            # Rate limit exceeded
            logger.warning(
                "Rate limit exceeded",
                identifier=identifier,
                endpoint=request.url.path,
                limit=rate_info.get("limit"),
            )

            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Rate limit exceeded",
                    "limit": rate_info.get("limit"),
                    "reset": rate_info.get("reset"),
                },
                headers=headers,
            )

        # Process request
        response = await call_next(request)

        # Add rate limit headers to response
        for key, value in headers.items():
            response.headers[key] = value

        return response

    def _get_identifier(self, request: Request) -> str:
        """Get unique identifier for rate limiting"""
        # Try to get user_id from state
        if hasattr(request.state, "user") and request.state.user:
            return f"user:{request.state.user.id}"

        # Fall back to IP address.
        # S-1 HIGH (REA-1): never trust X-Forwarded-For — its first element is
        # client-controlled behind cloudflared (the tunnel does not overwrite
        # it), so spoofing it rotates rate-limit identity and bypasses limits
        # on /auth/* and /beta/signup. Identity is CF-Connecting-IP, set by
        # Cloudflare at the tunnel edge; proxy chain assumed:
        # cloudflared -> nginx -> uvicorn.
        # Without that header, fall back to the immediate TCP peer.
        cf_ip = request.headers.get("CF-Connecting-IP")
        if cf_ip:
            return f"ip:{cf_ip.strip()}"

        client_ip = request.client.host if request.client else "unknown"
        return f"ip:{client_ip}"

    def _get_plan(self, request: Request) -> str:
        """Get user's plan for rate limiting"""
        # Try to get plan from user
        if hasattr(request.state, "user") and request.state.user:
            return getattr(request.state.user, "subscription_plan", "free")

        # Default to free plan
        return "free"
