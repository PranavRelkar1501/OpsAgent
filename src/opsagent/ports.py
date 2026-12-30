"""What the agent needs from the outside world. Real adapters in adapters/,
scripted fakes in tests/fakes.py."""

from collections.abc import Sequence
from typing import Any, Protocol

from opsagent.domain import Investigation, Message, ModelTurn, ToolSpec


class ToolLLM(Protocol):
    async def next_turn(
        self,
        system: str,
        history: Sequence[Message],
        tools: Sequence[ToolSpec],
        allow_tools: bool,
        only: Sequence[str] | None = None,
    ) -> ModelTurn:
        """One model step: text, tool calls, or both. ``only``: the model must
        call one of these tools."""
        ...


class LLMUnavailable(Exception):
    """Rate limit, outage or timeout: the investigation stops cleanly."""

    def __init__(
        self, message: str, retry_after: int | None = None, *, transient: bool = False
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.transient = transient  # worth retrying (timeout, 5xx, rate limit)


class ToolBox(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        """(ok, content). Tool errors come back as ok=False, never raised."""
        ...


class ReportSink(Protocol):
    async def file(self, investigation: Investigation, service: str | None) -> str:
        """Store the report; returns where (a URL or slug)."""
        ...
