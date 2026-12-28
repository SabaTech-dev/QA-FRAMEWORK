"""Unit tests for LLMGatewayResponseProvider (card 2f9afe89).

AC-2 of the card: the provider must stay unit-testable with NO network.
These tests inject an ``httpx.Client`` backed by ``MockTransport`` so the
gateway is fully simulated in-process.

Covered contracts:
- Happy path: OpenAI-compatible payload -> Bearer auth + browser UA,
  completion content returned verbatim; per-call model override.
- Missing API key fails closed with a clear error (no HTTP call).
- Non-200 -> sanitized LLMGatewayProviderError carrying the status code,
  never the upstream body (CWE-209 / S-3).
- Timeout / connection errors -> LLMGatewayProviderError.
- Malformed bodies (bad JSON, missing keys, non-string content).
- Empty completion returned verbatim (measurable bad answer).
- ``create_response_provider_from_env``: None without any API key; reads
  ACCURACY_PROVIDER_* overrides; sane defaults with only the key set.
"""

import json

import httpx
import pytest

from src.infrastructure.accuracy_testing.llm_gateway_provider import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LLMGatewayProviderError,
    LLMGatewayResponseProvider,
    create_response_provider_from_env,
)

API_KEY = "test-key-1234"


def _gateway(content):
    """Build an httpx.Client whose transport answers one chat completion."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": content}}
                ]
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _ok_client(record):
    def handler(request: httpx.Request) -> httpx.Response:
        record.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    return httpx.Client(transport=httpx.MockTransport(handler))


def _provider(client, **kwargs) -> LLMGatewayResponseProvider:
    defaults = dict(
        api_key=API_KEY,
        base_url="https://gateway.test/v1/chat/completions",
        model="model-under-test",
        http_client=client,
    )
    defaults.update(kwargs)
    return LLMGatewayResponseProvider(**defaults)


class TestHappyPath:
    def test_returns_completion_verbatim(self):
        provider = _provider(_gateway("Article 99 liability applies."))
        assert provider.get_response("What is the rule?") == "Article 99 liability applies."

    def test_sends_bearer_auth_and_browser_ua(self):
        record = []
        provider = _provider(_ok_client(record))
        provider.get_response("q")
        request = record[0]
        assert request.headers["Authorization"] == "Bearer " + API_KEY
        assert "Mozilla" in request.headers["User-Agent"]

    def test_payload_carries_model_and_prompt(self):
        record = []
        provider = _provider(_ok_client(record))
        provider.get_response("benchmark question")
        payload = json.loads(record[0].content)
        assert payload["model"] == "model-under-test"
        assert any("benchmark question" in str(m) for m in payload["messages"])

    def test_per_call_model_override(self):
        record = []
        provider = _provider(_ok_client(record))
        provider.get_response("q", model="other-model")
        payload = json.loads(record[0].content)
        assert payload["model"] == "other-model"

    def test_empty_completion_returned_verbatim(self):
        provider = _provider(_gateway(""))
        assert provider.get_response("q") == ""


class TestFailClosed:
    def test_missing_api_key_raises_without_http_call(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={})

        provider = _provider(httpx.Client(transport=httpx.MockTransport(handler)), api_key="")
        with pytest.raises(LLMGatewayProviderError, match="API key missing"):
            provider.get_response("q")
        assert calls == []


class TestGatewayErrors:
    def _failing_client(self, exc):
        def handler(request):
            raise exc

        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_timeout_is_sanitized(self):
        provider = _provider(self._failing_client(httpx.ReadTimeout("boom")))
        with pytest.raises(LLMGatewayProviderError, match="Gateway timeout"):
            provider.get_response("q")

    def test_connection_error_is_sanitized(self):
        provider = _provider(self._failing_client(httpx.ConnectError("refused")))
        with pytest.raises(LLMGatewayProviderError, match="Gateway connection error"):
            provider.get_response("q")

    def test_http_error_carries_status_not_body(self):
        def handler(request):
            return httpx.Response(403, text='{"error":"secret upstream detail"}')

        provider = _provider(httpx.Client(transport=httpx.MockTransport(handler)))
        with pytest.raises(LLMGatewayProviderError) as excinfo:
            provider.get_response("q")
        message = str(excinfo.value)
        assert "403" in message
        assert "secret upstream detail" not in message


class TestMalformedResponses:
    def test_non_json_body(self):
        def handler(request):
            return httpx.Response(200, text="<html>not json</html>")

        provider = _provider(httpx.Client(transport=httpx.MockTransport(handler)))
        with pytest.raises(LLMGatewayProviderError, match="Malformed"):
            provider.get_response("q")

    def test_missing_choices(self):
        def handler(request):
            return httpx.Response(200, json={"choices": []})

        provider = _provider(httpx.Client(transport=httpx.MockTransport(handler)))
        with pytest.raises(LLMGatewayProviderError, match="Malformed"):
            provider.get_response("q")

    def test_null_content_rejected(self):
        def handler(request):
            return httpx.Response(200, json={"choices": [{"message": {"content": None}}]})

        provider = _provider(httpx.Client(transport=httpx.MockTransport(handler)))
        with pytest.raises(LLMGatewayProviderError, match="non-string content"):
            provider.get_response("q")


class TestEnvFactory:
    ENV_VARS = (
        "ACCURACY_PROVIDER_API_KEY",
        "OPENCODE_GO_API_KEY",
        "ACCURACY_PROVIDER_BASE_URL",
        "ACCURACY_PROVIDER_MODEL",
        "ACCURACY_PROVIDER_TIMEOUT_S",
        "ACCURACY_PROVIDER_MAX_TOKENS",
    )

    def test_returns_none_without_any_key(self, monkeypatch):
        for var in self.ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        assert create_response_provider_from_env() is None

    def test_builds_from_env_overrides(self, monkeypatch):
        monkeypatch.setenv("ACCURACY_PROVIDER_API_KEY", "env-key")
        monkeypatch.setenv("ACCURACY_PROVIDER_BASE_URL", "https://gw.test/x")
        monkeypatch.setenv("ACCURACY_PROVIDER_MODEL", "env-model")
        provider = create_response_provider_from_env()
        assert provider is not None
        assert provider.api_key == "env-key"
        assert provider.base_url == "https://gw.test/x"
        assert provider.model == "env-model"

    def test_defaults_when_only_key_set(self, monkeypatch):
        for var in self.ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("ACCURACY_PROVIDER_API_KEY", "env-key")
        provider = create_response_provider_from_env()
        assert provider is not None
        assert provider.base_url == DEFAULT_BASE_URL
        assert provider.model == DEFAULT_MODEL
