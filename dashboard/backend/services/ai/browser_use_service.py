"""Browser-Use Service - AI-Powered Test Automation."""

import asyncio
from typing import Optional, Dict, Any
from uuid import uuid4
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from models.browser_use_task import BrowserUseTask, TaskStatus
from config import settings
from core.logging_config import get_logger

logger = get_logger(__name__)

# Groq serves an OpenAI-compatible API. browser-use 1.0 removed its native
# ChatGroq wrapper, so the Groq endpoint is used through the library's
# ChatOpenAI client (plain chat completions for non-OpenAI base URLs).
GROQ_OPENAI_BASE_URL = "https://api.groq.com/openai/v1"


class BrowserUseService:
    """Service for executing browser-use tasks (browser-use 1.0 API)."""

    def __init__(self):
        self.active_tasks: Dict[str, asyncio.Task] = {}
        self._llm = None

    def _get_llm(self):
        """Get LLM instance based on configuration.

        browser-use 1.0 dropped ChatGroq; the Groq OpenAI-compatible endpoint
        is used through the native ChatOpenAI client instead (no extra deps,
        same GROQ_API_KEY / BROWSER_USE_MODEL settings as before).
        """
        if self._llm is None:
            if settings.BROWSER_USE_LLM_PROVIDER == "groq":
                from browser_use import ChatOpenAI

                self._llm = ChatOpenAI(
                    model=settings.BROWSER_USE_MODEL,
                    api_key=(
                        settings.GROQ_API_KEY.get_secret_value() if settings.GROQ_API_KEY else None
                    ),
                    base_url=GROQ_OPENAI_BASE_URL,
                )
            else:
                raise ValueError(f"Unsupported LLM provider: {settings.BROWSER_USE_LLM_PROVIDER}")
        return self._llm

    @staticmethod
    def _compose_task(prompt: str, url: str) -> str:
        """Embed the start URL in the task text.

        1.0 also removed initial_actions/directly_open_url: the start URL
        still travels inside the task text, exactly as in 0.13.
        """
        return f"{prompt}\n\nStart by navigating to: {url}"

    @staticmethod
    def _build_browser(options: Optional[Dict[str, Any]] = None):
        """Build the browser that executes the task.

        Decision (card 942853b3): LOCAL chromium, never the 1.0 default cloud
        browser. ``Browser()`` without arguments is now a Browser Use Cloud
        browser: an external SaaS that needs BROWSER_USE_API_KEY, egresses the
        task content, and cannot reach localhost/private test targets. This
        service exists to test the user's own apps, so ``Browser('chromium')``
        keeps the 0.13 behavior: a local Chrome/Chromium driven through
        browser-harness and raw CDP, no cloud key, no data egress. In a
        container it is headless by default; ``headless=True`` stays explicit
        for parity with 0.13.
        """
        from browser_use import Browser

        return Browser("chromium", headless=(options or {}).get("headless", True))

    def _build_agent(self, prompt: str, url: str, options: Optional[Dict[str, Any]] = None):
        """Construct a browser-use 1.0 Agent (no network, no browser launch).

        ``browser_profile=`` was removed in 1.0; the headless flag and the
        local-vs-cloud choice live on the ``Browser`` passed as ``browser=``.
        """
        from browser_use import Agent

        return Agent(
            task=self._compose_task(prompt, url),
            llm=self._get_llm(),
            browser=self._build_browser(options),
        )

    async def execute_task(
        self,
        prompt: str,
        url: str,
        user_id: int,
        db: AsyncSession,
        options: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Execute a browser-use task asynchronously.

        Args:
            prompt: Natural language task description
            url: Target URL
            user_id: User ID executing the task
            db: Database session
            options: Optional execution options

        Returns:
            Task ID
        """
        task_id = f"bu_{uuid4().hex[:8]}"

        # Create task record
        db_task = BrowserUseTask(
            task_id=task_id,
            user_id=user_id,
            prompt=prompt,
            url=url,
            status=TaskStatus.PENDING,
            options=options or {},
        )
        db.add(db_task)
        await db.commit()

        logger.info("Created browser-use task", task_id=task_id, prompt=prompt, url=url)

        # Start background execution
        async_task = asyncio.create_task(
            self._execute_browser_agent(task_id, prompt, url, db, options)
        )
        self.active_tasks[task_id] = async_task

        return task_id

    async def _execute_browser_agent(
        self,
        task_id: str,
        prompt: str,
        url: str,
        db: AsyncSession,
        options: Optional[Dict[str, Any]] = None,
    ):
        """Execute browser-use agent in background."""
        try:
            # Update status to running
            await self._update_task_status(db, task_id, TaskStatus.RUNNING)

            options = options or {}
            # browser-use 1.0: local chromium via Browser(...); the start URL
            # travels inside the task text (same as 0.13).
            agent = self._build_agent(prompt, url, options)

            start_time = datetime.utcnow()

            # Cap at 100 steps to bound task cost; 1.0 defaults to 100 too, and
            # each step is one model request (one Python cell or the delivery).
            result = await agent.run(max_steps=options.get("max_steps", 100))

            duration = (datetime.utcnow() - start_time).total_seconds()

            # Update task with results
            await self._update_task_result(
                db,
                task_id,
                TaskStatus.COMPLETED,
                result=self._parse_result(result),
                duration_seconds=int(duration),
            )

            logger.info("Browser-use task completed", task_id=task_id, duration=duration)

        except Exception as e:
            logger.error("Browser-use task failed", task_id=task_id, error=str(e))
            await self._update_task_result(db, task_id, TaskStatus.FAILED, error_message=str(e))

    def _parse_result(self, result: Any) -> Dict:
        """Parse a browser-use result into a dict.

        The 1.0 ``AgentHistoryList`` is not a pydantic model: its surface is
        ``status`` / ``success`` / ``final_result()`` / ``error`` / ``messages``.
        """
        if isinstance(result, dict):
            return result
        if hasattr(result, "model_dump"):
            return result.model_dump()
        if hasattr(result, "status"):
            final = None
            final_result = getattr(result, "final_result", None)
            if callable(final_result):
                try:
                    final = final_result()
                except Exception:
                    final = None
            return {
                "status": getattr(result, "status", None),
                "success": getattr(result, "success", None),
                "final_result": final,
                "error": getattr(result, "error", None),
            }
        return {"raw_result": str(result)}

    async def _update_task_status(self, db: AsyncSession, task_id: str, status: TaskStatus):
        """Update task status in database."""
        result = await db.execute(select(BrowserUseTask).where(BrowserUseTask.task_id == task_id))
        task = result.scalar_one_or_none()
        if task:
            task.status = status
            await db.commit()

    async def _update_task_result(
        self,
        db: AsyncSession,
        task_id: str,
        status: TaskStatus,
        result: Optional[Dict] = None,
        error_message: Optional[str] = None,
        duration_seconds: Optional[int] = None,
    ):
        """Update task with final results."""
        result_obj = await db.execute(
            select(BrowserUseTask).where(BrowserUseTask.task_id == task_id)
        )
        task = result_obj.scalar_one_or_none()
        if task:
            task.status = status
            if result:
                task.result = result
            if error_message:
                task.error_message = error_message
            if duration_seconds:
                task.duration_seconds = duration_seconds
            task.completed_at = datetime.utcnow()
            await db.commit()

    async def get_status(self, task_id: str, db: AsyncSession) -> Optional[Dict[str, Any]]:
        """Get task status."""
        result = await db.execute(select(BrowserUseTask).where(BrowserUseTask.task_id == task_id))
        task = result.scalar_one_or_none()
        if not task:
            return None

        return {
            "task_id": task.task_id,
            "status": task.status.value,
            "progress": 100 if task.status == TaskStatus.COMPLETED else 0,
            "current_step": None,
            "error": task.error_message,
        }

    async def get_results(self, task_id: str, db: AsyncSession) -> Optional[Dict[str, Any]]:
        """Get full task results."""
        result = await db.execute(select(BrowserUseTask).where(BrowserUseTask.task_id == task_id))
        task = result.scalar_one_or_none()
        if not task:
            return None

        return {
            "task_id": task.task_id,
            "status": task.status.value,
            "success": task.status == TaskStatus.COMPLETED,
            "steps": task.result.get("steps", []) if task.result else [],
            "screenshots": task.screenshots or [],
            "video": task.video_path,
            "duration_seconds": float(task.duration_seconds) if task.duration_seconds else None,
            "error": task.error_message,
            "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        }
