"""Runtime contract tests for the browser-use 1.x integration.

These tests FORCE the real import of browser_use (the import is never mocked)
and exercise the 1.0 Agent API exactly the way ``BrowserUseService`` uses it.

Rationale (card fbe1e86d, Dependabot PR #159; ported to 1.x by card 942853b3):
the service imports browser_use lazily inside ``_execute_browser_agent``, so
the rest of the suite stays green even when the installed library no longer
matches the code. These tests are the canary: if the pinned
``browser-use==1.0.11`` surface drifts, they fail loudly instead of breaking in
production at task-execution time.

No network access and no real browser launch is required: agents, browsers and
LLM clients are only constructed, never run (browser-use 1.0 preflight and
key checks happen at ``run()`` time, not at construction time).
"""

import inspect
from importlib.metadata import PackageNotFoundError, version

import pytest
from pydantic import SecretStr

from config import settings
from services.ai.browser_use_service import GROQ_OPENAI_BASE_URL, BrowserUseService

FAKE_GROQ_KEY = (
    "gsk-test-fake-0123456789abcdef"  # gitleaks:allow - synthetic fixture, not a real secret
)


def _browser_use_version() -> str:
    try:
        return version("browser-use")
    except PackageNotFoundError:  # pragma: no cover - CI always installs the dep
        pytest.fail("browser-use is not installed in this environment")


def _service(monkeypatch) -> BrowserUseService:
    """Build the service against a deterministic groq configuration."""
    monkeypatch.setattr(settings, "BROWSER_USE_LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "BROWSER_USE_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr(settings, "GROQ_API_KEY", SecretStr(FAKE_GROQ_KEY))
    return BrowserUseService()


class TestBrowserUse1xRuntimeContract:
    """The pinned dependency and its public surface must stay on the 1.0 API."""

    def test_browser_use_1x_is_installed(self):
        installed = _browser_use_version()
        assert installed.startswith("1.0."), (
            f"expected browser-use 1.0.x, got {installed}; the Agent/Browser "
            "construction path in browser_use_service.py must be re-validated "
            "before changing the pin"
        )

    def test_agent_takes_a_browser_and_no_browser_profile(self):
        from browser_use import Agent  # real import, never mocked

        params = inspect.signature(Agent.__init__).parameters
        assert "browser" in params
        assert "browser_profile" not in params, (
            "browser_profile was removed in browser-use 1.0; pass browser=Browser(...) instead"
        )

    def test_agent_run_keeps_max_steps_and_has_no_url_parameter(self):
        from browser_use import Agent  # real import, never mocked

        params = inspect.signature(Agent.run).parameters
        assert "max_steps" in params
        assert "url" not in params, (
            "browser-use 1.0 takes the start URL from the task text, not run()"
        )


class TestBrowserUseServiceLLM:
    """The LLM must be browser-use's ChatOpenAI client against the Groq endpoint.

    browser-use 1.0 removed ChatGroq; Groq's OpenAI-compatible API is used
    through ChatOpenAI (plain chat completions for non-OpenAI base URLs).
    """

    def test_get_llm_returns_chat_openai_against_groq_endpoint(self, monkeypatch):
        svc = _service(monkeypatch)
        llm = svc._get_llm()

        from browser_use import ChatOpenAI  # real import, never mocked

        assert isinstance(llm, ChatOpenAI)
        assert llm.model == "llama-3.3-70b-versatile"
        assert str(llm.base_url) == GROQ_OPENAI_BASE_URL

    def test_get_llm_is_not_the_cloud_default_model(self, monkeypatch):
        # The 1.0 default (llm=None -> bu-4.0 on the Browser Use gateway) must
        # never be reachable through the service: provider config is explicit.
        svc = _service(monkeypatch)
        llm = svc._get_llm()

        from browser_use import ChatBrowserUse

        assert not isinstance(llm, ChatBrowserUse)

    def test_get_llm_unsupported_provider_raises(self, monkeypatch):
        monkeypatch.setattr(settings, "BROWSER_USE_LLM_PROVIDER", "openai")
        svc = BrowserUseService()
        with pytest.raises(ValueError, match="Unsupported LLM provider"):
            svc._get_llm()


class TestBrowserUseServiceBuildsAgent:
    """_build_agent must construct a real 1.0 Agent (local browser + URL-in-task)."""

    def test_compose_task_embeds_the_start_url(self, monkeypatch):
        svc = _service(monkeypatch)
        composed = svc._compose_task("Check the pricing page.", "https://example.com/pricing")
        assert "Check the pricing page." in composed
        assert "https://example.com/pricing" in composed

    def test_build_browser_is_local_chromium(self):
        from browser_use import Browser  # real class for the isinstance check

        browser = BrowserUseService._build_browser({"headless": True})

        assert isinstance(browser, Browser)
        # Card 942853b3 decision: NEVER the 1.0 default cloud browser.
        assert browser.kind == "chromium"
        assert browser.use_cloud is False
        assert browser.local is True

    def test_build_browser_headless_defaults_to_true_without_options(self):
        browser = BrowserUseService._build_browser(options=None)
        assert browser.headless is True

    def test_build_browser_can_run_headful(self):
        browser = BrowserUseService._build_browser({"headless": False})
        assert browser.headless is False

    def test_build_agent_real_construction_local_browser_and_llm(self, monkeypatch):
        svc = _service(monkeypatch)
        agent = svc._build_agent(
            "Check the pricing page.", "https://example.com/pricing", {"headless": True}
        )

        from browser_use import Agent  # real class for the isinstance check

        assert isinstance(agent, Agent)
        assert agent.browser.kind == "chromium"
        assert agent.browser.use_cloud is False
        assert agent.llm.model == "llama-3.3-70b-versatile"

    def test_build_agent_headless_by_default(self, monkeypatch):
        svc = _service(monkeypatch)
        agent = svc._build_agent("Check the docs.", "https://example.com/docs", options=None)
        assert agent.browser.headless is True
