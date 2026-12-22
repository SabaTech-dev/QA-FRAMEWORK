"""Tests for RateLimitMiddleware._get_identifier (S-1 HIGH, REA-1).

X-Forwarded-For is client-controlled behind cloudflared (the tunnel does not
overwrite the first XFF element), so deriving rate-limit identity from it lets
an attacker rotate identity and bypass limits on /auth/login, /auth/register
and /beta/signup. Identity must come from CF-Connecting-IP (set by Cloudflare
at the edge) with fallback to the immediate peer; XFF is never trusted.

Assumed proxy chain: cloudflared -> nginx -> uvicorn.
"""

import pytest
from starlette.requests import Request

# dashboard/backend/tests/conftest.py puts the backend root on sys.path;
# imports are flat (from middleware..., from core...).
from middleware.rate_limit import RateLimitMiddleware


def make_request(headers: dict, peer_ip: str = "10.0.0.9") -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/auth/login",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (peer_ip, 51234),
    }
    return Request(scope)


@pytest.fixture(scope="module")
def middleware() -> RateLimitMiddleware:
    return RateLimitMiddleware(app=None)


def test_same_real_ip_different_xff_shares_identity(middleware):
    # Two requests from the same real IP with spoofed, differing XFF values
    # must land in the SAME bucket (regression test for identity rotation).
    r1 = make_request({"X-Forwarded-For": "1.2.3.4"})
    r2 = make_request({"X-Forwarded-For": "5.6.7.8"})
    assert middleware._get_identifier(r1) == middleware._get_identifier(r2)


def test_cf_connecting_ip_is_used(middleware):
    r = make_request(
        {"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": "1.2.3.4"},
        peer_ip="10.0.0.9",
    )
    assert middleware._get_identifier(r) == "ip:203.0.113.7"


def test_fallback_to_immediate_peer_when_no_cf_header(middleware):
    r = make_request({}, peer_ip="192.0.2.55")
    assert middleware._get_identifier(r) == "ip:192.0.2.55"


def test_malicious_xff_never_changes_identity(middleware):
    # XFF alone (no CF header) must not influence the identifier at all.
    r = make_request({"X-Forwarded-For": "9.9.9.9, 10.0.0.1"})
    assert middleware._get_identifier(r) == "ip:10.0.0.9"


def test_user_identity_still_wins(middleware):
    r = make_request({"CF-Connecting-IP": "203.0.113.7"})
    r.state.user = type("U", (), {"id": "u-1"})()
    assert middleware._get_identifier(r) == "user:u-1"
