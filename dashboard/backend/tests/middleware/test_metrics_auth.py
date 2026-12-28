"""Auth-gating tests for the /metrics mount (card 0c1d2025, REA-1 I-1 HIGH).

The Prometheus metrics mount on the dashboard backend was public: the
ingress tunnel exposed the whole app, so https://api-qa.sabatech.dev/metrics
served internal metrics to anyone.

S fix: /metrics is mounted as an auth-gated FastAPI sub-app. A request must
present either a valid dashboard JWT (get_current_user) or the long-lived
scrape bearer token configured via METRICS_BEARER_TOKEN (for Prometheus).
Without credentials the response must be 401 — never 200.
"""

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("fastapi")
pytest.importorskip("prometheus_client")


@pytest.fixture(scope="module")
def main_app():
    import main as dashboard_main

    return importlib.reload(dashboard_main).app


@pytest.fixture(scope="module")
def main_client(main_app):
    return TestClient(main_app)


import importlib  # noqa: E402  (needed by fixtures above)


class TestMetricsAuthGating:
    def test_no_credentials_rejected(self, main_client):
        """Unauthenticated /metrics must NOT answer 200."""
        resp = main_client.get("/metrics")
        assert resp.status_code in (401, 403, 404)
        assert resp.status_code != 200

    def test_invalid_bearer_token_rejected(self, main_client):
        resp = main_client.get("/metrics", headers={"Authorization": "Bearer not-a-real-token"})
        assert resp.status_code in (401, 403)

    def test_scrape_token_grants_access(self, main_app, main_client, monkeypatch):
        """METRICS_BEARER_TOKEN match grants access (Prometheus path)."""
        monkeypatch.setenv("METRICS_BEARER_TOKEN", "test-scrape-token")
        resp = main_client.get("/metrics", headers={"Authorization": "Bearer test-scrape-token"})
        assert resp.status_code == 200
        assert "text/plain" in resp.headers.get("content-type", "")

    def test_wrong_scrape_token_rejected(self, main_app, main_client, monkeypatch):
        monkeypatch.setenv("METRICS_BEARER_TOKEN", "test-scrape-token")
        resp = main_client.get("/metrics", headers={"Authorization": "Bearer wrong-token"})
        assert resp.status_code in (401, 403)

    def test_valid_jwt_grants_access(self, main_client, monkeypatch):
        """A valid dashboard JWT (get_current_user passes) grants access."""
        import main as dashboard_main

        fake_user = object()

        async def fake_get_current_user(credentials=None, db=None):
            return fake_user

        monkeypatch.setattr(dashboard_main, "get_current_user", fake_get_current_user)
        resp = main_client.get("/metrics", headers={"Authorization": "Bearer any-jwt"})
        assert resp.status_code == 200
